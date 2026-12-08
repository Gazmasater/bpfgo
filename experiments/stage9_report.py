"""Audit the frozen telemetry-quality experiment and write its local report."""
import argparse
import ast
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import statistics as stats

from overload import Monitor
from overload_long_report import rows,utc,quantile,write_csv,warning_bounds
from overload_live import ROOT,PLAN7,Ramp


def features_ast(path):
    tree=ast.parse(path.read_text(encoding='utf-8'))
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Ramp')
    method=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name=='features')
    return ast.dump(method,include_attributes=False)


def analyze(directory):
    plan=json.loads((directory/'stage9-plan.json').read_text())
    provenance=json.loads((directory/'provenance.json').read_text())
    assert hashlib.sha256((directory/'stage9-plan.json').read_bytes()).hexdigest()==provenance['plan_sha256']
    for path,digest in provenance['source_sha256'].items():
        assert hashlib.sha256((directory/'source'/path).read_bytes()).hexdigest()==digest, path
        if path.startswith('internal/ebpf/'):
            assert hashlib.sha256((ROOT/path).read_bytes()).hexdigest()==digest, 'eBPF changed during experiment'
    assert features_ast(directory/'source/experiments/overload_live.py')==features_ast(ROOT/'experiments/overload_live.py'), 'feature extraction changed'
    assert hashlib.sha256((ROOT/'experiments/overload.py').read_bytes()).hexdigest()==provenance['source_sha256']['experiments/overload.py']
    completed=json.loads((directory/'completed.json').read_text())
    expected={f'repeat-{r}-{p}' for r in range(plan['repeats']) for p in plan['placements']}
    assert len(completed)==len(expected) and set(completed)==expected, 'incomplete or duplicated cases'
    assert json.loads((directory/'cleanup.json').read_text())['ok'], 'restoration failed'
    runs=[]; windows=[]; sources=[]; previous=set()
    for case in completed:
        folder=directory/case; placement=case.split('-')[2]
        raw=rows(folder/'raw.jsonl'); features=rows(folder/'features.jsonl'); online=rows(folder/'monitor.jsonl')
        requests=rows(folder/'requests.jsonl')
        assert len(raw)==len(features)+1 and len(features)==len(online)
        before=json.loads((folder/'pods-before.json').read_text())
        after=[p for p in json.loads((folder/'pods-after.json').read_text())['items'] if not p['metadata'].get('deletionTimestamp')]
        uids={p['metadata']['uid'] for p in before}
        assert len(uids)==plan['pods'] and not uids&previous, 'API Pods reused'
        previous=uids
        stable=uids=={p['metadata']['uid'] for p in after} and not any(s['restartCount'] for p in after for s in p['status']['containerStatuses'])
        clock=json.loads((folder/'clock.json').read_text()); endclock=json.loads((folder/'clock-end.json').read_text())
        error=max(clock['uncertainty_seconds'],endclock['uncertainty_seconds'])+abs(clock['node_minus_sampler_seconds']-endclock['node_minus_sampler_seconds'])
        start=utc(raw[0]['observed_at']); end=utc(raw[-1]['observed_at'])
        def bounds(stamp):
            alpha=max(0,min(1,(utc(stamp)-start)/max(1,end-start)))
            offset=clock['node_minus_sampler_seconds']+(endclock['node_minus_sampler_seconds']-clock['node_minus_sampler_seconds'])*alpha
            return warning_bounds(utc(stamp),requests,offset,error)
        replay=Monitor(PLAN7['thresholds'])
        extractor=Ramp.__new__(Ramp)
        extractor.experiment_plan=dict(plan,thresholds=PLAN7['thresholds'])
        extractor.targets=json.loads((folder/'targets.json').read_text())
        extractor.pg_uid=features[0]['pods'][0]['dependency_uid']
        extractor.node_uid=features[0]['pods'][0]['node_uid']
        active=[]
        for i,(frame,prediction) in enumerate(zip(features,online)):
            reconstructed=extractor.features(raw[i],raw[i+1],frame['sequence'])
            assert reconstructed==frame, 'raw metrics do not reproduce the saved feature window'
            check=replay.step(frame)
            assert all(check[k]==prediction[k] for k in ('warning','reasons','shared_candidates','individual'))
            assert {p['uid'] for p in prediction['individual']}==uids
            old=raw[i]['ebpf']; new=raw[i+1]['ebpf']
            changes={k:new['health'][k]-v for k,v in old['health'].items()}
            assert all(v>=0 for v in changes.values()), 'collector counter reset'
            lower=bounds(raw[i]['observed_at']); upper=bounds(raw[i+1]['observed_at'])
            during_traffic=bool(lower and upper and lower[0]>=0 and upper[1]<=plan['duration_seconds'])
            if during_traffic: active.append(frame)
            windows.append(dict(case=case,placement=placement,sequence=frame['sequence'],reliable=frame['reliable'],
                client_bracketed=during_traffic,queue_depth=new['pending_diagnostics']['depth'],
                pending_drops=changes['pending_queue_dropped'],health_changes=json.dumps(changes,sort_keys=True),
                sampler_errors=json.dumps(raw[i+1]['errors'])))
        first_diag=raw[0]['ebpf']['pending_diagnostics']; last_diag=raw[-1]['ebpf']['pending_diagnostics']
        first_sources={str(s['cgroup_id']):s for s in first_diag['sources']}
        for source in last_diag['sources']+[dict(cgroup_id='other',scope='other_sources',path='',**last_diag['other_sources'])]:
            old=first_diag['other_sources'] if source['cgroup_id']=='other' else first_sources.get(str(source['cgroup_id']),{})
            delta={k:source[k]-old.get(k,0) for k in ('enqueued','resolved_after_wait','expired','overflow')}
            # The first diagnostic build recognized only hyphenated Pod UIDs.
            # Preserve the raw category and make this path-only correction
            # explicit; it does not change counters or window validity.
            scope=source['scope']
            if scope=='non_pod_cgroup' and re.search(r'pod[0-9a-f]{32}([/.]|$)',source['path']): scope='unmapped_pod'
            if any(delta.values()): sources.append(dict(case=case,placement=placement,cgroup_id=source['cgroup_id'],scope=scope,raw_scope=source['scope'],path=source['path'],**delta))
        dropped=sum(r.get('error')=='scheduler_dropped' for r in requests)
        received=[r for r in requests if r['status'] in (200,503) and not r.get('error')]
        expected_requests=plan['pods']*plan['rate_per_pod']*plan['duration_seconds']
        ordered=sorted((utc(r['completed_utc']),r['elapsed_seconds']) for r in requests if r.get('completed_utc'))
        inversions=sum(b[1]<a[1]-.1 for a,b in zip(ordered,ordered[1:]))
        health0,health1=raw[0]['ebpf']['health'],raw[-1]['ebpf']['health']
        overflow=health1['pending_queue_dropped']-health0['pending_queue_dropped']
        assert overflow==sum(s['overflow'] for s in sources if s['case']==case), 'source accounting does not match health'
        if placement=='pod':
            state=json.loads((folder/'driver-pod-state.json').read_text())
            assert state['status']['phase']=='Succeeded'
            driver_uid=state['metadata']['uid']
            attributed=sum(p['connect_attempts'] for p in raw[-1]['ebpf']['pods'] if p['pod_uid']==driver_uid)
            assert attributed>0, 'driver Pod TCP events not attributed'
        else: attributed=None
        runs.append(dict(case=case,placement=placement,repeat=int(case.split('-')[1]),
            requests=len(requests),http_503=sum(r['status']==503 for r in received),client_errors=len(requests)-len(received),
            scheduler_dropped=dropped,load_valid=stable and abs(len(requests)-expected_requests)/expected_requests<=.01 and dropped/max(1,len(requests))<=.01,
            p95_ms=quantile([r['latency_ms'] for r in received],.95),
            reliable_windows=sum(f['reliable'] for f in features),windows=len(features),
            reliable_fraction=sum(f['reliable'] for f in features)/len(features),
            active_reliable_windows=sum(f['reliable'] for f in active),active_windows=len(active),
            active_reliable_fraction=sum(f['reliable'] for f in active)/len(active) if active else None,
            pending_queue_drops=overflow,max_queue_depth=max(r['ebpf']['pending_diagnostics']['depth'] for r in raw),
            expired=last_diag['total']['expired']-first_diag['total']['expired'],
            perf_lost=health1['perf_lost']-health0['perf_lost'],kernel_output_errors=health1['kernel_output_errors']-health0['kernel_output_errors'],
            metadata_errors=health1['metadata_errors']-health0['metadata_errors'],
            driver_pod_connect_attempts=attributed,clock_inversions=inversions,warning_windows=sum(r['warning'] for r in online)))
    write_csv(directory/'telemetry-runs.csv',runs); write_csv(directory/'telemetry-windows.csv',windows); write_csv(directory/'queue-sources.csv',sources)
    summary=[]
    for placement in plan['placements']:
        for metric in ('reliable_fraction','active_reliable_fraction','pending_queue_drops','max_queue_depth','p95_ms','http_503','clock_inversions'):
            values=[r[metric] for r in runs if r['placement']==placement and r[metric] is not None]
            summary.append(dict(placement=placement,metric=metric,n=len(values),median=stats.median(values) if values else None,min=min(values) if values else None,max=max(values) if values else None))
    write_csv(directory/'telemetry-summary.csv',summary)
    verification=dict(ok=True,source_hashes=True,ebpf_unchanged=True,plan_hash=True,raw_feature_replay=True,online_replay=True,source_drop_accounting=True,
        fresh_api_pods=True,driver_pod_attribution=True,cleanup=json.loads((directory/'cleanup.json').read_text()),
        runs=len(runs),windows=len(windows),load_valid_runs=sum(r['load_valid'] for r in runs),
        pod_quality_target_met=all(r['load_valid'] and r['reliable_fraction']>=.95 for r in runs if r['placement']=='pod'))
    (directory/'verification-stage9.json').write_text(json.dumps(verification,indent=2)+'\n')
    return plan,runs,sources,verification


