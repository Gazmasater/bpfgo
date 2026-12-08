"""Evaluate frozen online warnings against CLIENT responses, including censoring."""
import csv
import datetime as dt
import hashlib
import json
import statistics as st
from pathlib import Path
import sys
from overload import Monitor

ROOT=Path(__file__).resolve().parents[1]
def rows(path): return [json.loads(line) for line in path.read_text().splitlines()]
def utc(s): return dt.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()
def percentile(v,p):
    if not v: return None
    v=sorted(v); k=(len(v)-1)*p; i=int(k)
    return v[i]+(v[min(i+1,len(v)-1)]-v[i])*(k-i)
def write_csv(path,items):
    with path.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=list(items[0])); w.writeheader(); w.writerows(items)

def analyze(directory):
    plan=json.loads((directory/'overload-plan.json').read_text())
    summaries=[]; levels=[]; predictions=[]; previous_uids=set()
    for name in json.loads((directory/'completed.json').read_text()):
        case=directory/name; repeat=int(name.split('-')[1]); idle=int(name.split('-')[3])
        uids={p['metadata']['uid'] for p in json.loads((case/'kubernetes-10.json').read_text())}
        reused=len(uids & previous_uids); previous_uids=uids
        f=rows(case/'features.jsonl'); original=rows(case/'monitor.jsonl'); requests=rows(case/'requests-ramp.jsonl')
        assert len(f)==len(original)
        monitor=Monitor(plan['thresholds']); reviewed=[]
        for frame,online in zip(f,original):
            for pod in frame['pods']:
                # Schema correction only: the first capture named api_errors_total
                # "http_503". Preserve original evidence; actual HTTP is client-only.
                if 'http_503' in pod: pod['api_failures']=pod.pop('http_503')
            r=monitor.step(frame); r['emitted_utc']=online['emitted_utc']
            assert (r['warning'],r['reasons'],r['shared_candidates'])==(online['warning'],online['reasons'],online['shared_candidates'])
            assert len(r['individual'])==plan['pods']
            reviewed.append(r)
        (case/'monitor-reviewed.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in reviewed))
        valid=[r for r in requests if r['status'] in (200,503) and not r.get('error')]
        errors=[r for r in requests if r['status']==503]
        warnings=[r for r in reviewed if r['warning']]
        clock=json.loads((case/'clock.json').read_text())
        first_error=min((utc(r['completed_utc']) for r in errors),default=None)
        first_warning=min((utc(r['emitted_utc'])+clock['node_minus_sampler_seconds'] for r in warnings),default=None)
        lead=first_error-first_warning if first_error is not None and first_warning is not None else None
        baseline_bytes=0; adaptive_bytes=0
        for frame,r in zip(f,reviewed):
            adaptive_bytes+=len(json.dumps(r,separators=(',',':')).encode())+1
            baseline_bytes+=len(json.dumps(dict(r,details=[frame['details']]),separators=(',',':')).encode())+1
        reliable=[x for x in f if x['reliable']]
        seconds=sum(x['seconds'] for x in reliable)
        requests_in_windows=sum(p['requests'] for x in reliable for p in x['pods'])
        waits=sum(p['pool_wait_seconds'] for x in reliable for p in x['pods'])
        tcp_samples=sum(p['tcp_samples'] for x in reliable for p in x['pods'])
        tcp_ms=sum(p['tcp_samples']*(p['tcp_ms'] or 0) for x in reliable for p in x['pods'])/tcp_samples if tcp_samples else None
        core_seconds=sum(x['pg_cpu_cores']*x['seconds'] for x in reliable)
        summary=dict(case=name,repeat=repeat,max_idle=idle,pods_reused_from_previous_case=reused,
             observation_seconds=seconds,scheduled_records=len(requests),http_completed=len(valid),
             http_200=sum(r['status']==200 for r in valid),http_503=len(errors),non_http_or_invalid=len(requests)-len(valid),
             deadline_at_stop=sum(r.get('error','').endswith('context deadline exceeded') and abs(r['elapsed_seconds']-plan['step_seconds']*len(plan['rates_per_pod']))<.1 for r in requests),
             p50_ms=percentile([r['latency_ms'] for r in valid],.5),p95_ms=percentile([r['latency_ms'] for r in valid],.95),p99_ms=percentile([r['latency_ms'] for r in valid],.99),
             pg_cpu_core_seconds=core_seconds,pg_cpu_mean_cores=core_seconds/seconds if seconds else None,
             pool_wait_seconds=waits,pool_wait_ms_per_completed_request=1000*waits/max(1,requests_in_windows),
             tcp_connections=tcp_samples,tcp_mean_ms=tcp_ms,tcp_established_max=max(x['tcp_established_gauge'] for x in f),
             warning_windows=len(warnings),reliable_windows=len(reliable),total_windows=len(f),
             first_warning_utc=dt.datetime.fromtimestamp(first_warning,dt.timezone.utc).isoformat() if first_warning else '',
             first_503_utc=dt.datetime.fromtimestamp(first_error,dt.timezone.utc).isoformat() if first_error else '',
             lead_seconds=lead,early_warning=lead is not None and lead>clock['uncertainty_seconds'],
             right_censored=first_error is None,warning_without_observed_503=bool(warnings) and first_error is None,
             clock_uncertainty_seconds=clock['uncertainty_seconds'],adaptive_export_bytes=adaptive_bytes,full_export_bytes=baseline_bytes)
        summaries.append(summary)
        for rate in plan['rates_per_pod']:
            v=[r for r in valid if r.get('offered_rps_per_pod')==rate]
            levels.append(dict(case=name,repeat=repeat,max_idle=idle,offered_rps=rate*plan['pods'],http_completed=len(v),
                        http_503=sum(r['status']==503 for r in v),p50_ms=percentile([r['latency_ms'] for r in v],.5),p95_ms=percentile([r['latency_ms'] for r in v],.95)))
        predictions.append(dict(case=name,reasons=sorted(set(v for r in warnings for v in r['reasons'])),
             transport_errors=[dict(status=r['status'],error=r.get('error'),elapsed_seconds=r['elapsed_seconds'],latency_ms=r['latency_ms']) for r in requests if not (r['status'] in (200,503) and not r.get('error'))],
             warnings=[dict(sequence=r['sequence'],emitted_utc=r['emitted_utc'],reasons=r['reasons']) for r in warnings]))
    write_csv(directory/'pooling-runs.csv',summaries); write_csv(directory/'pooling-levels.csv',levels)
    level_stats=[]
    for idle in plan['max_idle_variants']:
        for rate in plan['rates_per_pod']:
            v=[r['p95_ms'] for r in levels if r['max_idle']==idle and r['offered_rps']==rate*plan['pods'] and r['p95_ms'] is not None]
            level_stats.append(dict(max_idle=idle,offered_rps=rate*plan['pods'],n=len(v),p95_ms_median=st.median(v),p95_ms_min=min(v),p95_ms_max=max(v)))
    write_csv(directory/'pooling-level-summary.csv',level_stats)
    keys=['p50_ms','p95_ms','p99_ms','http_503','pg_cpu_core_seconds','pg_cpu_mean_cores','pool_wait_seconds','tcp_connections','tcp_established_max','adaptive_export_bytes','full_export_bytes']
    stats=[]
    for idle in plan['max_idle_variants']:
        for key in keys:
            v=[r[key] for r in summaries if r['max_idle']==idle and r[key] is not None]
            stats.append(dict(max_idle=idle,metric=key,n=len(v),median=st.median(v),min=min(v),max=max(v)))
    write_csv(directory/'pooling-summary.csv',stats)
    (directory/'prediction-evaluation.json').write_text(json.dumps(predictions,indent=2)+'\n')
    assert len(summaries)==plan['repeats']*len(plan['max_idle_variants'])
    assert json.loads((directory/'cleanup.json').read_text())['ok']
    provenance=json.loads((directory/'provenance.json').read_text())
    assert hashlib.sha256((directory/'overload-plan.json').read_bytes()).hexdigest()==provenance['plan_sha256']
    assert all(hashlib.sha256((ROOT/p).read_bytes()).hexdigest()==h for p,h in provenance['ebpf_sha256'].items())
    report(directory, summaries, stats, plan, level_stats)
    print(json.dumps(summaries,indent=2))

def report(directory,runs,stats,plan,level_stats):
    def metric(idle,key): return next(r for r in stats if r['max_idle']==idle and r['metric']==key)
    def fmt(idle,key):
        v=metric(idle,key); return f"{v['median']:.3f} ({v['min']:.3f}–{v['max']:.3f})"
    observed=sum(not r['right_censored'] for r in runs)
    early=sum(r['early_warning'] for r in runs)
    unconfirmed=sum(r['warning_without_observed_503'] for r in runs)
    prediction_result=f'{early}/{observed}' if observed else 'не оценивается: событий 503 не было'
    failure_result=(f'Наблюдались 503 в {observed} запусках; оценка предупреждений приведена ниже.' if observed else
        f'Снижение числа 503 не установлено: в обоих вариантах их было ноль. В {unconfirmed} запусках монитор предупредил о деградации, но прогноз отказа остаётся непроверенным: наблюдение закончилось без 503 во всех опытах.')
    p95_drop=100*(1-metric(4,'p95_ms')['median']/metric(0,'p95_ms')['median'])
    cpu_drop=100*(1-metric(4,'pg_cpu_core_seconds')['median']/metric(0,'pg_cpu_core_seconds')['median'])
    reused=', '.join(r['case'] for r in runs if r['pods_reused_from_previous_case']) or 'нет'
    level_table=[]
    for rate in plan['rates_per_pod']:
        cells=[]
        for idle in plan['max_idle_variants']:
            v=next(r for r in level_stats if r['max_idle']==idle and r['offered_rps']==rate*plan['pods'])
            cells.append(f"{v['p95_ms_median']:.2f} ({v['p95_ms_min']:.2f}–{v['p95_ms_max']:.2f})")
        level_table.append(f"| {rate*plan['pods']} | {' | '.join(cells)} |")
    table=[]
    for r in runs:
        lead='—' if r['lead_seconds'] is None else f"{r['lead_seconds']:.2f}"
        table.append(f"| {r['repeat']} | {r['max_idle']} | {r['http_503']} | {r['warning_windows']} | {lead} | {'нет 503 до окончания' if r['right_censored'] else ('раннее' if r['early_warning'] else 'не раннее')} |")
    rel=directory.relative_to(ROOT).as_posix()
    text=f'''# Этап 7: pooling и предупреждение перегрузки

Этап исследования симметрий закрыт результатами [этапа 6](STAGE6_REPORT.md).
Здесь начат отдельный эксперимент с реальной нагрузкой Kubernetes/PostgreSQL.

Сохранение свободных соединений в пуле снизило медиану p95 на {p95_drop:.1f}%, расход CPU
PostgreSQL за окно наблюдения — на {cpu_drop:.1f}% в данном профиле нагрузки.
{failure_result}

## Методика

10 API Pod, общая PostgreSQL с лимитом 1 CPU, max_connections=250. Одинаковый SELECT,
max_open=4 в обоих вариантах, max_idle=0 либо 4. Три отдельных нагрузочных запуска
каждого варианта, порядок перемешан заранее. На каждом запуске нагрузка возрастает
10 → 30 → 60 → 100 HTTP запросов/с: четыре ступени по 20 с. HTTP keep-alive отключён
в обоих случаях; меняется сохранение свободных соединений API→PostgreSQL в пуле.
При max_idle=0 свободные соединения не сохраняются, но Go может передать соединение
уже ожидающему запросу. Это сравнение двух политик пула, а не строгий запрет любого reuse.
[Правило передачи соединения в Go](https://go.dev/src/database/sql/sql.go#L1547).
При смене варианта API перезапускается; перед каждым замером есть прогрев.
Запуски с сохранёнными Pod предыдущего опыта: {reused}.
Данные БД и настройки CPU одинаковы; PostgreSQL между повторами не перезапускался.
Повторы показывают разброс на одном стенде, а не статистическую независимость.
Это локальная WSL2/kind-нода, не оценка универсальной пропускной способности.

| Показатель: медиана (min–max), 3 запуска | max_idle=0 | max_idle=4 |
| --- | ---: | ---: |
| HTTP p50, мс | {fmt(0,'p50_ms')} | {fmt(4,'p50_ms')} |
| HTTP p95, мс | {fmt(0,'p95_ms')} | {fmt(4,'p95_ms')} |
| HTTP p99, мс | {fmt(0,'p99_ms')} | {fmt(4,'p99_ms')} |
| HTTP 503, число | {fmt(0,'http_503')} | {fmt(4,'http_503')} |
| PostgreSQL CPU, ядро-секунды наблюдения | {fmt(0,'pg_cpu_core_seconds')} | {fmt(4,'pg_cpu_core_seconds')} |
| PostgreSQL CPU, среднее число ядер | {fmt(0,'pg_cpu_mean_cores')} | {fmt(4,'pg_cpu_mean_cores')} |
| Ожидание Go-пула, суммарные с | {fmt(0,'pool_wait_seconds')} | {fmt(4,'pool_wait_seconds')} |
| Новые TCP connect samples API→PG, eBPF | {fmt(0,'tcp_connections')} | {fmt(4,'tcp_connections')} |
| Максимум одновременно ESTABLISHED к PG, procfs | {fmt(0,'tcp_established_max')} | {fmt(4,'tcp_established_max')} |

| Предложенная нагрузка, HTTP запросов/с | p95 max_idle=0, мс: медиана (min–max) | p95 max_idle=4, мс: медиана (min–max) |
| ---: | ---: | ---: |
{chr(10).join(level_table)}

CPU и TCP — разности счётчиков между снимками; продолжительность наблюдения
{min(r['observation_seconds'] for r in runs):.2f}–{max(r['observation_seconds'] for r in runs):.2f} с, а генератор работает 80 с.
Нормализация CPU использует часы сэмплера и может шуметь в WSL2; ядро-секунды
получены непосредственно из cgroup. Границы снимков, readiness и прогрев не дают
приравнивать число TCP connect samples к числу HTTP-запросов. Ноль новых samples
при работающем пуле не означает нулевую длительность TCP connect.

Латентности рассчитаны по полученным HTTP 200/503; незавершённые запросы и ошибки
транспорта учтены отдельно в CSV/JSON. На границе остановки возможна отмена запроса
общим deadline генератора; её нельзя считать доставленным HTTP 503. Внутренний
счётчик ошибок API включает такие отмены. Итоговый экспорт называет его api_failures;
в оригинальных derived-файлах первой записи он назывался http_503. Исходные файлы
сохранены, monitor-reviewed.jsonl исправляет только имя и проверяет совпадение
онлайн-предупреждений при воспроизведении. Фактический HTTP-код берётся из клиента.
Всего: {sum(r['http_200'] for r in runs)} HTTP 200, {sum(r['http_503'] for r in runs)} HTTP 503,
{sum(r['non_http_or_invalid'] for r in runs)} записей без полного валидного HTTP-ответа.
Из них {sum(r['deadline_at_stop'] for r in runs)} — context deadline exceeded на границе завершения нагрузки;
они исключены из процентилей полученных HTTP-ответов. Оценка задержек поэтому
не включает правый хвост этих незавершённых запросов.

## Проверка раннего предупреждения

Пороги зафиксированы до сбора данных в overload-plan.json. Используются только
текущее и прошлые окна; статус HTTP не влияет на предупреждение. Требуются два
последовательных пригодных окна. Проверяются давление CPU PostgreSQL, ожидание пула,
долгое получение соединения, SQL round-trip и TCP connect. Это прототип правил,
не обученная модель времени до отказа. Метрики опрашиваются примерно каждые 4 с;
фактическая длительность сбора и оценка смещения часов сохранены.

| Повтор | max_idle | HTTP 503 | Окон предупреждения | Опережение первого 503, с | Исход |
| ---: | ---: | ---: | ---: | ---: | --- |
{chr(10).join(table)}

Запусков с наблюдаемым 503: {observed}/6; раннее предупреждение перед первым 503:
{prediction_result}. Запусков с предупреждением, но без наблюдаемого
503: {unconfirmed}. Их нельзя выдавать за успешно предсказанный отказ. Наблюдение
обрывается после последней ступени; отсутствие 503 не доказывает, что его не будет
при более продолжительной или более высокой нагрузке. При малом числе событий
чувствительность и частота ложных тревог вне этого стенда не установлены.

## Объяснение и детализация

Добавлены acquire/query histograms, DBStats.WaitDuration/WaitCount, InUse/Idle/Open,
раздельные ошибки получения соединения и SQL. db.Conn включает ожидание пула,
создание TCP-соединения и протокольный обмен; это не чистое время очереди.
SQL round-trip включает сервер, сеть и чтение ответа; это не server-only CPU time.
DBStats общие для API и readiness. Дополнительно опрашиваются pg_stat_activity,
cgroup CPU/throttling, ESTABLISHED в /proc/net/tcp и неизменённый eBPF-сборщик.
[Семантика Go](https://pkg.go.dev/database/sql),
[семантика PostgreSQL](https://www.postgresql.org/docs/17/monitoring-stats.html).

Прототип выдаёт несколько совместимых признаков и кандидатов общей зависимости:
БД, Node UID, направление. В этом стенде одна БД и один узел; их совпадение нельзя
считать доказательством причины. Разделение БД по нескольким узлам ещё не проверялось.

Нормальный экспорт всегда содержит контрольные показатели каждого Pod. При тревоге
передаются текущее и два предыдущих подробных окна, затем подробности сохраняются
ещё два окна после тревоги. Сравнение сериализованных размеров есть в CSV; полный
сырой вход намеренно сохранён для аудита эксперимента. Это измерение объёма экспорта,
а не сокращение eBPF-событий, сетевого сбора или доказанная денежная экономия.

Все настройки стенда восстановлены (cleanup.json: ok=true); eBPF-исходники сверены
по SHA-256. Тесты проверяют независимость предупреждения от HTTP-исхода, сброс
подтверждений при пропусках, различение пула и TCP и сохранение индивидуальных данных.

Данные: [по запускам]({rel}/pooling-runs.csv), [медианы и разброс]({rel}/pooling-summary.csv),
[по ступеням нагрузки]({rel}/pooling-levels.csv), [предупреждения и ошибки транспорта]({rel}/prediction-evaluation.json).
[Медианы p95 по ступеням]({rel}/pooling-level-summary.csv).
Воспроизведение и ограничения: [docs/overload.md](docs/overload.md).
'''
    (ROOT/'STAGE7_REPORT.md').write_text(text,encoding='utf-8')

if __name__=='__main__': analyze(Path(sys.argv[1]).resolve())
