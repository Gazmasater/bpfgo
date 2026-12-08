# Журнал этапа 12

Основная серия: `experiments/results/stage12-20261205-222306`.
Прогнозирование не разрабатывается. Этапы 10 и 11 не изменяются; исходные хеши
сохранены в protected-before.json. Первичный аудит 25 старых импульсных прогонов
показал высокое ограничение PG CPU в доступных 23 исходных фрагментах (обычно
90–100% периодов), 35 перезапусков PG за эти прогоны, отсутствие heavyweight Lock
ожиданий в их сохранённых исходных снимках. LWLock старый агрегат не выделял.

## Пилоты и подготовка

- pilot-000: только подготовка; старый stage11control отверг иной scope.
  Новые управляющие HTTP-запросы реализованы отдельно, старый контроллер не изменён.
  cleanup ok; измерительной нагрузки не было.
- pilot-003: 30 Pod, PG .25 CPU, 435 RPS, прежний прогрев пула, 180 с.
  После 12 с: ошибки 7,42%, 41/168 секунд p95≥200 мс; один перезапуск PG.
  Kubernetes event прямо сообщает restart после liveness failure. Затем восстановился.
- pilot-004: то же, но до нагрузки шесть SQL-запросов на каждом из четырёх
  удерживаемых соединений каждого Pod. Ошибок и SLO-секунд нет, PG без перезапуска.
- pilot-005: прежний прогрев, PG 1 CPU. Ошибок и SLO-секунд нет, PG без перезапуска.
- Во всех трёх пилотах нет swap/OOM у исследуемых процессов, heavyweight blockers
  не наблюдались. В плохом пилоте наблюдались LWLock ProcArray/LockManager,
  рост pool waiting и смена backend PID. Это предварительная причинная гипотеза,
  не независимое подтверждение. Полный анализ сохранён в analysis каждого случая.

PostgreSQL 17.7 взят по зафиксированному digest из kind. Экспорт OCI из node
не получился из-за отсутствовавшего layer content; скачан именно записанный digest
bb377b7239d2774ac8cc76f481596ce96c5a6b5e9d141f6d0a0ee371a6e7c0f2, не плавающий tag.
Для native Linux используется тот же образ файловой системы через chroot, сервер
запускается обычным процессом WSL Ubuntu под systemd/cgroup, без Docker namespace.
Это не bare-metal Linux. Ресурсные ограничения проверяются через cpu.max/memory.max.

Docker smoke успешен. Две native подготовки сохранены как неудачные: отсутствие
UID 65532 в NSS systemd (затем используется setpriv с тем же числовым UID), затем
слишком ранний readiness запрос до bind. Добавлено ограниченное ожидание готовности.
smoke-linux-3 успешен: 600 настоящих запросов, без ошибок. Все подготовки очищены.
На исходный go-lab и сторонний market-impact PostgreSQL настройки не менялись.

## Версии наблюдателя и время

Первоначальная версия записывала UTC и относительное Go monotonic time. В пилотах
обнаружен дрейф UTC относительно monotonic до ~1,8 с за три минуты. Перед независимой
серией наблюдатель дополнен абсолютным CLOCK_MONOTONIC и корректной остановкой после
полного JSON-кадра. К неизменённому генератору добавлен отдельный clock wrapper,
адаптированный из stage11clock для расположения бинарника рядом с wrapper.
Бинарники приложения и генератора не изменились; старый build.json сохранён отдельно.
Независимые данные используют main-wrapped.jsonl с исходной строкой каждого запроса
и границами CLOCK_MONOTONIC. Анализ проверяет неопределённость привязки <100 мс.

V2 наблюдатель сохраняет полные TCP-таблицы всех namespace; они велики из-за TIME_WAIT
при DisableKeepAlives в исходном генераторе. Не менять бинарник во время одной серии.
Перед длительной/масштабной серией целесообразно убрать API TCP-таблицы, сохранив
исходные snmp/netstat/sockstat (включая retransmission/drop/backlog counters) и полные
таблицы PostgreSQL; оформить это как новую версию измерителя, сохранив предыдущую.
Сами API/генератор и правила оценки при этом не менять. Сравнения сред проводить
с одной версией наблюдателя. Различие измерительной нагрузки раскрыть в отчёте.

## Зафиксированные планы

- stage12-confirm-plan.json: пять пар cold/full SQL warm, затем два повтора контрастов
  PG 1 CPU, liveness off и прежний 1 Hz SQL/metricsprobe транспорт. Прежний SQL и
  metricsprobe не изменены; дополнительный eBPF scrape не эмулируется. Каждый hold 120 с.
- stage12-scale-plan.json: 1/3/5/10/20/30 API, фиксированные суммарные 435 RPS и
  фиксированные 14,5 RPS/Pod, два независимых повтора, hold 60 с. PG .25 CPU, SQL warm.
- stage12-hold-plan.json: настоящие отдельные 300/900/1800 с для Linux/Docker/Kubernetes,
  30 API, 435 RPS, PG .25 CPU, SQL warm. Ни один долгий hold пока не выполнен на момент
  написания этой записи. Планы созданы после пилотов, до подтверждающих данных.

Ещё нужны история нагрузки/гистерезис и проверка восстановления на том же DB/пуле,
без пересоздания данных как подмены восстановления. Также полезно проверить остальные
старые уровни 609/696/783/826,5 RPS: прогрев не гарантирует устойчивость более высокой
постоянной нагрузки. Не объявлять исходную границу 870 RPS стационарной.

Windows/WSL watcher работает отдельно (stage12_windows.ps1). Остановка: создать
пустой файл stop-windows-monitor в каталоге серии; максимальная длительность 6 часов.
Ограничения WSL: 4 CPU, 8 GiB, swap 2 GiB. Глобальные рестарты/сброс cache/swap не делались.

## Технические ограничения анализа

stage12_analyze.py считает секундами HTTP completion, отдельно starts/scheduled,
поэтому throughput/scheduled может быть немного >1 на границах выбранного интервала;
это отношение выходного потока, не вероятность успеха. CPU counter discontinuity
при смене cgroup даёт неизвестное значение, не ноль. CLOCK_MONOTONIC используется
в независимой серии; для пилотов используется относительное Go время с UTC-привязкой
старта, и дрейф экспортируется. TCP retransmissions относятся к net namespace,
не исключительно к PG-сокетам; native namespace разделяется процессами Ubuntu.
Многократные HTTP события внутри прогона не являются независимыми повторениями.

Финальные STAGE12_REPORT.md, сводные CSV/графики, проверка всех хешей и окончательное
восстановление/удаление пустого namespace ещё предстоят. Не завершать задачу отчётом
только о пилотах и не выдавать планы за выполненные длительные измерения.

## Дополнение 2026-12-05 23:35 UTC

Десять независимых warm/cold повторений завершили сбор; серия контрастов продолжается.
Сводный анализ выполняется между сериями, без параллельной дополнительной нагрузки.
Координатор stage12_after_confirm.py после всех 18 случаев собирает observer V3, затем
последовательно выполняет 9 удержаний, 24 опыта с числом API и 5 опытов истории нагрузки.
V3 опускает полные TCP/TCP6 таблицы **во всех** net namespace, включая PostgreSQL,
сохраняя сырые snmp/netstat/sockstat; это уточнение предыдущей рекомендации про PG-таблицы.
Бинарники API и генератора остаются теми же. Другая версия наблюдателя отмечается в build.json.

История нагрузки: 435 → 1050 → 435 RPS, по 120 с; затем без запрошенного рестарта
пауза 30 с, SQL warm каждого соединения и независимая валидация 120 с при 435 RPS.
Автоматические перезапуски проверяются отдельно и не выдаются за отсутствие рестартов.

До получения результатов дополнительных уровней создан old-levels-preregistered.json:
609/696/783/826,5 RPS, прогретый SQL, PG .25 или 1 CPU, два повтора, случайный порядок.
stage12_after_main.py запускает их только после полной основной серии и её анализа.
Эти короткие опыты не оценивают стационарную границу насыщения.

WSL CLOCK_MONOTONIC и Go elapsed согласуются в микросекундном масштабе. CLOCK_REALTIME
и CLOCK_MONOTONIC_RAW отстают от них примерно на 1–2 с за несколько минут; расхождение
измеряется независимо в wsl-clocks.jsonl. Причина расхождения пока не установлена.
NTP/clocksource не менялись. Все длительности удержаний заданы CLOCK_MONOTONIC;
в отчёте требуется показать также интервалы RAW/UTC и ограничение интерпретации времени.

В анализ добавлена оценка всего прогона и сохранено окно после первых 12 с.
Ответы относятся к секунде завершения; отдельная scheduled_cohort включает поздние
ответы после конца подачи нагрузки. Errors/http_completed не включает dropped,
а completion/scheduled явно называется отношением потоков, не вероятностью.
Уровень здоровья: 60 последовательных известных секунд с p95<200 мс, без ошибок и
пропусков, плюс проверка идентичности процессов и restart counters на всём validation.
Пять тестов граничных случаев такого подсчёта прошли; алгоритмы прогноза не менялись.

## Дополнение 2026-12-05 23:53 UTC

stage12_baseline_reasons.py независимо прочитал сохранённые HTTP CSV этапа 11:
все 25 первых исходных интервалов [12,30) имеют все 18 HTTP-секунд, но одновременно
не проходят задержку, ошибки ≤1% и успешный поток ≥95%. При 435 RPS нарушено
13–18 секунд из 18, медианная доля ошибок 40,49%; при остальных четырёх уровнях
нарушены все 18 секунд. Результаты записаны в stage11-baseline-causes.csv/json;
старые файлы не менялись. Неполные PG-снимки не объясняют этот HTTP-результат.

Текущий Dockerfile исходного проекта указывает Go 1.26.5, но это **не версия образа
go-lab:stage10**. Из остановленного, специально созданного и затем удалённого
контейнера извлечён /lab: его go version -m подтверждает Go 1.24.12 и pgx 5.7.6.
original-runtime-audit.json содержит digest образа и SHA бинарника. Таким образом,
компилятор диагностической копии совпадает с фактическим исходным бинарником.

В 23:47–23:50 подготовка contrast-1-1 заняла дольше обычного. Сохранён отдельный
host-snapshots/20261205-235047.json: IO PSI some avg60=38,72%, full avg60=33,51%;
memory PSI avg10=0. Это снимок подготовки, не доказательство причины всех старых
сбоев. Нет изменения cache/swap/clocksource, перезапуска WSL/Docker или удаления
чужих ресурсов. Namespace-события фильтруются по UID: имя postgres повторяется
между опытами, поэтому неподходящие старые события нельзя относить к новому Pod.

Создан отдельный preregistered sham-план из пяти пар: SQL warm против дополнительной
паузы 3,4 с после такого же открытия пула. В пяти первых warm-повторах сам SQL warm
занимал 3,240–3,388 с. Этот контроль нужен, чтобы не путать подготовку SQL с ожиданием.
План ещё НЕ запущен и пока не подключён к автоматическим координаторам; выполнить
после old-levels, либо запустить отдельный последовательный waiter с проверкой завершения.

Важное ограничение: исходный eBPF монитор остаётся в go-lab с kubeNamespace=go-lab.
Глобальные kernel TCP probes продолжают работать, но новые bpfgo-stage12 Pod не
получают прежнюю атрибуцию Kubernetes в этом мониторе. Legacy-контраст воспроизводит
SQL/metrics transport; дополнительные eBPF scrapes/групповая атрибуция не эмулируются.
Не называть новую серию побитовым повторением всей старой измерительной нагрузки.