def report(directory,plan,runs,sources,verification):
    rel=directory.relative_to(ROOT).as_posix()
    def fraction(r,key,total): return f"{r[key]}/{r[total]}" if r[total] else 'не оценено'
    table=[f"| {r['repeat']} | {r['placement']} | {fraction(r,'reliable_windows','windows')} | {fraction(r,'active_reliable_windows','active_windows')} | {r['pending_queue_drops']} | {r['http_503']} | {r['p95_ms']:.2f} | {r['clock_inversions']} |" for r in runs]
    totals={p:dict(windows=sum(r['windows'] for r in runs if r['placement']==p),reliable=sum(r['reliable_windows'] for r in runs if r['placement']==p),
                  overflow=sum(r['pending_queue_drops'] for r in runs if r['placement']==p)) for p in plan['placements']}
    per_scope=Counter()
    for s in sources:
        path='пути Pod; подробности в CSV' if s['scope']=='unmapped_pod' else s['path']
        per_scope[s['placement'],s['scope'],path]+=s['overflow']
    drops_table=[f'| {placement} | {scope} | {"`"+path+"`" if path else "—"} | {count} |' for (placement,scope,path),count in sorted(per_scope.items()) if count]
    scope_note=''
    if any(s['scope']!=s['raw_scope'] for s in sources):
        scope_note='''Первый диагностический образ называл пути Pod с 32-значным идентификатором без
дефисов `non_pod_cgroup`. В таблице и CSV они исправлены на `unmapped_pod` по
самому пути; поле `raw_scope` и исходные JSON сохраняют исходную метку. Разбор
исправлен также в исходниках коллектора и покрыт тестом. Счётчики и пригодность
окон эта поправка не меняет; серия выполнена с одним первоначальным образом.'''
    targets='достигнута' if verification['pod_quality_target_met'] else 'не достигнута'
    text=f'''# Этап 9: качество телеметрии и генератор в Kubernetes Pod

Цель не менее 95% пригодных окон в каждом Pod-повторе **{targets}**.
Генератор на узле: {totals['node']['reliable']}/{totals['node']['windows']} пригодных окон,
{totals['node']['overflow']} событий отброшено из pending queue.
Генератор в Pod: {totals['pod']['reliable']}/{totals['pod']['windows']} пригодных окон,
{totals['pod']['overflow']} событий отброшено из этой очереди.
В Pod-серии также истекло {sum(r['expired'] for r in runs if r['placement']=='pod')} несопоставленных событий.
Они остаются видимыми; прежнее правило пригодности окон не учитывает этот счётчик.
100% пригодных окон не означает полного охвата всего трафика узла.
Это проверка качества измерений в данном стенде; способность предсказывать отказ
на новых сценариях этим опытом не установлена.

## Изменения

Генератор получает UTC завершения, elapsed и latency из одного `time.Now()`.
Для Pod добавлены вывод JSONL в stdout и ограниченная задержка перед нагрузкой,
чтобы метаданные успели обновиться. Файловый режим и graceful drain сохранены;
ошибки записи завершают генератор с ошибкой. Старый бинарник сохранён по SHA-256
в `bin/archive`, отчёт этапа 8 воспроизводится с ним.

Коллектор показывает глубину, возраст и максимум очереди, число принятых,
разрешённых после ожидания, истёкших и отброшенных событий. В JSON есть до 64
источников cgroup с путями и отдельный агрегат остальных источников. Prometheus
публикует только агрегаты без меток cgroup. Исходники eBPF, лимит очереди 4096,
срок ожидания 10 с и прежнее правило пригодности окон сохранены. Диагностические
счётчики отделены от `health`; потери не скрываются и не исключаются из проверки.

## Зафиксированная методика

30 API Pod, PostgreSQL, max_open=max_idle=4, одинаковый SELECT. По 3 запуска
генератора на узле и в Pod; порядок заранее перемешан seed={plan['seed']}.
Один бинарник, {plan['rate_per_pod']} запросов/с на Pod ({plan['pods']*plan['rate_per_pod']} суммарно),
{plan['duration_seconds']} с нагрузки, {plan['start_delay_seconds']} с перед началом и до {plan['drain_seconds']} с на завершение.
Перед повтором новые API Pod и перезапуск коллектора; общий одинаковый прогрев
и 12 с ожидания перед baseline. PostgreSQL между повторами общая, кэш не сбрасывается.
API, метрики, монитор и прикладные пороги одинаковы в обоих вариантах.

Pod генератора непривилегированный, без токена Kubernetes и без CPU-квоты;
memory limit 256 MiB. Меняются cgroup, сетевое пространство и жизненный цикл
генератора, поэтому сравнение не изолирует единственный механизм влияния.
Все варианты используют новый коллектор с диагностикой; её собственные накладные
расходы сравнением со старым коллектором здесь не измерялись.

## Результаты

| Повтор | Генератор | Пригодные окна всей сессии | Окна внутри клиентского трафика | Потери очереди | HTTP 503 | HTTP p95, мс | Инверсии времени >0,1 с |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
{chr(10).join(table)}

Пригодных повторов по числу запросов, scheduler drops и стабильности Pod:
{verification['load_valid_runs']}/{len(runs)}. Медианы и min–max рассчитаны по отдельным
повторам в [telemetry-summary.csv]({rel}/telemetry-summary.csv).
Вся сессия включает задержку запуска и завершение. В отдельную колонку входят
только окна, целиком ограниченные клиентскими ответами в пределах 60 с нагрузки.
Применена консервативная калибровка UTC узла/сэмплера и перевод в монотонную шкалу
клиента по соседним ответам; неоднозначные окна не включаются в эту колонку.
Обратный порядок UTC/elapsed исключает такую оценку для всего повтора.
Исправление пары отметок не защищает от настоящей коррекции системных часов.

## Источники потерь очереди

| Генератор | Область cgroup | Путь / группа источников | Отброшено |
| --- | --- | --- | ---: |
{chr(10).join(drops_table) if drops_table else '| — | — | — | 0 |'}

Это события коллектора, не потерянные сетевые пакеты. Путь характеризует cgroup,
а не отдельный процесс. Общий cgroup узла может включать генератор, probes и
другие процессы; по нему нельзя приписать каждое событие только генератору.
{scope_note}
`missing_cgroup` означает отсутствие пути в последнем снимке; это не синоним
host-трафика. Сумма потерь по источникам, включая агрегат остальных, сверена
с глобальным счётчиком. События генератора в Pod проверены по его реальному UID.

## Проверки и дальнейшая работа

Проверены переполнение и истечение очереди, позднее появление метаданных Pod,
ограничение числа диагностических источников и сохранение схемы health.
Онлайн-предупреждения воспроизведены с прежними порогами, индивидуальные метрики
всех API Pod сохранены. Настройки API, PostgreSQL, CoreDNS и DaemonSet восстановлены;
временные Pod и ConfigMap генератора удалены.

Следующий этап — отдельные вмешательства в очередь Go-пула, SQL и TCP при
включённом pooling, затем независимая проверка новых правил прогноза. В этой
серии правила не подстраивались по результатам, предотвращение ошибок не измерялось.

Данные: [по повторам]({rel}/telemetry-runs.csv), [по окнам]({rel}/telemetry-windows.csv),
[по cgroup]({rel}/queue-sources.csv), [проверки]({rel}/verification-stage9.json),
[замороженный план]({rel}/stage9-plan.json).
Запуск: `./stage9.ps1`; отчёт: `python3 experiments/stage9_report.py {rel}`.
'''
    (ROOT/'STAGE9_REPORT.md').write_text(text,encoding='utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('directory',type=Path)
    args=parser.parse_args(); directory=args.directory.resolve()
    plan,runs,sources,verification=analyze(directory)
    report(directory,plan,runs,sources,verification)
    print(json.dumps(verification,indent=2))
