#!/usr/bin/env python3
"""Recompute quality from immutable predictions and render the measured report."""
import hashlib
import json
from pathlib import Path
import statistics
import sys
from compare import score,save,PLAN

ROOT=Path(__file__).resolve().parents[1]
NAMES=dict(individual='Индивидуальный',service='Service',orbits='Орбиты')


def load_case(directory,label):
    result=json.loads((directory/(label+'-comparison.json')).read_text())
    path=directory/(label+'.json');dataset=json.loads(path.read_text())
    if hashlib.sha256(path.read_bytes()).hexdigest()!=result['sha256']:raise ValueError('input changed after benchmark')
    raw=[json.loads(line) for line in (directory/'benchmarks.jsonl').read_text().splitlines()]
    for mode in PLAN['modes']:
        pred=[json.loads(line) for line in (directory/(label+'-'+mode+'.jsonl')).read_text().splitlines()]
        old=result['modes'][mode]['quality']
        result['modes'][mode]['quality']=score(dataset,pred,mode)
        result['modes'][mode]['quality']['output_gzip_bytes']=old['output_gzip_bytes']
        legacy_peak=result['modes'][mode].pop('peak_rss_bytes_before_memory_probe',None)
        if legacy_peak is not None:result['modes'][mode]['launcher_inclusive_maxrss_bytes_not_used']=legacy_peak
        values=[r['setup_cpu_seconds'] for r in raw if r['dataset']==label and r['mode']==mode]
        result['modes'][mode]['setup_cpu_seconds']=dict(median=statistics.median(values),min=min(values),max=max(values))
    i,o=result['modes']['individual'],result['modes']['orbits']
    ratios=[]
    for name,it in i['quality']['trials'].items():
        ot=o['quality']['trials'][name]
        a,b=it['first_correct_seconds'],ot['first_correct_seconds']
        ratios.append(b/a-1 if a is not None and b is not None else None)
    delay=max(ratios) if ratios and all(r is not None for r in ratios) else None
    c=result['criteria'];c['extra_missed_trials']=o['quality']['missed_localizations']-i['quality']['missed_localizations'];c['max_paired_latency_increase']=delay
    c['passed']=c['cpu_reduction']>=.3 and c['model_memory_reduction']>=.3 and c['extra_missed_trials']<=0 and delay is not None and delay<=.1
    result['quality_scope']='injected TCP faults; not arbitrary application errors'
    result['application_error_confound']=dataset['source']=='live-kind-stage5' and result['pods']==100
    if result['application_error_confound']:
        c['quality_validated_for_whole_service']=False
    result['input_window_bytes']=sum(len(json.dumps(f['window'],separators=(',',':')).encode())+1 for f in dataset['frames'])
    result['topology_json_bytes']=len(json.dumps(dataset['graph'],separators=(',',':')).encode())
    result['frame_count']=len(dataset['frames'])
    save(directory/(label+'-comparison.json'),result)
    return result