## Остановка и продолжение 2026-12-06 00:08 UTC

contrast-1-2 завершился ошибкой подготовки: API rollout timeout 300 с, только 4/30 Ready.
Основная нагрузка не запускалась, cleanup=true. Координаторы исходной confirmation
серии завершились с ошибкой и не начали удержания. Исходная папка сохраняется.
Во время подготовки зарегистрированы host IO PSI some avg10=71,62%, memory PSI
some avg10=1,95%, Windows disk queue 11–13. Данные не позволяют автоматически
приписать эти ожидания swap: Windows Pages Input включает hard faults файлов,
а не исключительно pagefile. Добавлен отдельный 15-секундный Windows pressure
watcher и windows-pagefile.jsonl; исходный 5-секундный watcher продолжает работать.

После очистки и паузы снимок host-snapshots/20261206-000739.json показал IO PSI
avg10=.11%, memory PSI=0, Windows queue=0. Запущен stage12_resume_sequence.py:
contrast-1-2-retry1 (та же экспериментальная настройка, новая папка) и ранее не
начатый contrast-1-3; затем V3 build и исходные планы hold/scale/history.
Failed attempt не превращается в успешный опыт. Стек исключения у старого процесса
может показывать строки изменённого файла на диске; runner-source.py в каждой папке
содержит фактически загруженный исходник, а текст ошибки однозначно относится к rollout.

Обработаны все 16 завершённых confirmation условий. Пять cold-повторов: HTTP errors
0,983/1,163/3,471/2,098/5,386%; SQL warm: 0 во всех пяти; SLO seconds cold
17/19/27/20/35, warm 0/1/0/0/0. Это весь scheduled cohort и полное 120-секундное окно.
Ни одного PG restart в этих десяти опытах. Полный SQL warm не является гарантией
абсолютно нулевого SLO: один выброс сохранён. Figure warm-confirmation проверена визуально.

Повтор PG 1 CPU contrast-1-0 при host IO PSI max61,17% имеет 0,641% HTTP ошибок,
97 scheduler drops и 6 SLO seconds при median PG throttle=0. Go GC pause histogram
max upper bound .805 с; это верхняя граница bucket, не точная пауза и не доказательство
первопричины GC (пауза может включать вытеснение). Нельзя исключать GC/host stalls или
объявлять CPU-квоту достаточным объяснением всех наблюдений.

stage12_after_main.py ждёт завершения hold/scale/history, затем делает 16 old-levels.
Новый stage12_after_old.py будет после них делать 10 sham-повторов. Все нагрузки
строго последовательны. Финальная отчётность, длительные данные и проверка восстановления
ещё НЕ готовы. Не завершать задачу отчётом только об уже готовых коротких опытах.

## Продолжение 2026-12-06 00:40 UTC

contrast-1-2-retry1 завершён после успокоения хоста: 1,564% ошибок полного cohort,
22 SLO-секунды, 0 PG restart. contrast-1-3 (SQL warm + legacy sampler) завершён:
0 ошибок, 0 SLO-секунд, 0 PG restart. Не удалять неудавшуюся подготовку contrast-1-2.

Между сериями собран observer V3: SHA d02fff300e2bae4fbe55de92391a663592fa305c5af035620dc1a3ad186fbc5d.
API, генератор и clock wrapper побитово прежние. Убраны полные per-socket TCP/TCP6
таблицы, сохранены snmp/netstat/sockstat; добавлен CLOCK_MONOTONIC_RAW. Все новые
сравнения используют V3. Файлы V1/V2 и provenance сохранены.

Завершены hold-docker-300, hold-linux-300, hold-kubernetes-300. Идёт hold-kubernetes-900.
Полный анализ Linux/Kubernetes 300 отложен до межсерийной паузы. Не считать tail
последних запросов статистикой всего прогона.

В hold-docker-300 после 288 здоровых секунд наблюдался сбой в конце окна:
2245/130473 HTTP errors (1,7207%), 12 SLO seconds, 0 PG restart.
MaxLifetimeClosed вырос до 120; массовое закрытие последних 73 соединений совпало
с 100% throttled periods PG, CPU ~0,25 и ростом ожидания пула. До этого CPU ~0,14.
Host IO PSI max 0,57%, memory PSI 0, GC upper bound 20,97 мс. Это пока наблюдение,
а не завершённое доказательство причинности. Отдельно зарегистрирован план
stage12-renewal-plan.json: Docker 30 минут с lifetime=0s и Kubernetes 30 минут с
PG=1 CPU, остальные параметры соответствуют штатным 30-минутным удержаниям.
После sham-серии их запустит stage12_after_sham.py. По одному длинному контролю;
не представлять их как пять независимых повторений.

В Kubernetes 300 наблюдалась и более ранняя деградация (около 140 с, lifetime=0),
с недоступностью PG-диагностики и заполнением пула; позднее состояние восстановилось.
Не сводить все сбои к lifetime. Host PSI и Windows давление сохраняются отдельно.

Добавлены описательные phase/renewal таблицы stage12_mechanisms.py, аудит фактических
cgroup лимитов и временных шкал stage12_resource_audit.py, read-only проверка печатей
stage12_verify.py. Выполнять тяжёлый финальный анализ и hashing после всех нагрузок.
Девять проверок анализа проходят, включая пропущенные счётчики и запрет засчитывать
хвост завершений после окончания нагрузки как проверочный здоровый интервал.

Сессии: 91413 — основной координатор, 8718 — old-levels waiter,
58757 — sham waiter, 66521 — renewal waiter. Windows host watcher заканчивается
примерно 04:30 UTC, WSL clocks 05:09 UTC, Windows pressure 05:59 UTC: при продолжающихся
нагрузках продлить отдельными сегментами без перезаписи исходных inventory/JSONL.

## Продолжение 2026-12-06 00:56 UTC

hold-kubernetes-900 завершён, начинается hold-docker-900. По онлайн-срезам Kubernetes:
до ~257 с очередь отсутствовала; ~283 с MaxLifetimeClosed=54 и появились ошибки;
~340 с MaxLifetimeClosed=119 и очередь сохранялась; затем автоматические рестарты PG.
К концу зарегистрировано четыре PG restart. Восстановление после третьего было
временным; около 790 с новый сбой при MaxLifetimeClosed=119 (счётчик не вырос),
поэтому не объявлять второй эпизод доказанным эффектом lifetime. После снятия
нагрузки пул быстро освободился. Это предварительные online-срезы; точные интервалы
и целый cohort вычислит финальный анализ. IO PSI иногда высок и при успешном HTTP.

Финализатор данных stage12_finalize_data.py работает в сессии 89741. Он ждёт все
84 заявленных условия (contrast-1-2 учитывается через retry1), затем останавливает
наблюдатели, одинаково переанализирует завершённые случаи, строит таблицы mechanisms,
resource limits, host/clocks и проверяет SHA этапов 10/11/12. Он НЕ пишет финальный
отчёт и НЕ заменяет визуальную проверку графиков/cleanup. При новом failed case
он останавливается; не превращает провал в успешный сбор данных.

Продление наблюдения запланировано supervisor stage12_extend_monitors.py,
сессия 44082. Предыдущий supervisor 91925 остановлен ДО запуска любых дочерних
наблюдателей только для коррекции времени продолжения часов. Новый запускает
Windows host 04:29:30 UTC, WSL clocks 04:55 UTC (раньше с запасом на расхождение
MONOTONIC и UTC), Windows pressure 05:58:30 UTC, в отдельные *-continuation файлы.
Все останавливаются тем же stop-windows-monitor. Проверить успешный запуск в эти
моменты и отсутствие непредусмотренных длинных разрывов.

Анализатор теперь оставляет None при неизвестных cgroup memory/CPU/PSI/OOM и TCP
счётчиках, проверяет непрерывность net namespace и показывает число известных
TCP срезов. Добавлены состояния процессов R/D, major faults, возраст PG backend,
pg_stat_database sessions/temp/IO/deadlock counters. Девять unit-проверок проходят;
реальные короткие Docker и Linux smoke файлы успешно разобраны новым анализатором.
Новые поля требуют итогового одинакового переанализа всех данных. Сами сырые данные
и генератор/наблюдатель V3 не изменялись. CPU cores, рассчитанные по срезам, могут
превышать квоту из-за несинхронного чтения; не интерпретировать такие точки буквально.

## Продолжение 2026-12-06 01:08 UTC

hold-docker-900 около 300 с: lifetime_closed=119, заняты 98 соединений, PG~0,25 CPU,
100% throttled periods, ошибки в tail; host IO/memory PSI=0. К ~360 с восстановился,
без PG restart. Около 618 с второй сбой: lifetime_closed=237, PG снова в квоте,
ошибки/очередь; IO/memory PSI=0. К ~675 с снова восстановился. Это online-срезы,
окончательные длительности/доли ошибок ещё не рассчитаны. PG один и тот же.

stage12_historical_age.py прочитал исходные 25 опытов: API restart до нагрузки=0
во всех. К концу baseline [12,30) самый старый API возрастом <101 с в 24 опытах,
в run-065 ~270 с (UTC-оценка, с caveat часов). Открытие всех соединений начиналось
лишь за 13–18 MONOTONIC секунд до нагрузки. Файлы stage11-setup-age.csv/json.
Следовательно, lifetime не объясняет общий стартовый провал 25 baseline. Разделять
холодное SQL-состояние при старте и последующую массовую замену соединений.

У исходного cmd/stage11load один start и одинаковый due для всех целей, без jitter;
HTTP keepalive выключен. При одинаковом общем RPS изменение N меняет и размер
запланированной пачки. Генератор сохранён неизменным, это ограничение причинной
интерпретации масштабирования. Analyzer пишет load-pattern.json с размером пачек
по raw scheduled times и наблюдаемыми started 1ms bins.

Добавлены delta histogram GC pauses и scheduler latencies между непрерывными полными
срезами каждого API; старый длинный GC bucket не объявляется новой паузой.
Десять unit-проверок проходят. Извлечение PostgreSQL logs отдельно помечает лимит
соединений, deadlocks, OOM, ошибки отправки клиенту. Наличие новых PG restart может
ограничивать logs текущего/предыдущего контейнера; pod-status и события сохраняются.

## Продолжение 2026-12-06 около 01:30 UTC

Завершены все 6 удержаний 300/900 с (по 3 среды), начинается hold-docker-1800.
Сессия 91413 продолжает исходную последовательность; будущие планы не запускались
параллельно. Полный анализ этих удержаний ещё отложен до конца 9 hold jobs.

В hold-linux-900 около 311 с: lifetime_closed=120, очередь/ошибки, PG~0,25 CPU и
100% throttled periods, IO/memory PSI=0. К ~369 с восстановление без restart.
Около 619 с повтор: lifetime_closed=213, ошибки/очередь, PG в квоте; к ~678 с
восстановился, lifetime_closed=236. Linux тоже воспроизводит два цикла: Docker и
Kubernetes не являются необходимым условием этой последовательности.

По UID текущего PG извлечены events-after hold-kubernetes-900: Killing count=4,
message='Container postgres failed liveness probe, will be restarted'. PG liveness
timeout 1s; первые события 00:43:25, последнее 00:51:10 UTC. События других UID
в том же namespace исключены. stage12_log_evidence.py теперь пишет scoped
kubernetes-events.csv и помечает checkpoint_start/checkpoint_complete.

