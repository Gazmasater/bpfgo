#!/usr/bin/env python3
"""Score predeclared windows against injector labels; never discard abstentions."""
import collections
import json
from pathlib import Path
import statistics
import sys


def prediction(report):
    orbits = [o for g in report.get("groups", []) for o in g["dependency_orbits"]
              if o["direction"] == "outbound" and o["service"]["name"] == "postgres"]
    reliable = report.get("reliable", False)
    peer, members, common = set(), set(), False
    eligible = {}
    for orbit in orbits:
        members.update(p["pod_uid"] for p in orbit["members"])
        for c in orbit["comparisons"]:
            eligible[c["metric"]] = c["state"] != "insufficient_data" and reliable
            if reliable:
                peer.update(v["pod_uid"] for v in c["values"] if v["state"] == "anomalous")
        if reliable and any(c["state"] == "anomalous" for c in orbit.get("common_mode") or []):
            common = True
    # Error-ratio outcomes remain measurable when no connection succeeds.
    covered = reliable and len(members) == 3 and eligible.get("error_ratio", False) and eligible.get("attempt_rate", False)
    return dict(peer=peer, affected=peer | (members if common else set()), common=common,
                members=members, covered=covered, metric_coverage=eligible)


def confusion(truth, predicted, counts):
    counts[("tp" if predicted else "fn") if truth else ("fp" if predicted else "tn")] += 1


def metrics(counts):
    c = {key: counts.get(key, 0) for key in ("tp", "fp", "fn", "tn")}
    def ratio(a, b):
        return a/b if b else None
    return dict(**c, precision=ratio(c["tp"], c["tp"]+c["fp"]), recall=ratio(c["tp"], c["tp"]+c["fn"]),
                false_positive_rate=ratio(c["fp"], c["fp"]+c["tn"]),
                accuracy=ratio(c["tp"]+c["tn"], sum(c.values())), decisions=sum(c.values()))


def analyze(directory):
    directory = Path(directory)
    rows = [json.loads(s) for s in (directory/"windows.jsonl").read_text().splitlines()]
    targets = json.loads((directory/"targets.json").read_text())
    uids = {t["pod_uid"] for t in targets}
    trials = json.loads((directory/"trials.json").read_text())
    plan = json.loads((directory/"plan.json").read_text())
    tables = {name: collections.Counter() for name in ("pods", "peer_only_pods", "common")}
    all_windows = collections.Counter()
    by_scenario = collections.defaultdict(collections.Counter)
    selected, covered, metric_coverage = 0, 0, collections.Counter()
    for row in rows:
        p = prediction(row["report"])
        for uid in uids:
            confusion(uid in set(row["affected"]), uid in p["affected"], all_windows)
        if not row["scored"]:
            continue
        selected += 1
        covered += int(p["covered"])
        metric_coverage.update(k for k, v in p["metric_coverage"].items() if v)
        truth = set(row["affected"])
        scenario = row["trial"].rsplit("-", 1)[0] if row["phase"] == "fault" else row["phase"]
        for uid in uids:
            confusion(uid in truth, uid in p["affected"], tables["pods"])
            confusion(uid in truth, uid in p["peer"], tables["peer_only_pods"])
            confusion(uid in truth, uid in p["affected"], by_scenario[scenario])
        confusion(row["common_expected"], p["common"], tables["common"])
    latency = []
    for trial in trials:
        alarms = []
        for row in rows:
            if row["trial"] != trial["name"] or row["phase"] != "fault":
                continue
            p = prediction(row["report"])
            if p["affected"] == set(trial["affected"]) and p["common"] == (trial["scenario"] == "all_delay"):
                alarms.append(row["elapsed"] - trial["start"])
        latency.append(dict(trial=trial["name"], first_correct_seconds=min(alarms) if alarms else None))
    expected_trials = 3*plan["repetitions"]
    expected = len(plan["normal_score_offsets"])+expected_trials*(len(plan["fault_score_offsets"])+len(plan["recovery_score_offsets"]))
    sequences = [r["report"]["window_sequence"] for r in rows]
    complete = selected == expected and len(trials) == expected_trials and all("end" in t for t in trials)
    continuous = all(b == a+1 for a, b in zip(sequences, sequences[1:]))
    http = collections.defaultdict(list)
    errors = collections.Counter()
    if (directory/"requests.jsonl").exists():
        for line in (directory/"requests.jsonl").read_text().splitlines():
            sample = json.loads(line)
            http[sample["pod"]].append(sample["latency_ms"])
            if sample["status"] != 200 or sample.get("error"):
                errors[str(sample["status"])+":"+sample.get("error", "http_error")] += 1
    latencies = [x["first_correct_seconds"] for x in latency if x["first_correct_seconds"] is not None]
    return dict(complete=complete, consecutive_windows=continuous, scored_windows=selected, expected_scored_windows=expected,
                covered_windows=covered, abstained_windows=selected-covered, metric_covered_windows=dict(metric_coverage),
                **{k: metrics(v) for k, v in tables.items()},
                all_windows_including_transitions=metrics(all_windows),
                by_scenario={k: metrics(v) for k, v in by_scenario.items()}, detection_latency=latency,
                latency_median_seconds=statistics.median(latencies) if latencies else None,
                http_requests=sum(map(len, http.values())), http_per_pod={k: len(v) for k, v in http.items()},
                http_error_counts=dict(errors))


if __name__ == "__main__":
    result = analyze(Path(sys.argv[1]))
    print(json.dumps(result, indent=2))
