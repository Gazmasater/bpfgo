"""Evaluate frozen forecasts on client outcomes, with lead bounds and censoring."""
import argparse
import bisect
from collections import Counter
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path
import statistics as st
from overload import Monitor

ROOT=Path(__file__).resolve().parents[1]
def rows(path): return [json.loads(l) for l in path.read_text(encoding='utf-8').splitlines()]
def utc(s): return dt.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()
def quantile(v,p):
    if not v: return None
    v=sorted(v); k=(len(v)-1)*p; i=int(k)
    return v[i]+(v[min(i+1,len(v)-1)]-v[i])*(k-i)
def write_csv(path,values):
    if not values: return
    with path.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=list(values[0])); w.writeheader(); w.writerows(values)

def outcome(lead_low,lead_high,warning_high,end,minimum,horizon):
    """Classify an episode using conservative bounds; no credit for stale alarms."""
    if lead_low is not None:
        if lead_high<=0: return 'after_failure'
        if lead_low>=minimum and lead_high<=horizon: return 'useful'
        if lead_low>=0 and lead_high<minimum: return 'insufficient_lead'
        if lead_low>horizon: return 'false_for_horizon'
        return 'clock_boundary_ambiguous'
    if warning_high+horizon<=end: return 'false_for_horizon'
    return 'right_censored'

def warning_bounds(time_value,requests,offset,error):
    # Map corrected UTC to the client's monotonic elapsed time. WSL wall-clock
    # steps must not become invented seconds of lead. Bracketing completions
    # give wider bounds when a warning lies in a wall-clock jump or traffic gap.
    samples=sorted((utc(r['completed_utc']),r['elapsed_seconds']) for r in requests if r.get('completed_utc'))
    times=[x[0] for x in samples]; t=time_value+offset
    lo=bisect.bisect_right(times,t-error)-1; hi=bisect.bisect_left(times,t+error)
    if lo<0 or hi>=len(samples): return None
    lower=samples[lo][1]; upper=samples[hi][1]
    if upper<lower: return None
    # A backwards wall-clock step makes this conversion non-unique.
    if any(b[1]<a[1]-.1 for a,b in zip(samples,samples[1:])): return None
    return lower,upper

def validate_completed(plan,completed,allow_incomplete=False):
    expected={f'repeat-{rep}-idle-{idle}' for rep in range(plan['repeats']) for idle in plan['max_idle_variants']}
    assert len(completed)==len(set(completed)), 'duplicate completed repetition'
    assert set(completed)<=expected, 'unexpected completed repetition'
    if allow_incomplete:
        assert plan.get('stage')=='8-negative-control', 'only interrupted controls can be supplemental'
        assert completed, 'no complete repetitions to analyze'
    else:
        assert set(completed)==expected, 'incomplete series; do not score as a complete cohort'