Альтернативный пятиминутный механизм — checkpoints — проверен по Docker logs:
hold-docker-900 имеет один рабочий checkpoint 01:00:02.468–01:00:14.665 UTC,
до первого сбоя, sync=0.023 s, 126 buffers; при втором сбое нового checkpoint нет.
Инициализационный shutdown checkpoint до нагрузки учитывать отдельно. Поддержка:
https://www.postgresql.org/docs/17/wal-configuration.html (период 5m, пропуск без WAL,
распределение записи во времени). Go lifetime semantics проверены по версии:
https://pkg.go.dev/database/sql@go1.24.12#DB.SetConnMaxLifetime .

stage12_baseline_comparison.py сопоставляет именно [12,30), исходные пороги Stage11:
cold 0/5 healthy, SQL warm 4/5 healthy; median HTTP error cold=5.5067%, warm=0.
Один warm-повтор нарушает latency, хотя без HTTP errors. Старые 435 RPS baseline
имели median 40.49%; тяжесть исторического результата ещё не воспроизведена в полном
объёме. Не объявлять одну cold-гипотезу исчерпывающим объяснением всех эффектов хоста.
Файлы analysis/stage11-window-comparison.csv/json. Повторно запустить этот скрипт
после финального общего анализа: текущий finalizer не включает его (был загружен раньше).
В stage12_analyze.py новое окно stage11_baseline_12_30 уже войдёт в общие CSV.

Проверены старые PG args: max_connections=50 перекрыт последним max_connections=250;
250 — реальное экспериментальное значение, как в Stage12. PG probes/квоты также
совпадают. Не ошибиться и не объявить лимит 50 причиной baseline. Дополнительные
Stage12 log_connections/disconnections и track_io_timing являются отличием наблюдения.

## Продолжение 2026-12-06 около 02:12 UTC

hold-docker-1800 завершён. Помимо циклов lifetime/квоты, поздно появились отдельные
сбои при неизменном lifetime_closed=449: около 1537 и 1740 MONOTONIC секунд.
В этих срезах выросли host memory/IO PSI, а локальные memory PSI и memory.events
PG/API оставались нулевыми. При ~1740 с MemAvailable около 4932 MiB, PG memory
около 292 MiB, API суммарно 244 MiB, без OOM. Исходные кадры сохранены;
tail-pressure-inspection.json — вспомогательная выборка, не статистика всего опыта.

В read-only снимке всех видимых cgroups найден kindnet-7gt4j с лимитом 50 MiB
и накопленным memory.events.local max=83493 на уровне Pod. Исторический счётчик
не доказывает текущую причину. Для проверки новых приращений в 02:04:05 UTC,
во время hold-linux-1800, добавлен read-only cgroup-scope.jsonl, период 15 с.
Первоначально 133 cgroup, CPU сбора около 0.05–0.07 с на кадр. Иерархические
счётчики не складываются. Настройки kindnet, WSL, swap, cache, limits не менялись.
До 02:11:33 прироста memory max/high у kindnet не наблюдалось; обнаружен лишь
малый одиночный memory stall в другом cgroup. Этот sampler отсутствует в ранних
опытах; его добавление и граница покрытия должны быть указаны в отчёте.
Процесс sampler — сессия 6900, 6 часов или общий stop flag. Offline обработчик
stage12_scope_analysis.py пишет cgroup-scope.csv, cgroup-scope-summary.csv,
cgroup-pressure-events.csv; --live пишет отдельный exploratory каталог.

hold-linux-1800: второй цикл около 622 с имеет lifetime_closed=238, pool InUse=116,
PG 0.2505 CPU, throttled periods=1, host memory/IO PSI=0. К ~689 с снова здоровый
хвост, pool InUse=4, PG 0.126 CPU. Полная статистика ожидает завершения 9 удержаний.
Ранее созданный STAGE12_REPORT.md является явно промежуточным; финальным его
считать нельзя до завершения остальных серий, обработки и проверки графиков.

## Продолжение 2026-12-06 около 02:37 UTC

hold-linux-1800 complete 02:30:22.818 UTC, cleanup ok 02:30:24.524. Во время
онлайн-проверок четвёртая волна около 1268 с: lifetime_closed=474, InUse=83,
PG 0.2497 CPU/100% throttled periods, memory/IO PSI=0; к ~1324 с очередь пуста.
К ~1597 с lifetime_closed=588, текущий HTTP-хвост здоров. Полные 1800 MONOTONIC
секунд выдержаны. Это циклы одного опыта, не пять независимых повторений.

hold-kubernetes-1800 начат около 02:31:20 UTC. На ~298 с lifetime_closed=120,
InUse=97, PG 0.2499 CPU/96% throttled periods, ошибки в текущем хвосте,
memory/IO PSI=0, PG restartCount=0. На ~355 с restartCount=1, текущий хвост снова
без ошибок. Причина restart должна проверяться по scoped events, а не угадываться.

У всех cgroup до 02:34:58 UTC обнаружены только 5 малых интервалов memory stalls,
memory max/high events не выросли. Исторический kindnet max=83493 остаётся
неподтверждённым кандидатом для поздних host-pressure эпизодов. One-shot снимок
cgroups-20261206-021505.json добавляет memory.stat/io.stat: kindnet anon~8 MiB,
file~37 MiB, очень большие исторические file refault/reclaim counters. Текущий
непрерывный sampler 6900 продолжает исходную версию без memory.stat/io.stat;
её точный source-cgroup-scope.py сохранён. Изменённый исходник используется пока
только для разовых снимков. Настройки ресурсов не менялись.

kindnet image из исходного inventory: docker.io/kindest/kindnetd:v20260528-9350166c,
imageID sha256:e44e5463fce88882cdd5da8c626840ac5d980a30d322c3d4484009f548ba76de,
CPU 100m, memory 50Mi. Source ref 9350166c получен через read-only GitHub plugin,
main.go/masq.go сохранены с URL/blob IDs в source-kindnet-audit.json. Есть 60-секундная
синхронизация masquerade rules и network-policy controller; наличие кода не
доказывает его вклад в сбой и не является проверкой воспроизводимости бинарника.

scope analyzer теперь сопоставляет статические Pod по kubernetes.io/config.hash:
UID зеркального API Pod может отличаться от UID в cgroup. Все новые/сброшенные/
отсутствующие счётчики остаются unknown, а исторический счётчик не становится
новым событием. 12 значимых unit-проверок анализа проходят. Progress helper теперь
показывает число доступных API и не выдаёт частичную сумму пула за полную; учитывает
будущий recovery phase отдельно. Эти изменения не меняют нагрузку/наблюдатели.

## Проверки обработки 2026-12-06 около 02:50 UTC

Выявлена и исправлена ошибка ещё не выполнявшегося resource audit: в Kubernetes
30 API имеют 60 leaf cgroup (lab и sandbox pause). Проверка полноты теперь считает
30 различных API targets, а не требует ровно 30 cgroup. CSV сохраняет оба типа
и флаг sandbox_only, а resource-audit-coverage.csv сообщает пропуски. CPU/memory
агрегаты исходного анализатора уже суммировали leaf cgroups, не родителя с ребёнком;
они этой ошибкой отбора resource audit не затронуты.

Для сравнения возраста процессов используется comm=lab и поле 22 /proc/PID/stat.
Read-only platform-clock-reference.json: CLK_TCK=100; bracket BOOTTIME−MONOTONIC
[-0.863,2.098] микросекунды в 02:42:41.937 UTC. Независимые clock segments сохраняют
отношение часов во времени. Возраст отмечен approximate: дискретность ticks и
неатомарный сбор. Реальные первые кадры дали ровно 30 lab процессов во всех средах;
первые возраста native 0.13–0.50 с, Docker 1.15–16.76 с, Kube confirmation 4.36–6.28 с.
Возраст процесса не равен возрасту соединения. Native SQL warm обходит API
последовательно; Docker/Kube используют общий параллельный warmer. Число запросов
на соединение совпадает, временная организация прогрева отличается.

Суммарные lifetime/swap counters при отсутствии всех валидных интервалов теперь
unknown с числом известных срезов. Для delta process major faults требуется
неизменный набор (PID,starttick), чтобы исчезновение/замена backend не создавало
ложную разность сумм живых процессов. 14 unit-проверок прошли; повторный анализ
двух маленьких завершённых smoke записей также прошёл. Полные анализы удержаний
по-прежнему ожидают завершения всех 9 нагрузок.

Исправлен будущий stage12_clocks.py continuation: loop variable args затеняла
argparse namespace. Теперь options/command раздельны. Уже работающая сессия 97593
продолжает ранее загруженный код; её записи идут. Супервизор 44082 запустит исправленный
файл в 04:55 UTC. При запуске обязательно проверить новый segment и returncode.

hold-kubernetes-1800: на ~636 с ошибки, InUse=66, lifetime_closed=188, PG quota
полностью throttled, memory/IO PSI=0, restartCount=1. На ~697 с восстановление,
lifetime_closed=235. На ~945 с новая очередь/ошибки, lifetime_closed=282; на ~1017 с
очередь пуста, lifetime_closed=349; ~1110 с lifetime_closed=354, restartCount всё ещё 1.

### 2026-12-06 03:32 UTC: завершение удержаний, сохранённый сбой и продолжение

Все девять hold собраны и offline разобраны; 32 пригодных наблюдения, из них одно
salvaged, 31 normal complete. hold-kubernetes-1800: generator exit=0 и OOM=false,
782987 записей, 19738 scheduler_dropped, 115533 HTTP errors / 763249 HTTP completions.
У всех 30 целей непрерывные sequence, проверены планируемые времена, max completion
1802.012194 s, исходные raw manifest hashes и driver SHA. failure.json/cleanup.json
не переписаны. salvage-assessment.json фиксирует valid_observation=true,
orchestration_complete=false. Owned cleanup восстановлена 03:07:51 отдельным
cleanup-recovery.json. Копирование PG logs вернуло пустой каталог: логов не получено.
Конечный Pod snapshot неизвестен; во время нагрузки наблюдались >=2 restart PG.

Сбой late Kubernetes сопровождался host IO; после конца нагрузки kindnet впервые
в окне continuous scope дал новые memory.max events (50 MiB), memory PSI ~92%,
IO ~98%. Это реальное ограничение/reclaim, но не доказательство причины предыдущего
HTTP-сбоя. etcd snapshots 02:57:08 и 03:13:45: WAL fsync delta 477.9056 s/1563,
backend commit delta 334.4454 s/862; чтение kube API сначала timeout20s, потом быстро.
Интервал включает последующую maintenance/analysis нагрузку, не чистую релаксацию.
Windows disk queue достигала16; SSD511BS0512HB healthy; это не гарантия latency.

Automatic apt-daily-upgrade: 03:09:12--03:28:40 UTC, началось ПОСЛЕ нагрузки/cleanup,
закончило All upgrades installed. Последующий apt-daily завершён03:28:51.
Не останавливали/не перенастраивали обновления. Пакеты включают systemd/python/curl.
Offline Windows анализ holds начат03:13:38, закончен до03:27:31; это отдельный IO.
С 03:29:10 записана readiness-минута, memory<1% и IO<5%, apt services inactive.
Это операционный gate, не научно установленная граница здоровья.

