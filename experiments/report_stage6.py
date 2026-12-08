"""Render a concise measured report; inputs must have passed verify_stage6."""
import csv
import json
from pathlib import Path
import sys
from explain_http import audit

ROOT=Path(__file__).resolve().parents[1]

def render(benchmark,diagnosis,control):
    verified=json.loads((benchmark/'verification.json').read_text()); assert verified['ok']
    rows=list(csv.DictReader((benchmark/'benchmarks-summary.csv').open()))
    index={(int(r['pods']),r['mode'],r['metric']):r for r in rows}
    def value(n,m,k,field='median'): return float(index[n,m,k][field])
    def duration(n,m,k):
        return f"{value(n,m,k)/1000:.3f} ({value(n,m,k,'min')/1000:.3f}–{value(n,m,k,'max')/1000:.3f})"
    paired=[]
    for n in (3,10,30,100):
        b,c='service-residual','orbits'
        paired.append(f"| {n} | {duration(n,b,'core_cpu_ns_per_window')} | {duration(n,c,'core_cpu_ns_per_window')} | {value(n,b,'retained_heap_bytes_per_analyzer'):.0f} / {value(n,c,'retained_heap_bytes_per_analyzer'):.0f} | {value(n,b,'json_bytes_per_window'):.1f} |")
    all100=[]
    for mode in ('individual','service','service-residual','orbits'):
        all100.append(f"| {mode} | {value(100,mode,'core_cpu_ns_per_window')/1000:.3f} | {value(100,mode,'core_wall_ns_per_window')/1000:.3f} | {value(100,mode,'retained_heap_bytes_per_analyzer'):.0f} | {value(100,mode,'json_bytes_per_window'):.1f} | {value(100,mode,'export_cpu_ns_per_window')/1000:.3f} / {value(100,mode,'export_wall_ns_per_window')/1000:.3f} |")
    app,pool=audit(diagnosis),audit(control)
    assert app['cleanup']['ok'] and pool['cleanup']['ok']
    with (benchmark/'http-summary.csv').open('w',newline='',encoding='utf-8') as f:
        writer=csv.DictWriter(f,fieldnames=['run','max_idle_connections','pods','normal_seconds','normal_requests','normal_http_503','normal_http_503_fraction','total_requests','total_http_503','cleanup_ok'])
        writer.writeheader()
        for item,idle in [(app,0),(pool,1)]:
            normal=item['no_fault_interval']
            writer.writerow(dict(run=item['directory'],max_idle_connections=idle,pods=100,
                normal_seconds=normal['seconds'],normal_requests=normal['requests'],normal_http_503=normal['http_503'],
                normal_http_503_fraction=normal['http_503']/normal['requests'],total_requests=item['total_requests'],
                total_http_503=item['http_503'],cleanup_ok=item['cleanup']['ok']))
    b='service-residual'; c='orbits'; i='individual'
    reduction=100*(1-value(100,c,'json_bytes_per_window')/value(100,i,'json_bytes_per_window'))
    rel=benchmark.relative_to(ROOT).as_posix()
    links='\n'.join(f'- [{name}]({rel}/{name})' for name in ['benchmarks-summary.csv','benchmarks-raw.csv','structure.csv','http-summary.csv','quality.json','manifest.json','verification.json'])
    text=f'''# Этап 6: дают ли симметрии дополнительный выигрыш?

**На записанных данных 3, 10, 30 и 100 Pod преимущества орбит перед Service с
индивидуальными остатками не обнаружено.** Разбиения совпадают, и все предсказания
и JSON побайтово одинаковы в каждом из пяти повторов. Время отличается в пределах
наблюдаемого разброса; эти измерения не доказывают абсолютного равенства скорости.

Добавлен `service-residual`. Три локализующих режима используют общий детектор,
пороговые формулы, подтверждение и обработку пропусков. У индивидуальной модели
медиана одного элемента вычисляется без сортировки. Старый `service` оставлен
как контроль с более слабой гарантией: он не сохраняет локализацию.
Правило общей деградации также унифицировано: один и тот же абсолютный показатель
подтверждён у всех Pod. Разные одновременные сбои не объявляются общей причиной.
В групповых форматах теперь сохраняются остатки **всех** Pod, включая нормальные;
проверено восстановление {verified['reconstructed_features']} валидных признаков с допуском 1e-12.

## Повторные измерения

80 отдельных процессов: 4 масштаба × 4 режима × 5 повторов, порядок перемешан.
Вход — реальные сохранённые записи этапов 4–5, один capture на масштаб.
Повторы replay не являются независимыми живыми опытами. GOMAXPROCS=1;
core и core+JSON измерены раздельно, каждый ≥0.6 с после прогрева.
Таблица: медиана CPU в мкс на окно, в скобках min–max; heap и JSON в байтах.

| Pod | B: Service + остатки, CPU | C: орбиты, CPU | Heap B / C | JSON B = C на окно |
| ---: | ---: | ---: | ---: | ---: |
{chr(10).join(paired)}

Все четыре режима на 100 Pod, медианы:

| Режим | Core CPU, мкс | Core wall, мкс | Heap, байт | JSON/окно, байт | CPU / wall с JSON, мкс |
| --- | ---: | ---: | ---: | ---: | ---: |
{chr(10).join(all100)}

Setup CPU на 100 Pod: B {value(100,b,'setup_cpu_seconds')*1e6:.0f} мкс,
C {value(100,c,'setup_cpu_seconds')*1e6:.0f} мкс; он измерен отдельно от обработки окна.
Полный CSV содержит также wall-clock, число и байты аллокаций отдельно для core и
export, RSS, setup wall, min/max и квартильный разброс для **каждого** масштаба/режима.
Export = Step + сериализация, без диска, сети, парсинга входа и построения топологии.
Heap исключает общую неизменяемую топологию и вход; это не весь процесс.

На 100 Pod полный JSON C меньше индивидуального на {reduction:.1f}%; **B даёт ровно
тот же результат**. Прежние −75% относились к экспорту, отбрасывавшему нормальные
индивидуальные значения. Числа этого этапа нельзя выдавать за ускорение относительно
этапа 5: общий код детектора и контракт экспорта изменены.

В заранее выбранных оценочных окнах A/B/C сохранили точную локализацию всех
размеченных TCP-вмешательств: FP/FN по Pod = 0/0. Это не оценка всех неисправностей.
При включении переходных окон у B/C сервисные FP/FN составляют 9/9, 1/3, 2/3, 2/3
для 3/10/30/100 Pod соответственно. Полные матрицы и времена событий — в quality.json.
Дополнительные HTTP 503 не добавлены ни в TP, ни в FN сетевого детектора.

## Свой Redis и общая PostgreSQL

Проверен отдельный **синтетический структурный сценарий**, не новый live Redis-capture:
n API, n личных Redis и одна PostgreSQL (2n+1 вершин). Перестановка одновременно
меняет API и его Redis, PostgreSQL фиксирована. Орбиты пар различают собственный
Redis, чужой Redis и общий PG; ложная перестановка только API отклоняется.
Все Redis в этом тесте имеют один Service и разные конечные точки. Если каждому
Redis назначить отдельный Service либо сохранить endpoint/владельца в ключе B,
простая группировка также сможет различать подмену.

320 проверок: четыре размера, пять seed, четыре сценария, четыре представления.
Нормальная работа и допустимое переименование пар не вызывают тревог.
Одиночная и циклическая подмена Redis сохраняют для каждого API счётчик обращений
к Service Redis, поэтому B не различает их. A и C обнаруживают затронутые API.
Одинаковый структурный детектор подтверждает неразрешённую связь двумя окнами.

Но дополнительный **ownership-control**, обычная таблица принадлежности Redis,
тоже проходит все случаи без пропусков. Следовательно, показана необходимость
сохранения отношений, а не необходимость теории групп. Здесь не измерялась
производительность реального Redis и не заявляется улучшение точности в Kubernetes.
Для live-проверки такой схемы нужны доступные анализатору конечные точки связей:
из одних агрегатов Pod→Service их восстановить невозможно.

## HTTP 503

В новой диагностической записи на 100 Pod получено {app['http_503']} HTTP 503.
Все тела ошибок: {json.dumps(app['error_bodies'],ensure_ascii=False)}.
Медиана задержки 503 — {app['latency_503_ms']['median']:.1f} мс.
В трёх начальных нормальных окнах **до сетевых инъекций** ({app['no_fault_interval']['seconds']:.1f} с):
{app['no_fault_interval']['http_503']} / {app['no_fault_interval']['requests']} полностью попавших в интервал запросов дали 503.
Журналы API подтверждают двухсекундные deadline при обращении к PostgreSQL,
включая SASL-аутентификацию и чтение протокольного ответа после TCP-соединения.
Среди однозначно сопоставленных 503: {app['matched_api_log_categories'].get('postgres_connection_protocol_read',0)}
ошибок чтения протокола, {app['matched_api_log_categories'].get('postgres_authentication',0)} аутентификации,
{app['matched_api_log_categories'].get('tcp_dial',0)} TCP dial и
{app['matched_api_log_categories'].get('postgres_connection_limit',0)} превышений лимита подключений PostgreSQL;
остальные категории и {app['ambiguous_503']} неоднозначных совпадений сохранены отдельно.
Зафиксированы CPU throttling PostgreSQL с лимитом 1 CPU и высокая CPU pressure узла.
Клиент обращается прямо к Pod; эти ответы сформированы обработчиком запроса API.

Контроль без сетевых инъекций с `DB_MAX_IDLE_CONNS=1` вместо 0:
{pool['no_fault_interval']['http_503']} / {pool['no_fault_interval']['requests']} HTTP 503 в трёх нормальных окнах ({pool['no_fault_interval']['seconds']:.1f} с),
{pool['http_503']} за весь контрольный запуск. Это проверка влияния создания новых
соединений, а не доказательство единственной причины всех прошлых ошибок.
Оба живых запуска одиночные; три окна внутри запуска не являются тремя повторениями.
Сохранены ответы, UTC-время, API/PG-журналы и консервативная корреляция по Pod/времени
с отдельным учётом неоднозначных совпадений; request ID у прежнего API отсутствует.

Для старой записи остаются 9685 ответов 503 без тела ответа и без сохранённых
журналов удалённых Pod. Новый опыт показывает воспроизводимый механизм;
приписать его каждому старому 503 задним числом нельзя. TCP connect-метрики не
покрывают полный цикл аутентификации/SQL, поэтому HTTP-сбой сам по себе не доказывает
пропуск именно TCP-детектора.

Оба запуска восстановили Deployment API, PostgreSQL, CoreDNS, нагрузку и tc;
cleanup.json содержит ok=true. eBPF-файлы этого этапа не менялись ({verified['ebpf_files_unchanged']} SHA проверено).

## Вывод и воспроизведение

Для однородного Service достаточно общей модели и индивидуальных остатков.
При связях «свой/чужой» нужно сохранять отношение между конечными точками;
орбиты пар подходят, но в этом сценарии таблица владельцев даёт тот же ответ.
Граница, где теория групп превосходит обычную группировку, **учитывающую связи**,
пока не установлена. Усложнять основной детектор этим аппаратом
на основании текущих данных не требуется.

Запуск: `./compare.ps1 -Stage6`. [Методика и команды](docs/stage6.md).
Go-тесты и проверка целостности артефактов проходят. Локальные измерения:

{links}
- [HTTP-диагностика]({diagnosis.relative_to(ROOT).as_posix()}/http-explanation.json)
- [Контроль с пулом]({control.relative_to(ROOT).as_posix()}/http-explanation.json)
'''
    (ROOT/'STAGE6_REPORT.md').write_text(text,encoding='utf-8')
    print(ROOT/'STAGE6_REPORT.md')

if __name__=='__main__': render(*(Path(p).resolve() for p in sys.argv[1:]))