def analyze(directory,allow_incomplete=False):
    plan=json.loads((directory/'overload-plan.json').read_text())
    evaluation=plan['evaluation']; minimum=evaluation['min_lead_seconds']; horizon=evaluation['horizon_seconds']
    completed=json.loads((directory/'completed.json').read_text())
    validate_completed(plan,completed,allow_incomplete)
    provenance=json.loads((directory/'provenance.json').read_text())
    assert hashlib.sha256((directory/'overload-plan.json').read_bytes()).hexdigest()==provenance['plan_sha256']
    assert all(hashlib.sha256((ROOT/p).read_bytes()).hexdigest()==h for p,h in provenance['ebpf_sha256'].items())
    assert hashlib.sha256((ROOT/'experiments/overload.py').read_bytes()).hexdigest()==provenance['source_sha256']['experiments/overload.py']
    driver_hash=provenance['driver_sha256']
    drivers=[ROOT/'bin/bpfgo-faultload',ROOT/'bin/archive'/driver_hash/'bpfgo-faultload']
    assert any(p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest()==driver_hash for p in drivers), 'matching load generator binary missing'
    assert plan['thresholds']==json.loads((ROOT/'experiments/overload-plan.json').read_text())['thresholds']
    assert json.loads((directory/'cleanup.json').read_text())['ok']
    runs=[]; episodes=[]; levels=[]; quality=[]; previous_uids=set()
    cohort='steady30' if plan.get('stage')=='8-negative-control' else 'ramp30-300'
    for name in completed:
        case=directory/name; repeat=int(name.split('-')[1]); idle=int(name.split('-')[3])
        features=rows(case/'features.jsonl'); online=rows(case/'monitor.jsonl'); requests=rows(case/'requests-ramp.jsonl'); raw=rows(case/'raw.jsonl')
        assert len(raw)==len(features)+1 and len(features)==len(online)
        replay=Monitor(plan['thresholds'])
        for frame,prediction in zip(features,online):
            reconstructed=replay.step(frame)
            assert all(reconstructed[k]==prediction[k] for k in ('warning','reasons','shared_candidates','individual'))
            assert len(prediction['individual'])==plan['pods']
        before=json.loads((case/f'kubernetes-{plan["pods"]}.json').read_text())
        after=json.loads((case/'pods-after.json').read_text())['items']
        uids={p['metadata']['uid'] for p in before}
        changed=uids!={p['metadata']['uid'] for p in after if not p['metadata'].get('deletionTimestamp')}
        restarted=any(s['restartCount'] for p in after for s in p['status'].get('containerStatuses',[]))
        reused=len(uids&previous_uids); previous_uids=uids
        assert not reused, 'stage 8 requires fresh API Pods for each repetition'
        clock=json.loads((case/'clock.json').read_text()); endclock=json.loads((case/'clock-end.json').read_text())
        a,b=clock['node_minus_sampler_seconds'],endclock['node_minus_sampler_seconds']
        clock_error=max(clock['uncertainty_seconds'],endclock['uncertainty_seconds'])+abs(a-b)
        start_utc=utc(features[0]['details']['observed_at'])-features[0]['seconds']
        end_utc=utc(features[-1]['observed_at'])
        received=[r for r in requests if r['status'] in (200,503) and not r.get('error')]
        failures=[r for r in requests if r['status']==503]
        first=min((r['elapsed_seconds'] for r in failures),default=None)
        end=max(r['elapsed_seconds'] for r in requests)
        starts=[]; was_warning=False
        for r in online:
            if r['warning'] and not was_warning: starts.append(r)
            was_warning=r['warning']
        case_episodes=[]
        for number,r in enumerate(starts,1):
            emitted=utc(r['emitted_utc']); alpha=max(0,min(1,(emitted-start_utc)/max(1,end_utc-start_utc)))
            offset=a+(b-a)*alpha
            bounds=warning_bounds(emitted,requests,offset,clock_error)
            lower,upper=bounds if bounds else (None,None)
            lead_low=first-upper if first is not None and bounds else None
            lead_high=first-lower if first is not None and bounds else None
            classification=outcome(lead_low,lead_high,upper,end,minimum,horizon) if bounds else 'clock_unscorable'
            entry=dict(cohort=cohort,case=name,repeat=repeat,max_idle=idle,episode=number,sequence=r['sequence'],
                emitted_utc=r['emitted_utc'],warning_elapsed_low=lower,warning_elapsed_high=upper,
                first_503_elapsed=first,lead_low=lead_low,lead_high=lead_high,
                outcome=classification,reasons=';'.join(r['reasons']))
            case_episodes.append(entry); episodes.append(entry)
        useful=[r for r in case_episodes if r['outcome']=='useful']
        early=[r for r in case_episodes if r['lead_high'] is not None and r['lead_high']>0]
        primary=('useful' if useful else 'not_predicted_in_horizon') if first is not None else 'no_503_observed'
        best=useful[0] if useful else (early[0] if early else None)
        reliable=[f for f in features if f['reliable']]
        seconds=raw[-1]['monotonic']-raw[0]['monotonic']
        # CPU is independently sampled; eBPF loss must not silently remove the
        # busiest CPU windows from the resource-cost summary.
        cpu_values=[r.get('pg_cpu',{}).get('usage_usec') for r in raw]
        cpu_valid=all(v is not None for v in cpu_values) and all(b>=a for a,b in zip(cpu_values,cpu_values[1:]))
        core_seconds=(cpu_values[-1]-cpu_values[0])/1e6 if cpu_valid else None
        pending_drops=0
        for i,frame in enumerate(features):
            old=raw[i].get('ebpf',{}).get('health',{}); new=raw[i+1].get('ebpf',{}).get('health',{})
            changes={k:new.get(k,0)-v for k,v in old.items() if new.get(k)!=v and k!='unattributed_events'}
            pending_drops+=max(0,changes.get('pending_queue_dropped',0))
            quality.append(dict(cohort=cohort,case=name,sequence=frame['sequence'],reliable=frame['reliable'],
                errors=json.dumps(raw[i+1]['errors']),health_changes=json.dumps(changes,sort_keys=True),
                app_scrape_errors=sum(bool(r.get('error')) for r in raw[i+1].get('apps',[]))))
        dropped=sum(r.get('error')=='scheduler_dropped' for r in requests)
        # Source JSON logs include a Kubernetes prefix; extract only category counts.
        log_errors={}
        request_start=min(utc(r['started_utc']) for r in requests if r.get('started_utc'))
        request_end=max(utc(r['completed_utc']) for r in requests if r.get('completed_utc'))
        for line in (case/'api.log').read_text().splitlines():
            pos=line.find('{')
            if pos<0: continue
            try: log=json.loads(line[pos:])
            except json.JSONDecodeError: continue
            if not log.get('time') or not request_start<=utc(log['time'])<=request_end+1: continue
            if log.get('level')=='ERROR':
                text=log.get('error','')
                category=('acquire' if log.get('stage')=='acquire' else 'query')+(' / canceled' if 'context canceled' in text else ' / timeout' if 'timeout' in text or 'deadline exceeded' in text else ' / other')
                log_errors[category]=log_errors.get(category,0)+1
        (case/'error-categories.json').write_text(json.dumps(log_errors,indent=2)+'\n')
        summary=dict(cohort=cohort,case=name,repeat=repeat,max_idle=idle,http_200=sum(r['status']==200 for r in received),http_503=len(failures),
            other_or_transport=len(requests)-len(received),scheduler_dropped=dropped,
            load_valid=dropped/max(1,len(requests))<=.01 and not changed and not restarted,
            first_503_seconds=first,primary=primary,lead_low=best['lead_low'] if best else None,lead_high=best['lead_high'] if best else None,
            warning_episodes=len(case_episodes),false_episodes=sum(r['outcome']=='false_for_horizon' for r in case_episodes),
            censored_episodes=sum(r['outcome']=='right_censored' for r in case_episodes),
            clock_ambiguous_episodes=sum(r['outcome'].startswith('clock_') for r in case_episodes),
            observation_seconds=end,reliable_windows=len(reliable),total_windows=len(features),
            reliable_seconds=min(end,sum(f['seconds'] for f in reliable)),
            pending_queue_drops=pending_drops,
            acquire_timeout_errors=log_errors.get('acquire / timeout',0),query_timeout_errors=log_errors.get('query / timeout',0),
            warning_windows=sum(r['warning'] for r in online),p95_ms=quantile([r['latency_ms'] for r in received],.95),
            pg_cpu_core_seconds=core_seconds,pg_cpu_mean_cores=core_seconds/seconds if core_seconds is not None and seconds else None,
            clock_offset_change=b-a,clock_bound_seconds=clock_error,pods_changed=changed,pods_restarted=restarted)
        runs.append(summary)
        for rate in sorted(set(plan['rates_per_pod'])):
            selected=[r for r in requests if r.get('offered_rps_per_pod')==rate]
            valid=[r for r in selected if r['status'] in (200,503) and not r.get('error')]
            levels.append(dict(cohort=cohort,case=name,max_idle=idle,offered_rps=rate*plan['pods'],records=len(selected),http_503=sum(r['status']==503 for r in selected),
                scheduler_dropped=sum(r.get('error')=='scheduler_dropped' for r in selected),p95_ms=quantile([r['latency_ms'] for r in valid],.95)))
    write_csv(directory/'forecast-runs.csv',runs); write_csv(directory/'forecast-episodes.csv',episodes); write_csv(directory/'forecast-levels.csv',levels)
    write_csv(directory/'telemetry-quality.csv',quality)
    stats=[]
    for idle in plan['max_idle_variants']:
        for metric in ('http_503','p95_ms','pg_cpu_core_seconds','first_503_seconds','lead_low','lead_high','false_episodes'):
            v=[r[metric] for r in runs if r['max_idle']==idle and r[metric] is not None]
            stats.append(dict(cohort=cohort,max_idle=idle,metric=metric,n=len(v),median=st.median(v) if v else None,min=min(v) if v else None,max=max(v) if v else None))
    write_csv(directory/'forecast-summary.csv',stats)
    return plan,runs,episodes,stats