Два старых idle waiters after_old/after_sham (PID393842/402888) остановлены после
проверки cwd/exe/cmdline и отсутствия любых их целевых case. Остальные monitors
сохранены. Подтверждение remaining-work-preparation.json. Новый единственный
coordinator session33000: scale24 -> history5 -> oldlevels16 -> sham10 -> четыре
long paired -> IOcontrol1 -> finalizer. Любой failure останавливает цепь, не стирается.
Два post-maintenance reference jobs добавлены до измерений. Seed2026120605,
порядок long: Docker lifetime0, Docker default, Kubernetes default, Kubernetes CPU1.
Старый renewal plan не изменён. Теперь87 planned conditions +5 successful pilots
=92 пригодных ожидаемых наблюдения (один hold salvaged). IO log-driver none только
у helpers, исходный stdout по-прежнему полностью сохраняется, preflight до запуска.

Scope supervisor session37088 ждёт естественного выхода original collector6900,
затем новый named segment10h (либо отмена общим stopflag). Source/metadata отдельные.
Scope analyzer не вычисляет delta через границу сегментов, добавлен IO events CSV.
Windows/clock continuations supervisor44082 остаётся; проверить в04:29/04:55/05:58UTC.

### 2026-12-06 03:46 UTC: уточнение семантики и производных анализов

Remaining coordinator33000 выполняет scale последовательно; новых failure пока нет.
Код source snapshot runner фиксируется для каждого опыта. Новые методы анализа
не изменяют измерители, алгоритмы прогнозирования или исходные записи.

etcd exported process_start_time_seconds между 02:57 и03:13 уменьшился на5s.
При этом исходный inventory и03:13 Pod snapshot имеют одинаковые Pod UID,
containerID ce9ddf2bee388729103c54cfaa93b257f20029beeae5088d8009217d39ea4a4e,
restartCount6, running.startedAt2026-12-05T10:12:29Z. Для PID1 etcd это внешняя
проверка непрерывности контейнера. stage12_etcd_analysis.py сохраняет несоответствие
метрики времени и использует явно указанную проверку идентичности. Интервальные
средние WAL fsync305.762ms иbackend commit387.988ms; не p95/p99 и не чистая релаксация.

Из cleanup recovery events выделен фактический UID PG hold-kubernetes-1800:
Killing failed liveness count2, first02:36:32 last02:58:13. Stopping container
03:05:09 относится к очистке, не третьему автоматическому restart. Конечный snapshot
по-прежнему неизвестен. log-evidence-method.json явно обозначает отсутствие PG logs.

В hold-kubernetes-1800 новые GC histogram increments при полном наблюдении API дают
верхние границы1.6106s на1334.8s,1.0737s на1627.7s,.9395s на1632.7s,3.2212s на1695.1s.
Накопительный observed maximum10.7374s не выдаётся за подтверждённое новое событие
в каждом срезе. Оригинальные большие интервалы с неполным наблюдением сохранены.
Добавлен будущий экспорт runtime GC limiter-ever-enabled count и per-API heap/limit.

Исправлена избыточная проверка major faults: фактический источник counter уже
memory.stat pgmajfault cgroup, НЕ сумма /proc/PID/stat живых процессов. Поэтому
PID churn backend не должен запрещать его delta. Теперь нужна непрерывность cgroup
и монотонность counter; отдельный флаг PID continuity остаётся. Прежняя запись журнала
о living-process sum была неверной интерпретацией исходника. Raw не изменён;
финальный единый пересчёт обновит все CSV. 16 смысловых unit checks прошли.

Новые подготовленные анализы: history-age-comparison (один post-maintenance reference
не становится пятью независимыми controls), study-summary/run-health (прогон как
единица репликации, условные Wilson интервалы), etcd snapshots/events CSV, host IO
figure. Figure ещё не рендерилась: выполняются нагрузки. Источник времени offline
holds log сохранён: создание03:13:38.2035868, lastwrite03:22:20.9177175UTC.
Документ docs/stage12-measurement-semantics.md объясняет DBStats.InUse/WaitDuration,
GC bounds, CPU periods, нестационарный CPU balance, ограничения WSL/TCP и времени.

03:52 UTC: дополнительный Windows process IO collector7418 начат03:49 UTC
(метод/source/raw отдельно; избыточная исходная текстовая копия и exact original-bytes
source сохранены). 351 процессов, пример collection0.65s/collectorCPU0.09375s;
WMI provider CPU этим счётчиком не покрывается. IO includes file/network/device,
не равен физическому disk IO. Добавлен после начала scale, до следующих длинных
контролей; это изменение наблюдателя отмечается, не приписывается приложению.

etcd snapshots03:46:19 и03:51:41 дают дополнительный интервал: fsync mean5.662ms,
commit mean7.770ms, proposals_failed не увеличился792->792. Same containerID,
restartCount6, startedAt unchanged. В промежутке выполнялись короткие scale и
создание/удаление Pod; это не perfectly idle baseline. Сравнение с предыдущим
тяжёлым интервалом показывает восстановление IO, не устанавливает уникальную
первопричину и не даёт чистого времени естественной релаксации из-за maintenance.

По проверенному исходнику API: query roundtrip/acquire учитывают ошибки попыток;
server_seconds доступен лишь после успешного SQL; TCP_INFO вызывается после SQL
попытки, но может быть недоступен на закрытом сокете или при acquire failure.
Добавлены к будущему uniform analysis интервальные counts и ошибки RTT/SQL-clock,
чтобы не считать доступную подвыборку RTT полной. docs/semantics обновлён.
History age matching теперь также требует BOOTTIME-MONOTONIC offset <0.1s по
независимым часам; иначе сопоставление недоступно. Это retrospective analysis,
не прогноз. Forecast source/reports10-11 по-прежнему не менялись.

04:06 UTC: исправление описания SQL warm по архивированным runner-source.py и ACK.
Ранее в рабочей заметке ошибочно было написано, что Docker/Kubernetes SQL warm
параллельный, а native последовательный. Фактически во ВСЕХ средах SQL warm
последовательно обходит API. ThreadPoolExecutor(max_workers=8) используется для
pool control, не SQL warm. stage12_preparation_analysis.py проверил33 завершённых
процедуры: all4 connections *6 SQL per API, max concurrency1. Native использует
urllib, Docker/Kube docker exec curl; транспортные накладные расходы различаются.
Stage11 наследует Stage9 light warm 2RPS/API3s +12s quiet, как в Stage12; отсутствие
такого light warm не является объяснением различия old40.49% и newcold5.51%.

Network scope collector43540 запущен04:02 UTC, readonly30s,10h/sharedstopflag.
Ubuntu иkind-node netns отдельно, outerDockerhost netns этим не покрыт. Первый
node conntrack13707/262144,Ubuntu0/262144, collection0.163s. Никаких flush/tuning.
Новые анализы прошлых rawnetstat включают ListenDrops/Overflows,TCPTimeouts,
TCPSynRetrans,backlog/memory/abort counters, target namespaces иprobe namespace
раздельно. Conntrack CPU entries не суммируются; только per-CPU event counters.
Поздний collector не устанавливает occupancy во время исходных9holds.

Добавлена фигура measurement-io-control (пока только код); final render после
нагрузок. Windows per-process IO CSV экспортируется потоково, чтобы сам финальный
анализ не накапливал сотни тысяч Python dictionaries в памяти. Stage12 forecast
не возобновлён. Все эти изменения только производного анализа/дополнительных
readonly diagnostics, rawиstage9--11не изменялись.

04:26 UTC. Все 24 scaling-прогона завершены и разобраны (2 повтора × 6 Pod-count × 2 дизайна нагрузки).
HTTP-ошибок 0/24; суммарно четыре секунды p95 >=200ms и два scheduler drops.
Fixed-total435RPS: median-of-1s-p95 при N=1 равна 3.424663/2.493805ms,
при N=30 — 24.348684/26.511017ms. Это не чистая стоимость числа Pod:
генератор отправляет синхронные пачки размера N и не использует HTTP keepalive.
Короткие60s не проверяют 5-минутную замену соединений или долговременную устойчивость.

Повторная проверка ресурсных конфигураций: CPU.max и memory.max сопоставимы,
но CPU.weight native/Docker=100/100 для API/PG, Kubernetes=11/29.
Нельзя называть эти режимы идентичными по долям планировщика или изолировать
эффект оркестратора от иерархии cgroup, сети, storage и probes.

Промежуточный render выполнен между scaling и main history-0: последние PNG
04:19:14UTC, начало SQL warm04:19:28, main04:19:56.919. Последний render мог
пересечь начало подготовки history (04:19:14.069), но не его warm/main нагрузку.
pod-scaling.png и constant-holds.png визуально просмотрены по отдельности:
подписи, шкалы, разрывы наблюдений и >=2(final unknown) читаемы.
Это не финальная QA будущих рисунков. 17 meaningful unit checks пройдены.

Подготовлены stage12_finish_environment.py и stage12_seal.py; ещё НЕ выполнялись.
Они требуют завершённых данных, проверки целостности и финальной QA. При cleanup
проверяется owner-label; исходные go-lab/etcd/kindnet не меняются, исходные PG
данные Stage12 и Docker volumes сохраняются. Seal должен быть последней записью.

04:25:01 UTC readonly etcd snapshot во время history-0: API/metrics reads~0.3s,
новые долгие apply/transaction~0.13–0.21s; proposals_failed_total804.
После снижения1050->435RPS observed tail ещё failed, PG connection refused,
pool InUse120, host CPU PSI70.53/IO66.63/memory0. Это текущий срез, а не
итоговая оценка восстановления. Не вмешивались в работающий опыт.

04:37 UTC. Host continuation запущен04:29:36.428PID19484, новый JSONL пишется;
старый35856 завершился с exit0, короткое перекрытие сегментов сохраняется.
Добавлен deferred stage12_diagnostic_evidence.py — компактная проекция полного
mechanism-windows.csv с coverage и единицами для CPU/PSI/swap/GC/goroutines/
PG locks/pool/TCP. Не меняет primary criteria и не строит forecast.

History-1 в overload-срезе~176s: PG~0.249CPU, throttle-periodfraction1.0,
CPU PSI97.09/IO57.60/memory0, InUse92, PGdiagnostic connect timeout;
записанного рестарта в этом срезе ещё нет. После снижения до435RPS~262s
PGconnectionrefused, InUse114,IO68.94. Main закончен04:36:22.993exit0;
далее30s quiet+SQLwarm. Итоги recovery будут определены по полной записи.

В одном Windows IO-срезе04:33 был DllHost.exe PID11224 с write counter~10.94MB/s;
это НЕ physical disk attribution. Сохранена readonly identity snapshot04:34:19,
System32 executable, без вмешательства в процесс. Общий физический disk write
в соседнем15sсрезе~2.03MB/s; счётчики имеют разный scope и timing.

Проверено наблюдаемое GOMAXPROCS=4 на API (пример native исходных diagnostics),
при per-API quota0.5CPU; env GOMAXPROCS не задавался. Это общее свойство
закреплённого Go runtime, не доказанная первопричина и не различие платформ.
В final compact evidence добавлены фактические min/max GOMAXPROCS и
максимумы CPU throttled-period fractions наряду с медианами.

04:47 UTC history-2: snapshot scope04:46:38.767, interval125.797s,
kindnet Pod memory.max50MiB/current49.898MiB, maxevents+4286, memory stall
+28.739s,IOstall+32.118s; childmax+12. Не суммировать parent+child.
В конце этого интервала PSI avg10 уже memory2.11/IO7.99 уkindnet, но
rootIO82.74. Ранее в diag history-2~289s rootmemory25.79/IO78.91,
MemAvailable5232MiB. Счётчик max сопровождается реальным stalled time;
причинность относительно начала API ошибок отдельно не изолирована.
Windows04:46:39 diskqueue16,write~4.98MB/s,Available969MiB.
Mainhistory-2 завершён04:46:54.995exit0, recoveryquiet04:46:55.928;
нагрузка не прерывалась и kindnet/etcd не менялись.

