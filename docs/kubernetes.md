# TCP-метрики Kubernetes в kind

Модуль дополняет ветку `ProcNet_monitor`. Один DaemonSet Pod на Node использует
существующие tracepoints `connect` и `accept`/`accept4`, а также
`sock/inet_sock_set_state` для результата асинхронного соединения.
Приложение и PostgreSQL не требуют sidecar или изменения исходного кода.

## Запуск

Проверенный стенд: Windows + Ubuntu-24.04/WSL2, Linux amd64
`6.18.33.2-microsoft-standard-WSL2`, kind `go-lab`, Kubernetes `v1.33.12`,
cgroup v2, BTF `/sys/kernel/btf/vmlinux`. WSL: 8 ГБ, 4 CPU, swap 2 ГБ.
Для сборки нужны Go 1.24.2+, clang, llvm и libbpf-dev в Linux; Docker, kind и kubectl.
В этом окружении установлены Go 1.24.12 и clang 18.

Из PowerShell в каталоге репозитория:

```powershell
.\monitor.ps1 build       # go generate, тесты, статический Linux binary, образ
.\monitor.ps1 deploy      # загрузка в kind, RBAC, DaemonSet, Service
.\monitor.ps1 forward     # оставить терминал открытым
```

В другом терминале:

```powershell
.\monitor.ps1 status
.\monitor.ps1 snapshot
.\monitor.ps1 tcpcheck    # отдельный Job: 10 успехов + 10 отказов
```

По умолчанию используется `../kind-go-lab/.kube/config`; можно передать
`-Kubeconfig путь`, `-Distro Ubuntu-24.04`, `-Port 19464`.
Скрипт не меняет системный PATH; только исключает устаревшие пути к отсутствующему
дистрибутиву `Ubuntu` для запуска текущего процесса.

В Linux/WSL из того же каталога:

```sh
bash monitor.sh build
bash monitor.sh deploy
bash monitor.sh forward
# в другом терминале:
bash monitor.sh snapshot
```

Linux-скрипт использует `KUBECONFIG`, а при отсутствии переменной —
`../kind-go-lab/.kube/config-linux`. `forward` слушает только `127.0.0.1:19464`.
После пересоздания Pod монитора запустите port-forward заново.

| Endpoint | Содержание |
| --- | --- |
| `/pods` | JSON: каждый Pod, UID, Node, Service, счётчики, среднее TCP-время и частота |
| `/metrics` | Prometheus text exposition с histogram и labels |
| `/readyz` | 200, если tracepoints подключены, reader работает, метаданные моложе 30 секунд |
| `/debug/vars` | Исходные expvar-метрики трассировщика |

Prometheus/Grafana в этот этап не устанавливаются. JSON уже содержит частоту за
последние 60 секунд; `/metrics` готов к опросу внешним Prometheus.
Аннотации DaemonSet сами по себе не запускают сборщик Prometheus.

## Что измеряется

| Метрика | Значение |
| --- | --- |
| `bpfgo_tcp_connect_attempts_total` | Новая попытка `connect` TCP-сокета |
| `bpfgo_tcp_connections_total{direction="outbound"}` | Переход исходящего сокета в `TCP_ESTABLISHED` |
| `bpfgo_tcp_connections_total{direction="inbound"}` | Успешный `accept`/`accept4` приложения |
| `bpfgo_tcp_connect_errors_total` | Завершение исходящей попытки без установки соединения |
| `bpfgo_tcp_connect_failures_total{reason=...}` | Те же ошибки с причиной, например `ECONNREFUSED` |
| `bpfgo_tcp_connect_duration_seconds` | Histogram: `sys_enter_connect` → `TCP_ESTABLISHED` |
| `bpfgo_tcp_connections_per_second{direction=...}` | Успешные исходящие / принятые входящие соединения за последние 60 с, делённые на 60 |
| `bpfgo_tcp_connect_attempts_per_second` | Попытки за последние 60 с, делённые на 60 |
| `bpfgo_pod_info` | Инвентарь Pod, включая Pod без сетевых событий |

`EINPROGRESS`/`EALREADY` не считаются ошибками. Владелец сокета сохраняется при
`connect`: обработчик состояния может исполняться в softirq, где текущий процесс
не является владельцем. Удаление записи ожидающего соединения определяет,
какой обработчик имеет право выдать единственное завершающее событие.
Если сокет закрыт до установки соединения без `sk_err`, причина —
`closed_before_established`, а не выдуманный `ETIMEDOUT`.

Время измеряется только для успешных исходящих соединений. Это не время HTTP-запроса,
не SQL latency и не чистый RTT: в интервал входит работа ядра после входа в `connect`.
Для входящего соединения наблюдается `accept`, поэтому длительность его handshake
серверному Pod не приписывается. Без образцов `connect_mean_ms` в JSON равен `null`.
Сокеты, открытые до запуска монитора, не создают новые события установления.