def report(directories,plan,runs,episodes,stats,interrupted=None):
    directory=directories[0]
    rel=directory.relative_to(ROOT).as_posix()
    observed=[r for r in runs if r['cohort']=='ramp30-300' and r['first_503_seconds'] is not None and r['load_valid']]
    useful=[r for r in observed if r['primary']=='useful']
    negatives=[r for r in runs if r['first_503_seconds'] is None and r['load_valid']]
    negative_hours=sum(r['observation_seconds'] for r in negatives)/3600
    available_negative_hours=sum(r['reliable_seconds'] for r in negatives)/3600
    false_negative=sum(r['false_episodes'] for r in negatives)
    false_all=sum(e['outcome']=='false_for_horizon' for e in episodes)
    steady=[r for r in runs if r['cohort']=='steady30']
    steady_false=sum(r['false_episodes']>0 and r['first_503_seconds'] is None for r in steady)
    steady_warned=sum(r['warning_episodes']>0 for r in steady)
    steady_clock=sum(r['clock_ambiguous_episodes']>0 for r in steady)
    false_reasons=Counter(reason for e in episodes if e['cohort']=='steady30' and e['outcome']=='false_for_horizon' for reason in e['reasons'].split(';') if reason)
    reason_text=', '.join(f'`{reason}`: {count}' for reason,count in sorted(false_reasons.items())) or 'нет'
    ramp=[r for r in runs if r['cohort']=='ramp30-300']
    availability=sum(r['reliable_windows'] for r in ramp)/max(1,sum(r['total_windows'] for r in ramp))
    valid_cases={(r['cohort'],r['case']) for r in runs if r['load_valid']}
    scorable=[e for e in episodes if (e['cohort'],e['case']) in valid_cases and e['outcome'] in ('useful','false_for_horizon','insufficient_lead')]
    precision=sum(e['outcome']=='useful' for e in scorable)/len(scorable) if scorable else None
    def fmt(x): return '—' if x is None else f'{x:.2f}'
    table=[]
    for r in runs:
        lead='—' if r['lead_low'] is None else f"{r['lead_low']:.2f}–{r['lead_high']:.2f}"
        table.append(f"| {r['cohort']} / {r['repeat']} | {r['max_idle']} | {r['http_503']} | {fmt(r['first_503_seconds'])} | {lead} | {r['false_episodes']} | {r['primary']} |")
    health_table=[f"| {r['cohort']} / {r['repeat']} / idle={r['max_idle']} | {r['reliable_windows']}/{r['total_windows']} | {r['pending_queue_drops']} | {r['scheduler_dropped']} | {r['other_or_transport']} |" for r in runs]
    extra_links='\n'.join(f'- [{d.name}]({d.relative_to(ROOT).as_posix()}/forecast-runs.csv): CSV, исходные данные и план этой серии.' for d in directories)
    pooling=[]
    for metric,label in (('http_503','HTTP 503, число'),('p95_ms','HTTP p95, мс'),('pg_cpu_core_seconds','PostgreSQL CPU, ядро-секунды')):
        values=[]
        for idle in (0,4):
            v=[r[metric] for r in ramp if r['max_idle']==idle and r['load_valid'] and r[metric] is not None]
            values.append(f'{st.median(v):.2f} ({min(v):.2f}–{max(v):.2f})' if v else '—')
        pooling.append(f'| {label} | {values[0]} | {values[1]} |')
    interrupted_note=''
    if interrupted:
        old,(_,old_runs,old_episodes,_)=interrupted
        oldrel=old.relative_to(ROOT).as_posix()
        interrupted_note=f'''Предыдущая контрольная серия [{old.name}]({oldrel}/forecast-runs.csv)
оборвалась при остановке хоста. В ней завершены {len(old_runs)} повтора из 3:
получено {sum(r['http_503'] for r in old_runs)} HTTP 503 и
{sum(e['outcome']=='false_for_horizon' for e in old_episodes)} ложных эпизодов.
Эти результаты сохранены отдельно; незавершённый повтор не оценивался.
После восстановления конфигурации вся контрольная серия выполнена заново с тем же
планом, образом приложения, генератором, монитором и порогами. Ниже основная оценка
использует новые три контроля; старые два не считаются дополнительными независимыми
повторами. Между сериями были перезапущены хост/WSL и PostgreSQL, поэтому их условия
нельзя считать полностью тождественными.
'''
    report_command='python3 experiments/overload_long_report.py '+' '.join(d.relative_to(ROOT).as_posix() for d in directories)
    if interrupted: report_command+=' --interrupted-control '+interrupted[0].relative_to(ROOT).as_posix()
    text=f'''# Этап 8: предупреждение до первого HTTP 503

На пригодных запусках с наблюдаемым 503 предупреждение за 5–60 с сработало в **{len(useful)}/{len(observed)}** случаях.
Эпизодов без 503 в течение следующих 60 с: **{false_all}**. Это результат данного стенда,
а не оценка универсальной точности или доказательство предотвращения отказа.
Предупреждения возникли в {steady_warned}/{len(steady)} контролях с постоянной низкой нагрузкой;
ложные для заданного горизонта эпизоды подтверждены в {steady_false}/{len(steady)}.
Контролей с неоцениваемыми по времени эпизодами: {steady_clock}. Отсутствие
подтверждённой ложной тревоги в них не означает отсутствие предупреждений.
В этих контролях тревога присутствовала в {sum(r['warning_windows'] for r in steady)}/{sum(r['total_windows'] for r in steady)} окон;
последовательные окна одной непрерывной тревоги не считаются отдельными эпизодами.
В основной серии надёжными были только {availability:.1%} окон. Эти два ограничения
не позволяют считать текущие правила надёжным предсказателем перегрузки.

## Зафиксированная методика

30 API Pod, общая PostgreSQL с лимитом 1 CPU, max_connections=250. Один SELECT,
max_open=4, max_idle=0 или 4, по три отдельных запуска. Нагрузка 30 → 90 → 180 →
300 запросов/с: первые три ступени по 30 с, последняя 90 с; затем до 4 с на завершение
запросов. Клиентский таймаут 3 с, API 2 с. До 32 запросов одновременно на Pod.
Перед каждым повтором новые API Pod; PostgreSQL и её данные общие между повторами.
Порядок перемешан заранее, точный план и исходники сохранены до сбора результатов.
HTTP keep-alive отключён в обоих вариантах. max_idle=0 запрещает хранение свободных
соединений, но допускает передачу соединения уже ожидающему запросу.
Генератор обращается прямо к IP каждого API Pod; readiness не перераспределяет
нагрузку. Здесь измерены ответы 503 приложения, а поведение Service/Ingress
при исчезновении готовых endpoints отдельно не проверялось.

Дополнительный контроль steady30: max_idle=0, постоянные 30 запросов/с в течение
120 с, три повтора. Он объявлен после первого ramp-запуска, до сбора контрольных
данных; пороги не менялись. Это проверка ложных тревог при создании соединений
без роста нагрузки. Его результаты отдельно помечены и не смешиваются с основной
нагрузочной серией в оценке доли предсказанных отказов.

{interrupted_note}

Пороги монитора перенесены из этапа 7 без подстройки. Предупреждение требует двух
последовательных надёжных окон. HTTP-коды и будущие данные не входят в правило.
Эпизод начинается переходом false→true; непрерывная тревога не продлевает прогноз.
Полезное опережение — 5–60 с до первого клиентского 503. Меньше 5 с — слишком поздно;
больше 60 с — истёкший прогноз. Без события полный наблюдаемый горизонт 60 с даёт
ложную тревогу для этого горизонта; неполный горизонт цензурируется. После первого
503 эпизоды исключаются из оценки прогнозов первого отказа.

## Результаты

| Показатель: медиана (min–max), 3 ramp-повтора | max_idle=0 | max_idle=4 |
| --- | ---: | ---: |
{chr(10).join(pooling)}

Процентили включают полученные HTTP 200/503; ошибки транспорта и пропуски
генератора приведены отдельно. Эффект pooling относится к этому профилю нагрузки.

| Профиль / повтор | max_idle | HTTP 503 | Первый 503, с от старта | Опережение, интервал с | Ложных эпизодов | Исход |
| ---: | ---: | ---: | ---: | --- | ---: | --- |
{chr(10).join(table)}

Причины в начале ложных эпизодов steady30: {reason_text}.
Срабатывание порога длительности получения соединения само по себе не подтверждает
приближение 503. Пороги по результатам этих контролей не подстраивались.

Доля полезных среди оценённых эпизодов: {fmt(100*precision) if precision is not None else 'не определена'}%.
Запусков без 503: {len(negatives)}; экспозиция этих запусков: {negative_hours:.4f} ч;
подтверждённых ложных эпизодов в них: {false_negative}, частота: {fmt(false_negative/negative_hours) if negative_hours else 'не определена'} /ч.
Суммарное время надёжных окон в этих запусках — около {available_negative_hours:.4f} ч;
частота относительно доступного времени монитора — {fmt(false_negative/available_negative_hours) if available_negative_hours else 'не определена'} /ч.
Длительность надёжных окон оценена по часам сэмплера, экспозиция клиента — по его
монотонным часам; это разные измерения доступности и нагрузки.
Эта короткая экспозиция не устанавливает надёжную частоту редких ложных тревог.
Неоцениваемые по времени эпизоды исключены из числителя; частоты могут быть занижены.
Правое цензурирование эпизодов: {sum(e['outcome']=='right_censored' for e in episodes)};
неоднозначность часов: {sum(e['outcome'].startswith('clock_') for e in episodes)}.
Непригодных повторов по потере предложенной нагрузки/изменению Pod: {sum(not r['load_valid'] for r in runs)}.

| Профиль / повтор / пул | Надёжные окна | Потери pending queue | Пропуски генератора | Прочие ошибки клиента |
| --- | ---: | ---: | ---: | ---: |
{chr(10).join(health_table)}

Потери pending queue относятся к пользовательской очереди событий, пока не
сопоставленных с метаданными, а не автоматически к потере сетевых пакетов.
В такие окна замороженное правило отключает прогноз целиком. Они не считаются
здоровым наблюдением; высокая доля таких окон ограничивает применимость монитора.
CPU рассчитан по собственному cgroup-счётчику на полном интервале и не исключает
занятые окна только из-за потерь eBPF-телеметрии.
В исходниках очередь ограничена 4096 записями, несопоставленные события живут до
10 с. Генератор работает через docker exec в cgroup узла вне Pod; такой cgroup
не входит в таблицу Pod UID. Это вероятный источник фоновых событий, заполняющих
очередь. По агрегированному счётчику нельзя определить, какие именно события были
отброшены и сколько среди них относилось к API→PG. Для отдельной проверки потребуется
генератор в Kubernetes Pod или диагностика очереди; в этой серии сборщик не менялся.

## Проверки и ограничения

HTTP 503 взяты из ответов клиента, отдельно от внутренних ошибок API, отмен и
пропусков генератора. Graceful drain проверен отдельным HTTP-тестом. Потери генератора,
ошибки транспорта, надёжность телеметрии и категории ошибок приложения сохранены.
Время предупреждения — фактический emitted_utc, а не начало измерительного окна.
Смещение часов узла оценено перед и после каждого запуска. Для опережения UTC
переведено в монотонное время клиента по соседним ответам; скачки настенных часов
WSL не считаются дополнительным запасом времени. Интервалы учитывают калибровку
и промежутки между ответами; пересечение границы 5/60 с считается неоднозначностью.
При несовпадении порядка UTC и монотонных отметок весь запуск консервативно
исключается из оценки времени предупреждений. Это не доказывает скачок системных
часов: генератор читает `completed_utc` и `elapsed_seconds` отдельными вызовами,
между которыми возможна задержка планировщика. В следующей версии генератора
обе отметки следует получать из одного `time.Now()`; здесь исходные записи и
замороженное правило оценки сохранены.

Онлайн-предупреждения воспроизведены с теми же входами и порогами. Контрольные метрики
всех 30 Pod сохранены в каждом окне. Общая БД и общий узел на этом стенде совпадают;
корреляция не доказывает причинную атрибуцию. SQL round-trip включает сеть и чтение
ответа. Нагрузка по Pod синхронизирована, поэтому возможны периодические всплески.
Ни автоматического предотвращения 503, ни экономии в денежном выражении не измерялось.
eBPF-исходники не менялись; после серии исходная конфигурация восстановлена.
[Сверка артефактов и восстановления]({rel}/verification-stage8.json).

Данные: [по запускам]({rel}/forecast-runs.csv), [эпизоды]({rel}/forecast-episodes.csv),
[медианы и min–max]({rel}/forecast-summary.csv), [ступени нагрузки]({rel}/forecast-levels.csv).
[Все серии вместе]({rel}/forecast-all-runs.csv), [все эпизоды]({rel}/forecast-all-episodes.csv),
[сводные медианы]({rel}/forecast-all-summary.csv).
Серии:

{extra_links}
План: [overload-long-plan.json](experiments/overload-long-plan.json).
Запуск: `python3 experiments/overload_live.py --plan experiments/overload-long-plan.json`;
отчёт: `{report_command}`.
'''
    (ROOT/'STAGE8_REPORT.md').write_text(text,encoding='utf-8')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directories',type=Path,nargs=2,help='complete ramp followed by complete control series')
    parser.add_argument('--interrupted-control',type=Path,help='supplemental complete repetitions from an interrupted control; excluded from primary estimates')
    args=parser.parse_args()
    directories=[p.resolve() for p in args.directories]
    analyzed=[analyze(d) for d in directories]
    assert analyzed[0][0].get('stage')==8, 'first series must be the stage 8 ramp'
    assert analyzed[1][0].get('stage')=='8-negative-control', 'second series must be the control'
    runs=[r for _,rr,_,_ in analyzed for r in rr]
    episodes=[e for _,_,ee,_ in analyzed for e in ee]
    stats=[s for _,_,_,ss in analyzed for s in ss]
    if len(directories)==2:
        assert json.loads((directories[0]/'negative-control-plan.json').read_text())==analyzed[1][0]
    interrupted=None
    if args.interrupted_control:
        old=args.interrupted_control.resolve()
        assert old not in directories
        interrupted=(old,analyze(old,allow_incomplete=True))
        assert json.loads((directories[0]/'negative-control-plan.json').read_text())==interrupted[1][0]
    checked=directories+([interrupted[0]] if interrupted else [])
    provenance=[json.loads((d/'provenance.json').read_text()) for d in checked]
    assert len({p['image'] for p in provenance})==1, 'application image changed between cohorts'
    verification=dict(ok=True,verified_utc=dt.datetime.now(dt.timezone.utc).isoformat(),
        checks=['frozen plan hashes','unchanged stage 7 thresholds','eBPF source hashes','monitor hash',
                'load generator binary hash','same application image','online warning replay',
                'all Pod control metrics present','fresh API Pod UIDs','raw/feature/monitor row counts',
                'successful configuration restoration'],
        primary_series=[str(d.relative_to(ROOT).as_posix()) for d in directories],
        supplemental_series=str(interrupted[0].relative_to(ROOT).as_posix()) if interrupted else None,
        primary_runs=len(runs),primary_windows=sum(r['total_windows'] for r in runs),
        cleanup={d.name:json.loads((d/'cleanup.json').read_text()) for d in checked})
    (directories[0]/'verification-stage8.json').write_text(json.dumps(verification,indent=2)+'\n',encoding='utf-8')
    write_csv(directories[0]/'forecast-all-runs.csv',runs)
    write_csv(directories[0]/'forecast-all-episodes.csv',episodes)
    write_csv(directories[0]/'forecast-all-summary.csv',stats)
    report(directories,analyzed[0][0],runs,episodes,stats,interrupted)
    print(json.dumps(runs,indent=2))