04:52 UTC. history-2 recovery SQLwarm вернулHTTP503 в04:47:27.528 после
quiet_finished04:47:27.336. Controller33000 остановился; cleanup штатныйok
04:47:29.083. Не перезапускали и не заменяли этот повтор.
Readonly assessment stage12_assess_failed_recovery.py проверил driverExit0,
весь360sMONO main, все30 UID, contiguous per-target sequences, допустимые
интервалы14.5/35RPS, последниеscheduled>=359s, sourceSHA и весь rawmanifest.
230370records,25444schedulerDrops,133390HTTPerrors,maxcompletion361.94754832s.
Записан supplemental recovery-failure-assessment.json; failure/cleanup/manifest
НЕ изменены. Это validmain + observed failed reset, не successful recovery.
Состояние после восстановления и HTTPvalidation отсутствуют и остаютсяunknown.

Изменение только обработки отрицательного исхода для будущихhistory3/4:
RuntimeError команды SQLwarm сохраняется recovery-failure.json, без retry,
затем штатные finalstate/logcapture/cleanup. Пауза30s, SQLwarm, нагрузка и
healthcriteria не меняются. Failure прогрева будет falseprotocol, а не
нулевые HTTPerrors в отсутствующей validation. График покажет причину пустой
панели, summary сохранит 5 исходов, history-age comparison не прочитает
несуществующий CSV. 18 meaningful unit checks прошли; syntaxcheck новых
скриптов прошёл. Initial/final source archive фиксирует границу изменения.

Новый coordinator26107 stage12_resume_after_recovery_failure.py стартовал
04:52:03.703 с60squietgate; последовательностьhistory3/4 -> analyze5histories
-> oldlevels16 -> sham10 -> pairedlong4 -> IOcontrol1 -> offlinefinalization.
Originalcoordinator/планы сохранены. Новые record и continuationplan имеют
собственные имена и ссылаются на SHA исходного плана. Нет успешного заменяющего
history2 прогона. По всему этапу теперь6failure.json, включая этот scientific
negative reset; legacy technical_failures count вsummary явно снабжён оговоркой.
04:55:06.662 UTC: clocks continuation supervisor стартовалPID8000;
новыйwsl-clocks-continuation.jsonl содержит независимыеUTC/MONO/RAW/BOOTTIME
наблюдения, старыйсегмент ещё пишет (короткое перекрытие). ОшибокPythonнет;
вstderr только известное WSLlocalhostproxy предупреждение.

05:10 UTC: history-3 main completed in generator at04:59:56.461UTC exit0,
not at the later time when docker ps returned a stale-looking Up status.
Controller boundedtimeout05:00:47.502; cleanupfailed05:04:45.745 with Docker
stop/rm/inspect timeouts, Kubernetes EOF/TLS timeout/transientForbidden.
No alternate credential/RBAC change; normal credential later succeeded.
WSL readonly diagnostic-tail failed OSError61 No data available; laterraw
manifest verified unchanged. Cfree11.24GB; Windows05:03:36 diskqueue37,
avgqueue112,write5.01MB/s/read1.22MB/s,PercentDiskTime11200 (not clipped).

Ownedcleanup recovered05:06:07.697, evidencecleanup-recovery-20261206-050546.
PGUID02f687e9-39b0-446e-a5d0-9d48b9f8f9b9 checked, current/previousPGlogs
saved beforedeletion. Oldcleanupscript archived before parametrization.
Mainverification:230395records,14592drops,115833HTTPerrors,maxcompletion362.0186s,
all30 target contiguoussequences and originalrawSHA match. Addedsalvageassessment;
no recovery procedure ever started, so reset outcome UNKNOWNtechnical, not
negativeSQLwarm and not healthy. History2 remains observed SQLwarmfailure.
No replacement repetition. Fifthdeclaredhistory continues via27453,
coordinator source+record stage12_resume_after_history3.py, quietgate05:08:01.
Originalclocks97593 exit0; continuation8000 keeps recording.

Critical infrastructure observation: readonlyetcdsnapshot05:09:28 shows actual
containerrestart:6->7,oldce9dd... terminated137/reasonError05:03:48,
new3d8534...running05:04:26. Etcdmetrics epoch reset; analyzer now forbids
counter delta across knownidentitychange. Do not interpret smaller counters
as improvement. Previousunchangedetcdstatement only valid through04:47:37.
Controlplane snapshot05:10:44: apiserver11->18,controller-manager53->82,
scheduler54->85 vsinitialStage12inventory. OtheroriginalPod restart counts
unchanged in this snapshot (do not infer continuous availability).
EtcdKillingevent explicitly failedliveness,first05:02:43,last05:02:58,count2;
containerdelta isONE restart, eventcount2 is not two restarts. Exit137alone
is not proofOOM. No intentionalrestart/configchange was performed onoriginal
infrastructure, but these automaticruntimeeffects MUST be disclosed.
05:12:06 controlplane snapshot дополнен previous logs: controller-manager
04:58:32 failedrenewlease contextdeadline + leaderelectionlost;
scheduler04:56:53 failedrenewlease/04:56:58leaderelectionlost;
apiserver05:01:31HandlerTimeout; etcd05:03:15linearizable_readfailed,
serializable_read/data_corruption checksok. Нельзя считать это полным
доказательством отсутствия corruption вне данногоhealthcheck.
Addeddeferred control-plane-restarts/events/log-evidence CSV, новые snapshots
vsinitialcounts НЕ суммируются. Finalizer capture ещё одинreadonly snapshot
после нагрузок, доofflineanalysis. STAGE12_REPORT interim05:14 явно раскрывает
автоматические runtimeeffects наoriginalcontrolplane, неизвестное recovery
history3 и отрицательное recoveryhistory2.

Lightweight progress-reader повторно получилErrno61 при чтении растущего файла.
Теперь читает только размер, увиденный приopen, и сохраняет такиеошибки в
progress-read-errors.jsonl вместо подстановкинулей. Это изменениетолькоreader;
генератор/probe/rawwriter не менялись. Послефиксированногоразмерачтениеуспешно.
05:19 UTC: history4 recovery driver completed05:18:33.020exit0. Полныйанализ
всех5основныхзаписей идёт послеcleanup, доследующейнагрузки. Исходыreset:
history2наблюдавшийся503;history3техническинеизвестен;0/1/4validationизмерена,
healthещёбудетпосчитана. Не объединять этикатегории вуспех/неуспехнаблюдений.

Для будущихcaseначинаяoldlevels добавлены readonly kube-systemPods snapshots
вrecord_state(start/after), строго внеscheduledHTTPинтервала. Rate/duration/
SQLwarm/ресурсныепараметры/Goбинарники не менялись. Optionalquerytimeouts
сохраняютсякакunknown; не меняютнагрузку. Runner+environmentsархивируются
вкаждомновомcase. Control-planeanalysis включает эти boundarysnapshots и
общиеcapture, сотдельнымsourcepathиUID/countercontinuity.

Finalenvironmentпроверка дополнена однимreadonly GET накаждыйoriginalAPI и
scrapeoriginalbpfgo metrics. Этоsmoke/basicavailability, НЕ повторполного
stage9benchmarkилидоказательствоизмерительнойточности. Ещёневыполнялась.
05:25 UTC. Все5historyосновныхзаписей разобраны. Доoverload у всех0HTTPerrors,
0p95SLOsec,120healthyseconds. После1050->435RPS errorfractions по completion
windows[240,360):46.2897%,63.2887%,100%,47.4376%,3.82087%; максимальные
healthy streak37,22,0,12,101s соответственно. В пятомопыте наблюдалось
самостоятельное восстановление в последней фазе, поэтому неверно говорить,
что все5так и не восстановились после снижениянагрузки. Lifetime closes
вглавныхокнах0, по непрерывнодоступнымAPIсчётчикам.

Resetvalidation:0/1/4 прошли исходный >=60healthyseconds+rate/state критерий,
все0HTTPerrors; p95SLOseconds0,0,2. Во всехтрёхдоreset уже был1automaticPGrestart;
во времяreset/validation новыхрестартовнет. History2resetfailedHTTP503,
history3resetnotattempted/technicalunknown. Нельзя считать 3/3success доказательством
воспроизводимости всейпроцедуры или объединятьunknown сobservedfail.

Добавлен явноSECONDARYposthoc terminal-minutecheck дляCSV (primaryany60s
оставлен неизменным): здоровье вначалеvalidation не гарантирует здоровье
вконце. Функция rate_verified_window умеетstart_second; meaningfultest с
раннейздоровойминутой и позднимплохимсекунднымокном прошёл. Всего19testsOK.
Finaluniformsummarize рассчитает отдельноеterminalполе; исходныйprimaryscore
не подменяется. Воспроизводимыйдопуск должен оценивать состояние непосредственно
перед новымопытом, а не произвольнуюстаруюздоровуюминуту.

Oldlevelsначалисьпосле60squietgate05:23:53.908. Первый696RPS/PG1CPU
впромежуточномсрезе потребляет~0.244CPU безthrottling; это ещё не полныйresult.
Публичныйпоискkindnet50Mi не установил конкретного upstreambug дляэтогостенда;
старыйMacOSissue2023 иобщиеMemoryQoSдокументы не используютсякакпричинноедоказательство.

### 05:46 UTC — текущий контроль CPU и предел интерпретации
В oldlevel-0-783-cpu0p25 и oldlevel-0-826p5-cpu0p25 наблюдались ошибки,
заполнение пула и недоступность PG; во втором срезы зафиксировали два рестарта.
Контроль oldlevel-0-826p5-cpu1 дошёл до 120 с без ошибок в последних срезах;
полная статистика ещё не рассчитана. Его наблюдаемое среднее потребление PG
около 0,23–0,245 CPU: нельзя заранее объяснять различие лишь превышением
средней потребности над 0,25 CPU. Период квоты, пачки запросов, начальные
затраты новых сессий и обратная связь через тайм-ауты могут быть существенны.
Это кандидаты механизма, их количественный вклад не разделён одним сравнением.
Серия сохраняет исходный порядок; повышенный IO PSI между отдельными опытами
остаётся частью записи и ограничением сравнения на общем хосте.
Свободное место на C: в 05:33 UTC — 9,80 GiB. Архивы не удалялись.

### 05:51 UTC — проспективная вторичная проверка исходного состояния
Все десять sham-каталогов ещё отсутствовали. До их создания сохранён
baseline-admission-registration.json с SHA исходного плана и списком всех
десяти исходов. Последняя минута 120-секундного опыта оценивается по p95,
ошибкам, пропускам, фактической скорости и неизменности процессов без рестарта.
Условия опытов не меняются; первичные исторические критерии не заменяются.
Диагностика и остаточное ожидание пула публикуются без подбора порога.
Quiet gate перед всей серией, а не перед каждым sham: это не полная проверка
каждого шага расширенного draft-протокола. Добавлен отдельный анализатор
stage12_baseline_admission.py в финальную offline-цепочку.

### 06:00 UTC — продолжение наблюдений Windows
Супервизор запустил pressure continuation в 05:58:35.823748 UTC, PID 2276;
свежая запись 05:59:55.817 есть в windows-pressure-continuation.jsonl.
Исходный сборщик завершился с exit 0. Сегменты хранятся отдельно.
Свободное место на C: 9,36 GiB; исходные записи не удаляются.

