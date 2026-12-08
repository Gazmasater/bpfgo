#!/usr/bin/env python3
"""Render the local stage-4 report from completed experimental evidence."""
import json
from pathlib import Path
import statistics
import sys

from analyze_faults import analyze


def render(directory):
    directory = Path(directory).resolve()
    result = analyze(directory)
    cleanup = json.loads((directory/"cleanup.json").read_text())
    if not result["complete"] or not result["consecutive_windows"] or not cleanup["ok"]:
        raise ValueError("a completed, continuous, restored experiment is required")
    (directory/"summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    rows = [json.loads(line) for line in (directory/"windows.jsonl").read_text().splitlines()]
    targets = json.loads((directory/"targets.json").read_text())
    health = json.loads((directory/"final-pods.json").read_text())["health"]
    rel = "results/"+directory.name
    def percent(v):
        return "—" if v is None else f"{100*v:.2f}%"
    def metric_row(label, data):
        return f"| {label} | {data['tp']} | {data['fp']} | {data['fn']} | {data['tn']} | {percent(data['precision'])} | {percent(data['recall'])} | {percent(data['accuracy'])} |"
    matrices = "\n".join(metric_row(label, result[key]) for label, key in [
        ("Затронутый Pod: относительное + общее правило", "pods"),
        ("Общая деградация: решение на всю орбиту", "common"),
        ("Только относительный детектор этапа 3", "peer_only_pods"),
        ("Затронутый Pod, включая переходные окна", "all_windows_including_transitions")])
    scenarios = "\n".join(metric_row(name, data) for name, data in result["by_scenario"].items())
    latency = "\n".join(f"| {d['trial']} | {d['first_correct_seconds']:.2f} |" if d["first_correct_seconds"] is not None
                        else f"| {d['trial']} | не обнаружено |" for d in result["detection_latency"])
    observed = {}
    for row in rows:
        if not row["scored"]:
            continue
        name = row["trial"].rsplit("-", 1)[0] if row["phase"] == "fault" else row["phase"]
        for g in row["report"]["groups"]:
            for o in g["dependency_orbits"]:
                if o["direction"] != "outbound" or o["service"]["name"] != "postgres":
                    continue
                for p in o["members"]:
                    key = (name, "затронут" if p["pod_uid"] in row["affected"] else "здоров")
                    observed.setdefault(key, [[], []])
                    for i, metric in enumerate(("connect_mean_ms", "error_ratio")):
                        if p[metric] is not None:
                            observed[key][i].append(p[metric])
    observations = []
    for (name, role), (latencies, errors) in observed.items():
        ms = f"{statistics.median(latencies):.3f}" if latencies else "нет успешных TCP"
        observations.append(f"| {name} | {role} | {ms} | {percent(statistics.median(errors)) if errors else 'нет данных'} |")
    leases = []
    for file in directory.glob("*.json"):
        if file.name.startswith(("delay_one-", "errors_one-", "all_delay-")):
            state = json.loads(file.read_text())
            child = next(q for q in state["qdisc_fault_stats"] if q["handle"] == "4b10:")
            leases.append((state["mode"], child["packets"], child["drops"], state["restored"]))
    delayed = sum(p for mode, p, _, _ in leases if mode == "delay")
    dropped = sum(d for mode, _, d, _ in leases if mode == "loss")
    pods = "\n".join(f"- `{t['pod']}` — `{t['pod_uid']}`." for t in targets)
    error_counts = json.dumps(result["http_error_counts"], ensure_ascii=False, indent=2)
    quality = json.dumps(health, ensure_ascii=False, indent=2)
    text = f"""# Этап 4: измеренная точность обнаружения неисправностей

Эксперимент `{directory.name}` выполнен на kind `go-lab`: три API Pod,
общий PostgreSQL, действующий Go/eBPF-монитор. **9 из 9 вмешательств выполнены**,
все сетевые ограничения сняты, исходные настройки API и окно монитора восстановлены.
Код и результаты находятся локально в `C:\\Users\\admin\\bpfgo-procnet`.

## Методика

Параметры зафиксированы до измерений: 5 одинаковых GET/с на каждый Pod,
80 мс задержки исходящих пакетов к PostgreSQL:5432, либо 100% потерь этого трафика.
Три повторения каждого сценария: задержка одного Pod, ошибки одного Pod,
задержка всех. Каждый Pod получил одиночную задержку и одиночный отказ.
Во время измерения пул: 16 открытых, 0 простаивающих подключений; окно 10 с,
подтверждение после двух окон, минимум 20 исходов на Pod.
Порог общего ухудшения: handshake >20 мс у каждого Pod либо ошибки >10% у каждого.

Основная оценка: окна 3–5 каждого сбоя, окна 3–4 каждого восстановления,
два нормальных окна в начале. Всего окон: **{result['scored_windows']}**, решений по Pod: **{result['pods']['decisions']}**,
из них {result['pods']['tp']+result['pods']['fn']} положительных и {result['pods']['tn']+result['pods']['fp']} отрицательных.
Покрытие ошибок/частоты: **{result['covered_windows']}/{result['scored_windows']}**, отказов от оценки: **{result['abstained_windows']}**.
TCP-задержка доступна в {result['metric_covered_windows'].get('connect_mean_ms', 0)} окнах: при полной потере
пакетов успешных соединений нет, и задержка корректно остаётся неопределённой.

## Результаты

| Оценка | TP | FP | FN | TN | Precision | Recall | Accuracy |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
{matrices}

FPR для основной оценки Pod: **{percent(result['pods']['false_positive_rate'])}**.
Точность по сценариям (те же заранее выбранные оценочные окна):

| Сценарий | TP | FP | FN | TN | Precision | Recall | Accuracy |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
{scenarios}

Последняя строка первой таблицы включает все переходные окна: задержку подтверждения
после начала сбоя и остаточные тревоги после его снятия. Она не исключает эти ошибки
из результата. Основную accuracy следует читать вместе с этой строкой и временем обнаружения.
Для переходных окон метка соответствует состоянию инжектора при получении результата;
само окно может содержать измерения по обе стороны переключения.

Медиана времени первого правильного определения набора Pod и типа сбоя:
**{result['latency_median_seconds']:.2f} с**. Время монотонное, включает опрос примерно раз в секунду.

| Вмешательство | Первое правильное обнаружение, с |
| --- | ---: |
{latency}

## Наблюдаемые сетевые показатели

Ниже — медианы значений по Pod и оценочным окнам; задержка каждого окна
является средним временем TCP handshake, а не временем SQL или HTTP.

| Сценарий | Pod | TCP handshake, мс | Доля ошибок |
| --- | --- | ---: | ---: |
{chr(10).join(observations)}

Счётчики netem подтверждают прохождение **{delayed} пакетов через задержку**
и **{dropped} отброшенных пакетов**. Все {len(leases)} отдельных очередей Pod
восстановлены до `noqueue`. Общий сбой требует трёх очередей на повторение.
Относительный детектор видит локальные выбросы; одинаковое ухудшение всей орбиты
выявляет добавленное абсолютное правило `common_mode`.

Выполнено **{result['http_requests']} HTTP-запросов**. Ошибочные исходы генератора:

```json
{error_counts}
```

HTTP 503 при потере пакетов — ожидаемый результат отмены SQL по таймауту API.
Закрытие незавершённого TCP записывается как `closed_before_established`.

## Качество данных и восстановление

Итоговые счётчики монитора до его возврата к обычному окну:

```json
{quality}
```

`unattributed_events` включает трафик процессов вне наблюдаемых Pod;
это отдельный счётчик, не потеря perf-событий. Разрывов последовательности окон нет.
Восстановление исходного шаблона API проверено точным сравнением; Kubernetes rollout
API и DaemonSet завершён. Обычный пул и окно 30 с возвращены. Правило общей
деградации остаётся включённым. При простое может быть `insufficient_data`.

Во время опыта использовались Pod:

{pods}

## Воспроизведение и ограничения

Команда: `.\\faults.ps1`. [Подробная методика и восстановление](docs/faults.md).
Проверены Go-тесты обоих проектов, race-тесты детектора/метаданных,
Python-тесты расчёта матрицы ошибок, сборка и синтаксис скриптов.

Это измерение на одном ноутбуке, одной Node и сильных искусственных сбоях.
Соседние окна коррелируют; число решений не равно числу независимых экспериментов.
Результат не доказывает такую же точность для слабых/коротких сбоев, обычного пула,
нескольких Node, другой нагрузки или иной сети. Порог 20 мс — настройка этого стенда.
Детектор показывает локальное либо общее ухудшение наблюдаемой зависимости,
но не устанавливает физическую причину общей неисправности.

Исходные данные: [summary.json]({rel}/summary.json), [все окна]({rel}/windows.jsonl),
[расписание]({rel}/events.jsonl), [HTTP]({rel}/requests.jsonl),
[восстановление]({rel}/cleanup.json), [зафиксированный план]({rel}/plan.json).
Подготовительный запуск `faults-20261205-001648` завершился до нагрузки из-за
особенности Docker cp для systemd `/run`; настройки были восстановлены.
Он не включён в измерения. В рабочем запуске файлы `/run` передаются через exec.
"""
    return text


if __name__ == "__main__":
    Path(sys.argv[2]).write_text(render(sys.argv[1]), encoding="utf-8")