def render(replay_dir,live_dir):
    cleanup=json.loads((live_dir/'cleanup.json').read_text())
    if not cleanup['ok']:raise ValueError('stand restoration not verified')
    cases=[load_case(replay_dir,'replay-3')]+[load_case(live_dir,f'live-{n}') for n in (10,30,100)]
    synthetic=[load_case(replay_dir,f'replay-{n}') for n in (10,30,100)]
    def med(case,mode,key):return case['modes'][mode][key]['median']
    def pct(x):return '—' if x is None else f'{100*x:.1f}%'
    perf=[];quality=[];criteria=[];data=[];rss=[]
    for case in cases:
        n=case['pods']
        for mode in PLAN['modes']:
            m=case['modes'][mode];q=m['quality'];sw=q['service_windows'];pw=q['pod_windows']
            cpu=m['core_cpu_ns_per_window'];export=m['export_cpu_ns_per_window']
            perf.append(f"| {n} | {NAMES[mode]} | {cpu['median']/1000:.3f} ({cpu['min']/1000:.3f}–{cpu['max']/1000:.3f}) | {export['median']/1000:.3f} | {m['model_payload_bytes']['median']:.0f} | {m['retained_heap_bytes_per_analyzer']['median']:.0f} |")
            local='—' if pw is None else f"{pw['fp']} / {pw['fn']}"
            latency='—' if q['latency_median_seconds'] is None else f"{q['latency_median_seconds']:.2f}"
            quality.append(f"| {n} | {NAMES[mode]} | {sw['fp']} / {sw['fn']} | {q['missed_trials']}/{len(q['trials'])} | {local} | {latency} | {q['covered_scored_windows']}/{q['scored_windows']} |")
            data.append(f"| {n} | {NAMES[mode]} | {m['output_bytes']['median']/case['frame_count']:.0f} | {m['output_bytes']['median']:.0f} | {q['output_gzip_bytes']} |")
            rss.append(f"| {n} | {NAMES[mode]} | {m['rss_bytes']['median']/1048576:.2f} | {m['setup_cpu_seconds']['median']*1e6:.0f} |")
        c=case['criteria'];heap=1-med(case,'orbits','retained_heap_bytes_per_analyzer')/med(case,'individual','retained_heap_bytes_per_analyzer')
        criteria.append(f"| {n} | {pct(c['cpu_reduction'])} | {pct(c['model_memory_reduction'])} | {pct(heap)} | {c['extra_missed_trials']} | {pct(c['max_paired_latency_increase'])} | {'да' if c['passed'] else 'нет'} |")
    synthetic_rows=[]
    for case in synthetic:
        c=case['criteria'];synthetic_rows.append(f"| {case['pods']} | {pct(c['cpu_reduction'])} | {pct(c['model_memory_reduction'])} | {case['modes']['service']['quality']['missed_trials']}/9 | {case['modes']['orbits']['quality']['missed_trials']}/9 |")
    transitions=[]
    for case in cases:
        for mode in PLAN['modes']:
            m=case['modes'][mode]['quality']['all_service_windows']
            transitions.append(f"| {case['pods']} | {NAMES[mode]} | {m['tp']} | {m['fp']} | {m['fn']} | {m['tn']} |")
    source_links=[]
    for directory,labels in [(replay_dir,[f'replay-{n}' for n in (3,10,30,100)]),(live_dir,[f'live-{n}' for n in (10,30,100)])]:
        for label in labels:
            rel=(directory/(label+'-comparison.json')).relative_to(ROOT).as_posix();source_links.append(f'- [{label}]({rel})')
    total_requests=0;http_errors={};restored=0;drops=0;packets=0
    for path in live_dir.glob('requests-*.jsonl'):
        for line in path.read_text().splitlines():
            r=json.loads(line);total_requests+=1
            if r['status']!=200 or r.get('error'):
                key='canceled_at_shutdown' if 'context canceled' in r.get('error','') else str(r['status'])+':'+r.get('error','http_error');http_errors[key]=http_errors.get(key,0)+1
    for path in live_dir.glob('*.json'):
        if not path.name.startswith(('10-delay','10-errors','10-all','30-delay','30-errors','30-all','100-delay','100-errors','100-all')):continue
        lease=json.loads(path.read_text());restored+=bool(lease['restored'])
        child=next(q for q in lease['qdisc_fault_stats'] if q['handle']=='4b10:');drops+=child['drops'];packets+=child['packets']
    text=f"""# Этап 5: сравнение анализаторов

Сравнение выполнено локально в ветке `codex/analyzer-comparison`.
Ядро Go/eBPF-монитора сохранено. Добавлен отдельный `cmd/analyzer` с тремя режимами.
Проверены запись настоящего опыта с **3 Pod** и новые живые опыты на **10, 30 и 100 Pod**.
Для каждой размерности все реализации получают одинаковые счётчики и расписание.
Сначала получена живая запись, затем анализаторы по отдельности проиграли её;
они не запускались одновременно как три Kubernetes-сервиса.

**Целевой набор условий не достигнут:** экономия CPU расчёта орбит относительно
индивидуальных моделей не подтверждена. Память моделей уменьшается, но это не
означает такое же сокращение всей памяти процесса. Точные значения и качество ниже.
На 100 Pod обнаружены дополнительные прикладные HTTP 503; там оценка качества
относится только к размеченным TCP-вмешательствам и не доказывает отсутствие
пропусков других неисправностей сервиса.

## CPU и память состояния

Медианы пяти отдельных запусков; диапазон CPU указан в скобках. Время — на одно
окно всех Pod. «CPU + JSON» включает сериализацию собственного формата режима.
Heap включает модели, подтверждения, рабочие массивы, группировки и буферы ответа;
общий вход и неизменяемая топология не копируются при измерении heap.

| Pod | Режим | CPU, мкс/окно (min–max) | CPU + JSON, мкс/окно | Модели, байт | Удерживаемый heap, байт |
| ---: | --- | ---: | ---: | ---: | ---: |
{chr(10).join(perf)}

Относительный эффект орбит против индивидуальной статистики. Отрицательное
«снижение CPU» означает увеличение затрат. Полный критерий требует одновременно
≥30% снижения CPU, ≥30% снижения памяти моделей, отсутствия дополнительных
пропусков корректной локализации и ≤10% задержки каждой парной детекции.

| Pod | Снижение CPU | Снижение памяти моделей | Снижение всего heap | Доп. пропуски локализации | Макс. рост времени | Все условия |
| ---: | ---: | ---: | ---: | ---: | ---: | --- |
{chr(10).join(criteria)}

RSS — весь процесс с Go runtime, входным датасетом и топологией. Он шумнее маленьких
моделей и не заменяет измерение heap. RSS снят до размножения моделей для проверки
памяти. `ru_maxrss` исключён: он включает предшествовавшую exec память запускающего
процесса и не даёт чистого пика анализатора. `/proc/self/statm` даёт приблизительный
текущий RSS. Подготовка топологии не включена в CPU на окно, но приведена отдельно.
RSS снят после непрерывного нагрузочного replay; при реальном темпе одного окна
в 12 с профиль выделений памяти может отличаться.

| Pod | Режим | RSS, МиБ | Подготовка, мкс |
| ---: | --- | ---: | ---: |
{chr(10).join(rss)}

## Ложные тревоги и пропуски

Оценочные окна выбраны заранее. Для 3 Pod — 47 окон записи этапа 4 и девять
вмешательств. Для каждого нового масштаба — семь оценочных окон из 17, три
вмешательства: задержка одного, ошибки одного, задержка всех. Здесь `FP / FN`
считаются по окнам, пропущенные вмешательства — по событиям целиком.
Сервисная агрегация не поддерживает локализацию: она отмечена «—», а не нулём ошибок.
**Для 100 Pod эти счётчики оценивают только расписание TCP-инъекций.** Дополнительные
HTTP-сбои не размечены как независимые аномалии, поэтому нулевые FP/FN в этой строке
не являются доказательством чистого качества всего сервиса.

| Pod | Режим | FP / FN сервиса | Пропущено вмешательств | FP / FN по Pod | Медиана обнаружения, с | Покрытие окон |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
{chr(10).join(quality)}

Для индивидуального и орбитального режимов время требует точного набора Pod
и правильного признака общей деградации. У Service измеряется только сервисная
тревога — более слабое требование. Метки недоступны анализатору и используются
только после получения предсказаний. В исходных JSON сохранены матрицы общей
деградации, покадровые предсказания и время каждого вмешательства.
Латентность восстановлена по времени получения оконных счётчиков. Равенство
времени означает совпадение окна обнаружения в этой записи, с дискретностью
фактически полученных окон. Они настроены на 10–12 с, но при работе со 100
очередями интервалы длиннее; их длительности сохранены. Это не замер сквозной
доставки до отдельного сервиса анализатора.

С учётом **всех** переходных окон (сервисное обнаружение):

| Pod | Режим | TP | FP | FN | TN |
| ---: | --- | ---: | ---: | ---: | ---: |
{chr(10).join(transitions)}

Переходное окно может содержать измерения до и после переключения; метка задаётся
состоянием инжектора при получении результата. Подтверждение двумя окнами создаёт
ожидаемую задержку и остаточные тревоги; они не удалены из этой таблицы.

## Объём данных

Входные оконные счётчики одинаковы для трёх режимов, поток eBPF не уменьшен.
Выходы имеют разные гарантии: индивидуальный сохраняет все значения Pod,
Service — агрегат, орбиты — эталон и отдельные подозрительные/аномальные Pod.
Экономия выходных байтов не означает сохранения всей индивидуальной телеметрии.
Словарь идентичностей/топологии передаётся отдельно; его размер есть в JSON отчёта.

| Pod | Режим | Выход, байт/окно | JSONL за опыт, байт | gzip за опыт, байт |
| ---: | --- | ---: | ---: | ---: |
{chr(10).join(data)}

## Контрольное моделирование масштабирования

Дополнительно одна запись трёх Pod расширена до одинакового расписания на 10/30/100
идентичностей. Одиночный сбой и его хвост восстановления остаются у одного Pod.
Это **синтетическое расширение**, не живые Kubernetes-наблюдения; оно не смешано
с таблицами живых масштабов выше.
Синтетика повторяет значения исходных трёх Pod, поэтому стоимость сортировки
медиан/MAD может отличаться от живой записи с множеством разных значений.

| Размер | Снижение CPU орбит | Снижение памяти моделей | Service: пропуски | Орбиты: пропуски |
| ---: | ---: | ---: | ---: | ---: |
{chr(10).join(synthetic_rows)}

## Проверки и восстановление

В новой живой серии выполнено {total_requests} HTTP-запросов; ошибочные исходы:
`{json.dumps(http_errors,ensure_ascii=False)}`. Сохранены сырые ответы `/pods`,
Kubernetes-инвентарь, расписание, счётчики очередей и HTTP-журналы.
Подтверждено снятие {restored} очередей Pod; через netem прошло {packets} пакетов,
отброшено {drops}. Настройки API, PostgreSQL и число CoreDNS восстановлены,
API возвращён к трём репликам. Обычный монитор продолжает работать.

HTTP-аудит: 10 Pod — 36 ответов 503; 30 Pod — 35; 100 Pod — 9685 и 185 отмен при
остановке генератора. В начале 100-Pod опыта HTTP-запросы успешны, затем ошибки
возникают шире одиночной инъекции и сохраняются в хвосте восстановления. Многие
из них не сопровождаются ошибкой установления TCP. Причина этих прикладных
ошибок не установлена: детектор измеряет TCP, не результат SQL. Масштаб 100
не принимается как чистое доказательство полной точности сервиса или критерия
«ноль дополнительных пропусков» за пределами размеченных TCP-сбоев.
Подробности: `experiments/results/{live_dir.name}/http-audit.json`.

Пройдены Go-тесты проекта и `go vet`; race-тесты нового анализатора и орбит;
проверки совпадения орбит с явным S₃, ложной симметрии, подтверждения, потери
телеметрии, общего отказа, разбавления одиночной аномалии сервисным средним;
Python-тесты подсчёта и корректности расширения записи.
Предварительная проба `compare-20261205-004502` не включена в финальные таблицы:
исправлено распространение хвоста восстановления одиночного сбоя при синтетическом
расширении, добавлен тест, контрольные измерения выполнены заново.

## Что это означает

На лёгких EWMA-моделях индивидуальная статистика дёшева. Орбиты сохраняют
локализацию при разделяемой модели, но добавляют вычисление медианы и MAD.
Группировка по Service быстрее и компактнее, однако усреднение может скрыть
одиночный неисправный экземпляр. Для этих одинаковых Pod разбиение на орбиты
совпадает с Service; выгода отдельного математического аппарата здесь не доказана.

Это небольшой опыт на одной Node и сильных заданных сбоях; соседние окна
коррелируют. На каждой новой размерности всего по одному вмешательству каждого
вида. Нулевые FP/FN в такой серии не означают гарантированную точность.
Результаты CPU относятся к обработке окон анализатором, не ко всему eBPF-монитору,
сырому потоку событий, Kubernetes или PostgreSQL. Пороги выбраны для локального стенда.

Повторить: `.\\compare.ps1` и `.\\compare.ps1 -Live` последовательно.
[Методика, ограничения и устройство](docs/comparison.md).
Основные машинные результаты:

{chr(10).join(source_links)}
"""
    return text

if __name__=='__main__':
    replay,live=map(Path,sys.argv[1:3])
    (ROOT/'STAGE5_REPORT.md').write_text(render(replay.resolve(),live.resolve()),encoding='utf-8')