### 06:04 UTC — семантика снимков ожидания PostgreSQL
Исходный pg-wait-samples.csv суммирует весь поток диагностики, включая
подготовку. Он остаётся в прежнем виде; uniform reanalysis дополнительно
запишет pg-wait-samples-by-phase.csv с границами измеряемой фазы и пояснением,
что числа означают появления backend в снимках, не события блокировки или
секунды ожидания. Коллектор исключает собственный pg_backend_pid(). Новый
счётчик наблюдённых сессий основного интервала использует postmaster_start,
pid и backend_start, но остаётся нижней оценкой из-за редких снимков.
Старые уже опубликованные счётчики не переименовываются и не подменяются.

### 06:27 UTC — идентичность процесса при проверке восстановления
Проверка compare_states теперь сопоставляет не только UID Pod, но и фактический
container ID (для native — systemd InvocationID и MainPID). Один UID Pod не
означает тот же контейнер после рестарта. Снижение счётчика рестартов считается
неизвестной разностью, а не нулём. При отсутствии идентификатора состояние не
подтверждается как полное. Два смысловых теста добавлены; всего 21 тест прошёл.
Это уточняет реализацию уже объявленного условия «те же процессы», не меняет
условия измерений и не заменяет исходный критерий здоровья исторических опытов.
Uniform reanalysis/summarize применит проверку ко всем данным этапа 12.

### 06:28 UTC — все 16 сравнений прежних уровней нагрузки завершены
Полные HTTP cohort results (ошибки среди завершённых HTTP; drops отдельно):
- PG 1 CPU: все восемь опытов — 0 ошибок, 0 drops; всего 6 секунд p95 >=200ms
  (783 RPS: 2 и 1; 826,5 RPS: 1 и 2). Это не отсутствие всех SLO-нарушений.
- PG 0,25 CPU, 609 RPS: ошибки 0/0%; SLO-секунды 1/0.
- PG 0,25 CPU, 696 RPS: ошибки 23,218071% / 0,001198% (во втором одна ошибка),
  SLO-секунды 66/17. Последние спокойные срезы не заменяют полный результат.
- PG 0,25 CPU, 783 RPS: ошибки 56,454852% / 60,727439%; drops 1312/7337;
  SLO-секунды 100/107.
- PG 0,25 CPU, 826,5 RPS: ошибки 42,273488% / 64,583995%; drops 0/10997;
  SLO-секунды 101/100.
Во всех 16 наблюдённый прирост MaxLifetimeClosed =0. В тяжёлом последнем
826,5/0,25 опыте медиана PG CPU после 12 с лишь ~0,0082 CPU: база была
недоступна/перезапускалась, поэтому низкая медиана после отказа не опровергает
раннее ограничение ресурса. Требуется временной ряд, а не только медиана.
PG sample coverage в плохих опытах существенно падает; неизвестные интервалы
не считаются отсутствием блокировок. CPU-1 медианы на 826,5 RPS ~0,24579 и
0,25555 CPU, указывают на важность как средних затрат, так и коротких всплесков.
Sham-серия началась после отдельного quiet gate; исходный план не изменён.

### 06:44 UTC — время sham и версии измерителя
В sham-1-pool_wait номинальная пауза 3,4 с фактически заняла
79212.642623023 - 79205.763315458 = 6,879307565 MONOTONIC с.
Нельзя считать поздние контроли идеально совпадающими по времени: исходный
план задал 3,4 с по первым пяти прогревам; фактические интервалы публикуются
stage12_preparation_analysis.py. Подпись графика изменена на «цель 3,4 с».
Проверены build.json всех девяти основных удержаний: в каждом probe d02fff300e2b
(V3), один и тот же lab/load. Разные ранние версии probe относятся к более
ранним пилотам/подсериям, а не к различию между девятью удержаниями.
Финальная проверка среды дополнена состоянием Node Ready и фактическим числом
проверяемых исходных API/мониторов; пропавший API не должен превратить неполный
smoke-тест в успешный. Сам finish_environment ещё не запускался.

### 06:53 UTC — количественное свидетельство reclaim/refault kindnet
Снимки cgroups-20261206-064935.json и cgroups-20261206-065127.json относятся
к одному неизменному kindnet container ID 7c5f4e31... и одному устройству 8:48.
За 112,020693488 MONOTONIC с: +457458 workingset_refault_file,
+654974 pgscan_direct, +457376 pgsteal_direct, +1067 pgmajfault,
pswpin/pswpout delta 0. Прирост rbytes = 1873747968 байт, 1786,9453125 MiB,
23343 read operations, средние 15,9519 MiB/s на гостевом блочном устройстве.
457458 *4096 ТОЧНО =1873747968. Размер страницы 4096 проверен getconf;
storage-map-20261206-065312.json сохранён. Это прямое измерение многократного
вытеснения/повторного чтения файлового кеша под cgroup memory.max 50 MiB;
не доказательство единственной причины HTTP-сбоев и не физические uncached
байты Windows SSD. Родитель/потомок и разные устройства не складываются.
Первый снимок: anon ~10,67 MB, file ~40,69 MB, child memory PSI59,17%,
IO PSI82,90%; memory.max parent events197142. Второй childmemoryPSI9,47%,
parentmaxevents208010. Интервал включает последствия/очистку sham-2-pool_wait,
не является изолированным вмешательством в kindnet. Лимиты kindnet не менялись.
Сбор самих снимков занял 0,0821 и 0,0386 секунды (~0,079/0,039 CPU-секунды).
lsblk: device8:48=/dev/sdd, ext4; Ubuntu root=/dev/sdf,8:80,ext4.
Таким образом, native и контейнерный storage не один и тот же guest block device.
Команда docker info в storage mapping завершилась timeout15s, это сохранено.
Снимок подготовки 06:46:21: все31Stage12контейнераready; текущие UID имеют
толькоstartup/readiness warnings, не подтверждение IPAM exhaustion.
Список sandboxes:45READY/4NOTREADY, без доказательства накопления сотен sandbox.
Raw events сохраняют весьnamespace; при интерпретации обязательно фильтроватьUID.
Progress исправлен: до появления основного HTTP-файла показывает preparation,
добавлен возраст последнего диагностического среза по MONOTONIC.

### 07:04 UTC — отказ подготовки сохранён, работа продолжена
sham-2-sql_all: Docker create для LIGHT warm helper timeout60s в 06:53:57.873;
SQL-all вмешательство ещё не выполнялось, основнойHTTPпрогон не стартовал.
Первичная cleanup06:55:35.478 failed; ownership/UID-проверенная очистка завершена
06:57:46.572, evidence cleanup-recovery-20261206-065740. Failure/cleanup/manifest
не заменены. Два файла дописаны сборщиком после первоначального manifest:
- diagnostics.jsonl исходныйSHA точно совпадает с первыми33913592байтами;
  итог35292477байт, хвост1378885байт;
- probe.stderr исходныйSHA пустогофайла, хвост35байт.
Полныехэши и границы в late-append-assessment.json, проведена повторнаяпроверка
в preparation-failure-assessment.json. Это не «полное совпадение исходного
manifest»: явно подтверждены исходныепрефиксы плюс отдельно хэшированныехвосты.
Finalverify теперь обязан повторно проверить обе части; stages10/11 по-прежнему
требуют полного совпадения всехфайлов. 23 смысловыхтеста анализа проходят.
Новый coordinator session85162, stage12_resume_after_sham_preparation.py.
Четыре оставшихся sham в исходномпорядке, беззамены failedattempt; дополнительный
quietgate начат07:00:56UTC. После них9измеренныхsham +1failedpreparation,
затем5длинныхконтролей и offlinefinalization. Ожидается91 validmaininclpilots,
а не92;87заявленныхусловий содержат1попытку безосновногонаблюдения.
Дляbaselineadmission: все10заданныхпопыток в знаменателе, HTTPрезультат failedprep
неизвестен; допуск не получен. Критерий не менялся, исходфейла не заменяется.
График sham покажет доступнуюточку неполнойпары3 и явнуюподпись пропуска SQL.
STAGE12_REPORT.md пока draft и требует включения этихновыхфактов.

### 07:12 UTC — состояние общего control plane
Readonly snapshot controlplane-20261206-070916.json снят между нагрузками,
во время подготовки sham-4-sql_all. Относительно начала этапа:
etcd6→7 (без нового рестарта после05:04:26), APIserver11→20,
controller-manager53→97, scheduler54→100. Последний APIserver started06:56:20,
предыдущий finished06:55:05 exit137 reasonError; это не OOMKilled-доказательство.
Это накопленные изменения за этап, не сумма новых рестартов только sham.
Сохранены предыдущие логи. Неизменность настроек не равна непрерывной доступности.
Точность единиц kindnet:1786,9453125MiB=1,74506378GiB; раннее сообщение пользователю
с 1,79GiB исправлено. Точное число1873747968байт и равенство457458*4096 верны.
kindnet-refault-intervals.csv будет записан финальным diagnostic_evidence:
включены исходныйassessment, проверенныйpage size и сравнениебайтов.
Финальная проверка целостности различает полные хэши и два документированных
дописанных хвоста; добавлен тест, который отвергает изменение исходного префикса.
Python compile последних formatter/finalization/environment скриптов прошёл.

### 07:31 UTC — допуск и текущий длинный контроль
Все десять назначенных sham-попыток учтены: девять основных наблюдений и один
отказ подготовки до SQL-вмешательства. Проспективный критерий последней минуты
проходят 3/5 назначенных SQL-попыток и 2/5 контролей паузы. У четырёх измеренных
SQL-прогонов нет HTTP-ошибок, но один не проходит последний минутный p95.
Обновлён docs/stage12-baseline-protocol.md: гарантированное возвращение к здоровью
не установлено; процедура допуска выявляет неудачные старты, не скрывая их.
После technical failure перед последними четырьмя sham был дополнительный quiet gate.
В подписях графика убрано предположение независимости повторов на общем хосте.
Длинный Docker-контроль lifetime=0 начат 07:19:18.800 UTC; полные итоги ещё неизвестны.
Мониторинговая functions-cell 1200 остановлена как read-only оболочка; измерительные
процессы и координатор session85162 не прерывались. Новая read-only оболочка 1210.

### 07:54 UTC — полный результат lifetime=0
renewal-docker-no-lifetime-1800: main finished 07:49:19.819 exit0, cleanup ok
07:50:09.810. 782970 завершений, 7626 ошибок (0.9739836775%), 0 dropped,
76 секунд p95>=200ms, известны все1800 секунд. Основные участки ошибок:
157–176с (792), 221–225с (3), 898–941с (6831); отдельно есть p95-only секунды.
LifetimeClosed delta0, один postmaster, PG/API OOM и локальный swap наблюдённо0.
Полный ряд содержит host memory PSI max25.42%/IO78.61%, но начало крупных
эпизодов в срезах158.8 и893.8с имеет memory0/IO0–.01%. В последующих срезах
PG cpu .25/throttle1, InUse до120, горутины до2394. Это не доказывает конкретный
первичный trigger: lifetime не необходим, а давление на хост неоднородно во времени.
Новые GC histogram bounds максимум25.165824ms, observed backend IDs284 за всю
запись (не одновременные соединения). PG-диагностика после12с доступна~96.93%.
CPU med .14384, throttle periods med .04; это не описание всех всплесков.
Новый default Docker main helper started07:53:15.919. Его исходный IO PSI вырос
при подготовке после quiet gate; нельзя объявлять состояния хоста идентичными.
Cfree6.738GiB после первого длинного контроля. Прогнозирование по-прежнему выключено.
В финальный source seal добавлен docs/stage12-baseline-protocol.md. В stdout
сводки failure.json теперь называется recorded_failure_files; исходные файлы
ошибок и прежнее совместимое JSON-поле с пояснением не переписываются.