Счётчики относятся к текущему запуску DaemonSet. Окно частоты использует монотонные
часы Go, чтобы коррекции системного времени WSL не смещали его. Частота в первую минуту делится
на полное окно 60 с. Для хранения истории используйте Prometheus либо `snapshot`.
Входящие счётчики API включают readiness/liveness probes и диагностические запросы.
Пул соединений API к PostgreSQL даёт гораздо меньше TCP-подключений, чем HTTP-запросов.

## Идентификаторы

У всех сетевых серий есть `namespace`, `pod`, `pod_uid`, `node`, `node_uid`,
`service_namespace`, `service`, `service_uid`, `service_match`.

Pod определяется по `bpf_get_current_cgroup_id()` и inode cgroup v2 в read-only
монтировании Node. UID извлекается из путей Kubernetes cgroupfs/systemd и проверяется
по API Kubernetes. PID или IP не используются как идентификатор владельца.
Пересозданный Pod получает отдельную серию, даже при повторении имени или IP.

Service определяется так:

- `cluster_ip`: исходный адрес `connect` до DNAT совпал с ClusterIP и TCP-портом Service;
- `endpoint_membership`: входящий порт Pod входит ровно в один Service по EndpointSlice;
- `ambiguous`: входящий endpoint относится к нескольким Service, UID оставлен пустым;
- `unresolved`: соответствия нет или метаданные ещё не поступили, UID оставлен пустым.

`endpoint_membership` описывает принадлежность endpoint, а не доказывает прохождение
пакета через конкретный Service. Это относится также к kubelet probes, NodePort и
прямым Pod-IP подключениям. Исходящие подключения к headless Service, внешнему IP
или напрямую к Pod IP не получают предположительный Service UID.

Метаданные обновляются каждые 2 с. Неизвестные cgroup события ждут до 10 с
(очередь до 4096). Идентификаторы удалённых Pod удерживаются до 5 минут для запоздалых
событий; сетевые серии удаляются после 10 минут без событий, когда Pod уже отсутствует.
У живого Pod счётчики сохраняются и в период простоя. Лимит — 10000 серий на монитор.
Все Pod видны в JSON с нулями; до первого события в Prometheus есть только inventory.

`perf_lost`, `kernel_output_errors`, `tracking_errors`, `pending_queue_dropped`,
`series_dropped` показывают потери. `metadata_errors` — ошибки обновления API.
`unattributed_events` включает трафик хоста и namespace вне `go-lab`; его рост сам
по себе не означает потери событий наблюдаемых Pod. Старый поток JSON-логов
трассировщика остаётся общесистемным; ограничение namespace применяется к новым метрикам.

## PromQL

```promql
# Новые исходящие подключения каждого Pod за секунду
sum by (namespace, pod, pod_uid, node) (
  rate(bpfgo_tcp_connections_total{direction="outbound"}[1m])
)

# Ошибки подключения
sum by (pod, pod_uid) (rate(bpfgo_tcp_connect_errors_total[1m]))

# p95 установки TCP по Pod; при малом числе образцов ориентируйтесь на count
histogram_quantile(0.95,
  sum by (le, pod, pod_uid) (rate(bpfgo_tcp_connect_duration_seconds_bucket[5m]))
)
```

## Развёртывание и проверки

Манифест рассчитан на Node `go-lab-control-plane` и namespace `go-lab`. RBAC разрешает
только чтение Pod, Service, EndpointSlice и конкретного Node. Для нескольких Node
расширьте `resourceNames` роли и опрашивайте каждый DaemonSet Pod отдельно.
Данный простой клиент опрашивает API без watch/pagination; он рассчитан на тестовый стенд.

Привилегированный контейнер нужен здесь для загрузки eBPF/tracepoints в ядро kind/WSL.
Файловая система образа и монтирования tracing, BTF, cgroup доступны только на чтение;
`hostPID` и `hostNetwork` не используются. Это лабораторная конфигурация, не готовый
профиль минимальных capabilities для произвольного production-ядра.

```sh
go generate ./...
go test ./...
go vet ./...
sudo env PATH="$PATH" BPFGO_INTEGRATION=1 go test -count=1 ./...
```

Integration suite проверяет настоящие TCP/UDP/TLS события ядра, а новый lifecycle-тест —
успех, отказ, длительность, cgroup и отсутствие дублей. Тестовая обвязка определяет
kernel TGID через контрольный loopback `connect`, поскольку `os.Getpid()` внутри
WSL/контейнера может возвращать другой PID. Семантика production-флага `-pid` не меняется.

`tcpcheck` использует отдельный Service `tcp-refused` с закрытым targetPort 65432
и не изменяет конфигурацию PostgreSQL. После сохранения результатов его можно убрать:

```sh
kubectl -n go-lab delete job/tcpcheck service/tcp-refused
# Остановка только монитора:
kubectl delete -f deploy/kubernetes.yaml
```

Снятые показатели и условия замера: [STAGE2_REPORT.md](../STAGE2_REPORT.md).