### 08:09 UTC — продолжение cgroup-наблюдения
Исходный шестичасовой collector session6900 завершился штатно (exit0); последний
файл обновлён08:04:09.673. Supervisor session37088 запустил новый именованный
сегмент, metadata started08:04:38.192; cgroup-scope-continuation.jsonl действительно
растёт. Новый сегмент содержит memory.stat и io.stat; исходный непрерывный сегмент
этих полей не имел. Изменение набора наблюдений произошло во время default Docker
контроля и будет раскрыто как ограничение сопоставимости с lifetime=0. В первом
срезе132группы, collection0.0785с/CPU0.0606с; memory PSI kindnet child32.51%,
память52162560из52428800байт. Это снимок, не средняя стоимость всего наблюдения.
Разбор scope теперь сохраняет refault/direct-reclaim deltas и отдельный CSV
cgroup-block-io.csv по каждому гостевому устройству, без сложения cgroup-иерархии.
Недоступные/первые/сброшенные счётчики остаются неизвестными. Все25 смысловых
тестов прошли; нагрузка/Go/PG не менялись. Полный разбор выполняется после нагрузок.
Read-only status cell1210 завершилась ошибкой notify на пустом последнем чанке
команды; измерители не затронуты. Cell1248 собирает все чанки и не теряет статус
при задержках WSL. В default Docker фиксируются реальные лаги диагностики
до~58с; их нельзя представлять как текущие или непрерывные измерения.
Cfree6.339GiB на08:09UTC. Данные не удалялись, не сжимались, кеши не сбрасывались.

### 08:35 UTC — второй длинный контроль, исходные данные сохранены
post-maintenance-docker-default-1800: generator Started07:53:16.089,
Finished08:23:15.459, exit0, OOMfalse. Контроллер получил bounded-timeout
08:24:23.681; cleanup08:28:26.424 failed для PG и API00–03 (stop25s/inspect60s).
Отдельная очистка08:30:09.433 успешна, cleanup-recovery-20261206-083004:
проверены owner, имя и исходный containerID всех пяти оставшихся контейнеров;
PG и доступные API логи сохранены, том данных оставлен. Kubernetes не менялся.
stage12_assess_failed_docker_reference.py проверил 782972 записи, все30 UID,
непрерывные sequences/интервалы14.5RPS, заданные1800s, исходный load SHA,
exit0 и ВСЕ полные исходные manifest-хэши. Новых late-append исключений нет.
Сохранён исходный planned run, без замены: 224402 scheduler_dropped (28.6603%
плановой когорты), 558570 HTTP-завершений, 127667 HTTP-ошибок (22.8560% от HTTP),
успешный поток239.391RPS. p95 определён в1245/1800 секунд,637из них>=200ms.
555окон без p95 не считаются здоровыми; полнота raw cohort при этом проверена.
PG после12с доступен~74.50%, API complete~96.41%; host memory max57.54/IO99.37%.
Нормальный containers-after snapshot не получен; это не штатно завершённый опыт.
Теперь3 salvaged main наблюдения,1 verified main с неудачей recovery,9 failure.json.
Новый coordinator session89181, stage12_resume_after_docker_reference.py:
разобран этот исходный reference, затем только оставшаяся Kubernetes-пара, IO-control
и финальный offline-разбор. Синтаксическая ошибка нового координатора исправлена
до начала его выполнения; не было создания плана/запуска нагрузки той неудачной командой.
Ожидаемое число valid main остаётся91; непромеренная sham-попытка остаётся отдельной.

Уточнение native-метода: проверены архивные environments-source.py и units-after.json
всех трёх hold-linux-300/900/1800. Не только API/PG, но также main/warm/probe
запускались через native systemd scopes и localhost; Docker helpers в native-
опытах НЕ использовались. Прежнее рабочее описание «общие Docker helpers» было
ошибочным. Исправлены методические формулировки; измерения не менялись.
Другая Docker/kind инфраструктура оставалась фоном того же WSL2-хоста.
Сопоставимость дополнительно ограничена исполнением/транспортом вывода наблюдателей.
Observed backend sessions внутри main: lifetime0=283, default Docker=2609;
это нижние наблюдённые количества сессий за весь интервал, не одновременные клиенты.

Kubernetes default main helper started08:35:48.327. Перед ним boundary snapshot
08:35:48.120: etcd restart8 (новый start08:18:42), APIserver24, controller-manager106,
scheduler108, все ready. От начала этапа исходные счётчики6/11/53/54.
kindnet restart5/startDec5T10:12:33 не изменился. Для нового etcd restart причина
по одному этому снимку не установлена; не переносить автоматически причину
прошлого рестарта. Предыдущие логи/события желательно сохранить между нагрузками
после текущего контроля, до возможного истечения TTL событий около09:18UTC.
Cfree5.905GiB после завершения Docker reference. Новая status cell1275 (порог9
известных failure-файлов), предыдущая1248 завершилась при обнаружении нового отказа.
scope-разбор сохранит непрерывные refault и per-device IO; подготовлен дополнительный
статический график kindnet-file-refaults, пока не отрисован. Compile новых скриптов
прошёл;25 смысловых тестов уже прошли. Прогнозные алгоритмы не менялись.

### 08:40 UTC — карта памяти kindnet без изменения лимита
Сохранён host-snapshots/kindnet-process-20261206-084049.json. Read-only сбор
занял1.3855с во время Kubernetes reference (это дополнительная наблюдательная
активность внутри main, не скрывать её). CRI ID совпал с прежним7c5f4e31...;
PID в kind-node1830, starttick до/после совпал. Прочитаны только /proc metadata,
не содержимое ELF, кеш не прогревался отдельным чтением бинарного файла.
RSS15700KiB, RssAnon8736KiB, RssFile6964KiB, swap0,9threads, exe/bin/kindnetd.
smaps PssAnon8736KiB/PssFile6956KiB. Это память процесса, не весь файловый кеш
его cgroup; нельзя объявлять memory.current50MiB размером Go-кучи. VmSize~1.3GB
также не является RSS. /proc/io read_bytes41803587584 — накопленное значение
за жизнь процесса, не чтение за данный30min опыт. Оно не превращено в скорость.
Финальный diagnostic-evidence сохранит отдельный kindnet-process-memory.csv.
Семантика сверена с man7 proc_pid_smaps и Linux6.18 cgroup-v2 documentation.
К~313s reference наблюдались LifetimeClosed120, PGcpu~.249/throttledperiods1,
memoryPSI0/IO~.12; к360s PG restart1 и восстановление. Это оперативные срезы,
полный анализ ещё впереди. Наличие других возможных кратких воздействий не исключается.

### 09:11–09:15 UTC — второй Kubernetes reference сохранён после отказа управления
30-минутный post-maintenance-kubernetes-default-1800 завершил исходное расписание.
Driver StartedAt 08:35:48.402591325, FinishedAt 09:05:50.333131788 UTC, exit 0,
OOMKilled false. Контроллер получил bounded-load failure в 09:06:54.285817;
исходная cleanup.json в 09:10:09.580683 содержит Docker stop/rm/inspect/attach
тайм-ауты и Kubernetes connection reset. Координатор 89181 завершился с ошибкой.
Очистка только проверенных ресурсов этапа завершена в 09:11:24.960951;
доказательства: cleanup-recovery-20261206-091050. Исходные failure/cleanup/manifest
не заменены. Сохранены предыдущие и текущие PostgreSQL logs. Дополнительный снимок
того же PG Pod UID dad4656c-e07d-43d7-bc07-568d01c54c90 показывает restartCount 5
и Running/Ready; это снимок очистки, а не нормальный финальный снимок всех API.

stage12_assess_failed_kube_reference.py проверил driver arguments, SHA генератора,
все 30 UID, непрерывные sequence, точное расписание с допуском одного последнего
тика и ВСЕ полные исходные SHA-256. Новых исключений late-append здесь нет.
782975 записей; 5254 scheduler drops; 112814 HTTP errors; max completion 1801.94847452 s.
Это четвёртое восстановленное основное наблюдение при сохранённом отказе управления,
не замена неудачного опыта. Технических failure.json теперь 10; наблюдений main 89.
Новый координатор stage12_resume_after_kube_reference.py продолжает только
оставшиеся CPU1 и IO-control, затем общий офлайн-разбор. Разработка прогнозов остановлена.

Read-only boundary watcher дождался проверенной очистки; снимок
host-snapshots/controlplane-20261206-091126.json выполнен до следующего main.
В нём etcd restartCount 8, start 08:18:42; сохранено событие Killing:
"Container etcd failed liveness probe, will be restarted", first 08:15:40,
last 08:18:40, count 4. Это подтверждает liveness для второго наблюдённого
перезапуска etcd; count 4 не означает четыре перезапуска. Предыдущий контейнер
закончил работу 08:17:32, exit 137, reason Error; OOM из этого не следует.
API server теперь restartCount 25, прежний завершился 09:06:21, новый стартовал
09:10:21; предыдущий лог содержит Handler timeout в 09:06:15. Controller-manager
111, scheduler 113. Их previous logs в этом снимке недоступны (код 1), это явно
сохранено. Эти значения накоплены от исходных 6/11/53/54, не число событий одного опыта.

C: свободно 4.840 GiB в 09:06:17 UTC; исходные данные не удалялись и не сжимались.
Добавлен в progress отдельный cleanup_pending, чтобы отсутствие активного main
не скрывало незавершённую очистку. Исходник recover-cleanup перед добавлением
текущего case сохранён в recover-cleanup-source-before-kube-reference.py.
Подготовлен stage12_memory_figure.py (ещё не запускался): все три исходных 30-min
hold, горутины, сумма Go live heap/анонимной памяти cgroup, новые GC histogram
bounds, memory PSI; пропуски не заполняются, график не оценивает утечку по одному пику.
Ожидается 15 PNG + 15 SVG после финального рендера и визуальной проверки.
В семантику добавлено: CPU PSI some avg10 не равен загрузке всех CPU, источник —
Linux 6.18 PSI documentation. Текущие проверенные измерения и алгоритмы не менялись.

### 09:16 UTC — остаточная задержка control plane после снятия нагрузки
На последнем интервале scope 09:15:22 (15.0400 s) неизменный новый etcd container
f53d8f39... имел 4.492764 s IO stall, memory stall 0; Pod 4.503269 s.
Родитель и контейнер не складывались. Root IO PSI был около 20%, readiness gate
ещё не допускал CPU1. Снимок host-snapshots/etcd-20261206-091610.json собран
за ~0.15 s вне main; в логах 09:16:08 linearizable read /registry/health занял
577 ms, другой range — 3.195 s, masterleases range — 2.970 s. Это спустя ~10 min
после HTTP main и ~5 min после очистки. Промежуточный офлайн-разбор предыдущего
опыта только что завершился; остаточную задержку нельзя считать чистой релаксацией
API без вмешательства наблюдателя. CPU1 продолжает ждать исходный quiet gate.
Новые etcd counters принадлежат новому ID; старые значения до 08:18 не вычитаются.
В финализатор добавлен ещё один read-only etcd snapshot после всех измерений,
до общего офлайн-разбора. Настройки и процессы control plane не менялись вручную.

### Проверка визуализации во время длинного CPU-контроля
Рендер ещё не выполнялся. stage12_render.py теперь разрывает линии диагностики
при пропусках более 15 MONOTONIC секунд; отсутствие значений не становится нулём.
Часовые сегменты раздельны, разрывы UTC >35 s либо обратный ход также дают разрыв.
HTTP one-second CSV содержит явные bins: undefined p95 остаётся пустым, ноль
завершённых успешных запросов остаётся известным счётчиком. Эти правила сохранятся
в render-method.json. Подпись long-holds явно указывает общую WSL2; pod-scaling —
длительность 60 s; history — возможность автоматических PG restarts.
Новый memory-график требует 30 API diagnostics для Go-агрегатов и 30 API cgroups
для суммы анонимной памяти/максимума PSI. Live heap — объекты предыдущего GC,
не мгновенные выделения и не RSS. Основные записи экспериментов не изменялись.

### 09:52–09:55 UTC — CPU1 завершён, поздний отрицательный эпизод сохранён
renewal-kubernetes-cpu1-1800: driver StartedAt09:20:31.450614846,
FinishedAt09:50:33.093807264 UTC, exit0, OOM false. Attach вернул управление
09:51:06.509826, внутри ограничения контроллера; complete есть, cleanup ok
09:52:01.180249. 782974 HTTP completions, 97 errors (0.01238866%), 0 drops,
13 p95-SLO seconds из1800 известных. Longest healthy streak1727s.
Ошибки только в секундных bins1728–1735; p95>=200:1727–1735,1746,1754,1770,1789.
Прогон не полностью здоровый, несмотря на длительное здоровое начало.

В CSV:1704–1724s OpenConnections52, InUse0–9, PG~.16–.17CPU, throttle0.
На1724.56s hostIO PSI1.99%. На1729.57s Open/InUse120/120, PG.5674CPU,
throttle.44898, goroutines788, новый GC bucket upper bound.201326592s,
hostIO6.65/memory.03. На1734.56 PG.96954CPU/throttle.92308, InUse107;
на1739.56 InUse0 и PG.4235. Счётчик lifetime остаётся348 во всём эпизоде
1724–1774s. Позднее hostIO растёт до84%+, memory до17.9%; большие IO stalls
сохраняются после освобождения пула. Это описательная последовательность при
5-секундной диагностике и avg10 PSI, не точное доказательство первичного триггера.
Ранее в этом же прогоне на~716s poolOpen58 при максимуме120; лимит4/4 не
означает постоянное число открытых соединений. На график renewal добавлен Open.

ВНИМАНИЕ: нормальный pods-after.json НЕ получен. pods-after-error.json содержит
Forbidden для kubernetes-admin/list pods; никакого изменения RBAC не делалось.
Нельзя трактовать отсутствие файла как нулевой restartCount. Одно вспомогательное
PowerShell-чтение этого отсутствующего файла вывело пустую сводку после ошибки;
она не сохранялась как научный результат и не используется. По всем диагностическим
срезам одна наблюдённая PG instance и полное покрытие API/PG, но общий конечный
снимок процессов неизвестен. Исходная ошибка остаётся в manifest.

control-plane-after09:51:23:etcd8,apiserver26(start09:51:22),manager112,
scheduler114 со старым временем старта. Дополнительный снимок
host-snapshots/controlplane-20261206-095501.json сохранил актуальный scheduler115
(start09:51:08), прежний завершился09:49:50; manager завершился09:49:45, новый
старт09:51:07. Previous logs подтверждают lease-renewal timeout и потерю лидерства,
API server Handler timeout09:51:05. Это read-only сбор во время light-warm
подготовки Docker IO-control, до его main (warm helper старт09:55:00.813).
Первый снимок scheduler мог отставать; счётчики не суммировать по снимкам.

C: free3.734GiB09:52:16, источник host-snapshots/windows-volume-20261206-095216.json.
Ничего не удалялось/сжималось/trim не выполнялся. IO-control прошёл quiet gate
09:53:50 (memory0,IO.13,60s) и начал подготовку; preflight attach с log-driver=none
успешен. Остаётся только этот30min main, затем общий офлайн-разбор.
Host refault figure подготовлен с серыми полосами main-интервалов из driver state
или подтверждённого salvage state; промежутки не названы idle, включают офлайн-разбор.

Для финального отчёта подготовлен ещё один график late-cpu1-episode (не рендерился):
последние100s CPU1, отдельные оси p95/errors, CPU/throttled-periods, Open/InUse,
lifetime, memory/IO PSI и новые GC bounds. Окно явно post-hoc, не прогноз.
Все97 ошибок находятся в1728–1735s; серый фон1727–1736 обозначает первый
p95-эпизод, последующие p95-only нарушения также показаны. Полный1800s опыт
сохраняется на общем графике. Итого ожидается16 PNG+16 SVG после финального QA.

## Завершение измерений и единый офлайн-анализ

Последний `io-docker-no-helper-log-1800` выполнил main 09:55:32.530–10:25:33.594 UTC,
генератор exit 0. Complete записан 10:25:55.673, cleanup успешен 10:26:37.711.
782971 HTTP-завершение, 15576 ошибок (1,98934571%), drops 0; 174 секунды
p95 ≥200 мс, известны все 1800 секунд. Максимальный здоровый участок 299 с.
Все 31 исходных ID API/PG сохранились, restartCount 0, конечное состояние running.
В сохранённых inspect main/probe/warm действительно LogConfig.Type=none;
все API/PG остались json-file. Удаление дублирующих helper-логов не устраняет
CPU/lifetime-волны (~620/955/1289/1624 с). PG .25 CPU достигает квоты, пул занят;
в этих срезах memory PSI 0, IO 0 либо 1,03. Максимальный IO PSI целого интервала
15,65%, memory 0. Один контроль не даёт точного независимого размера эффекта
логирования: меняется общий хост, в default-сравнении расширен cgroup-наблюдатель.

Итог учёта: 96 каталогов назначений, 91 пригодная основная запись, пять попыток
без основной записи. Из 91: 86 normal complete, четыре отдельно проверенных
salvage main, одна проверенная main с отрицательным исходом восстановления.
Все десять failure.json сохранены. Мониторы остановлены после последней очистки;
сессии Windows host/pressure/clocks, process IO, network и scope завершились exit 0.
25 тестов анализатора и компиляция десяти изменённых файлов прошли; команды и
вывод сохранены в analysis/code-validation.json. Начат единый пересчёт всех 91
записей с одинаковой финальной схемой. Прогнозные исходники не менялись.

В 10:48 UTC добавлен описательный офлайн-разбор трёх Windows-окон
`stage12_windows_episode.py`: стабильный CPU1 09:45–09:48, поздний эпизод вместе
с хвостом управления 09:49:18–09:51:45, main IO-контроля 09:55:33–10:25:33.
Окна post-hoc, не прогноз/не статистический тест; UTC Windows не выдаётся за
точное время события в госте. Сохранены 521 исходная выборка выбранных окон и
60 строк min/median/max. Поздняя текущая очередь диска median18/max32 против
всех нулей в стабильных 11 срезах. В 09:49:24 read67,14MB/s/PagesInput9919/s.
Поздняя RAM Available1799–2008MiB, WSL working4,84–4,92GiB; в последующем
IO-контроле RAM ниже1095–1852MiB, но median queue0/host memory PSI0. Это не
поддерживает объяснение одним общим уровнем свободной RAM. PagesInput включает
mapped files; период после main содержит управление и очистку.

Промежуточный отчёт 09:55 сохранён как interim-report-20261206-0955.md внутри
каталога данных. Корневой STAGE12_REPORT.md переписан вокруг окончательных
научных выводов; финальные отметки целостности, визуального QA и окружения
добавляются только после соответствующих проверок.

Первый визуальный QA go-memory-long-holds обнаружил два дефекта только графика:
ранний set_ylim(bottom=0) фиксировал верх общих осей по первому Linux-столбцу и
обрезал пики Docker/Kubernetes; условие api_cgroups==30 скрывало Kubernetes,
где наблюдаются 60 leaf cgroups (30 API +30 pause/sandbox). Исправлено: диапазон
общей оси вычисляется после всех трёх столбцов по всем конечным значениям;
для Kubernetes ожидаются 60 cgroups, подписи явно включают sandbox. Это не
изменение сырых данных/HTTP-итогов. Финальный PNG повторно просмотрен: пики
горутины/GC не обрезаны, анонимная память всех трёх сред показана. Число cgroups
не объявляется гарантией успешного чтения каждого отдельного файла памяти.
Рендер выполняется установленным Windows Python 3.13/matplotlib 3.11.2 с
PYTHONUTF8=1: у системного WSL Python matplotlib отсутствует, установка не нужна.

Финальная проверка времён по единым CSV исправила приблизительные времена
из ранних заметок: они могли быть elapsed от запуска probe, а не seconds от main.
В финальном отчёте Docker900 onset270/606, last_bad309/635, recovery_start310/636,
validated_end370/696; Linux900 onset275/611, last_bad320/642,
recovery_start321/643, validated_end381/703. Это прямые значения итогового
degradation-episodes.csv, определение — следующая здоровая60s с проверкой потока,
не физическая tau. HTTP/diagnostics не изменялись. На временных графиках
подготовка/cleanup за пределами отображаемого main больше не задают Y-масштаб;
для warm-dynamics оставлены явно выбранные -5..120s и неотрицательные оси.

Финальный общий разбор остановился в resource_audit из-за отсутствующих
build.json у pilot-003/004/005. Исходник до исправления и запись ошибки сохранены.
Аудит теперь оставляет эти три покейсных происхождения бинарников неизвестными,
а фактические cgroup-ресурсы читает из диагностики. Основные измерения не повторялись.
Все 91 записи пересчитаны по единой схеме; pending_uniform_reanalysis пуст.
Общий офлайн-разбор завершён stage12_finish_offline.py в 11:23:51 UTC.
Целостность: 6454 файла, 6458 проверок, необъяснённых расхождений нет; защищённые
этапы 10–11 и 12 исходных файлов приложения совпали. Два ранее описанных хвоста
sham-2-sql_all проверены по исходным префиксам и отдельным полным SHA-256.

Визуально просмотрены все 16 финальных PNG, соответствующие SVG сохраняются.
Дополнительно исправлена только отрицательная нижняя граница оси задержки на
kubernetes-15min-mechanism; после повторного рендера график просмотрен ещё раз.
Численные результаты не изменялись. Обработка читает готовую summary.json,
рендер больше не пересчитывает таблицы. Итоговый QA хранит хэши просмотренных PNG.

В 11:24:47 UTC завершена проверка исходного стенда: активных нагрузок Stage12 нет,
namespace удалён после проверки владельца и отсутствия объектов кроме default SA
и root CA. Семь принадлежащих Stage12 PG volumes и нативные данные сохранены.
Спецификации go-lab совпадают, kind node тот же. Три API, PG и монитор Ready;
три чтения items/1 и получение метрик успешны. Node Ready; системные Pod готовы,
control plane restarts 8/26/112/115. Это текущая доступность, не повтор всей
измерительной валидации этапа 9 и не непрерывное здоровье в ходе исследования.
После финального QA последняя запись артефактов — SHA-256 manifest с копиями
исходников и документов; дальнейшие действия только чтение.
