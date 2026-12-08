"""Validate saved stage-2 evidence; no live cluster access or dependencies.

python scripts/verify_stage2.py RESULTS_DIR STAGE1_BASELINE_DIR
"""
import json
import statistics
import sys
from datetime import datetime, timedelta
from pathlib import Path


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


root, baseline = map(Path, sys.argv[1:])
samples = [json.loads(line) for line in (root / "metrics-samples.jsonl").read_text(encoding="utf-8-sig").splitlines()]
final = read(root / "pods-final.json")
inventory = read(root / "kubernetes.json")
node = read(root / "node.json")
load = read(baseline / "summary.json")
probe = read(root / "tcpcheck-pods.json")
assert load["planned"] == load["completed"] == load["successful"] == 1200, load
assert load["errors"] == load["dropped"] == 0, load
loss_keys = ("perf_lost", "kernel_output_errors", "tracking_errors", "pending_queue_dropped", "series_dropped", "metadata_errors")
for sample in [*samples, final, probe]:
    assert all(sample["health"][key] == 0 for key in loss_keys), sample["health"]

pods = {item["metadata"]["uid"]: item for item in inventory["items"] if item["kind"] == "Pod"}
services = {item["metadata"]["name"]: item["metadata"]["uid"] for item in inventory["items"] if item["kind"] == "Service"}
api = [pod for pod in final["pods"] if pod["pod"] in load["instances"]]
assert len(api) == 3, api
end = timestamp(load["started_at"]) + timedelta(seconds=load["elapsed_seconds"])
# Use the last sample with 1200..1499 observed connects (including warmup).
# This is a full 60-second rate window while the generator is still active.
# Wall time may be corrected by WSL, so do not infer completion from UTC alone.
active_samples = [s for s in samples if any(p["pod"].startswith(baseline.name + "-") and 1200 <= p["connect_established"] < 1500 for p in s["pods"])]
assert active_samples
rate_sample = active_samples[-1]
rates = {pod["pod_uid"]: pod for pod in rate_sample["pods"]}
rows = []
for pod in api:
    expected = pods[pod["pod_uid"]]
    assert pod["pod"] == expected["metadata"]["name"]
    assert pod["node"] == expected["spec"]["nodeName"] == node["metadata"]["name"]
    assert pod["node_uid"] == node["metadata"]["uid"]
    assert pod["connect_errors"] == 0
    assert pod["connect_attempts"] == pod["connect_established"] > 0
    assert pod["accepted"] >= load["instances"][pod["pod"]]
    pg = [s for s in pod["services"] if s["service"]["name"] == "postgres"]
    assert len(pg) == 1 and pg[0]["service"]["uid"] == services["postgres"]
    assert pg[0]["service"]["match"] == "cluster_ip"
    assert pg[0]["connect_established"] == pod["connect_established"]
    assert any(s["service"]["uid"] == services["api"] and s["service"]["match"] == "endpoint_membership" for s in pod["services"])
    rows.append({key: pod[key] for key in ("pod", "pod_uid", "connect_attempts", "connect_established", "accepted", "connect_errors", "connect_mean_ms", "connect_samples")} | {
        "measured_http_requests": load["instances"][pod["pod"]],
        "inbound_per_second": rates[pod["pod_uid"]]["inbound_connections_per_second"],
    })

checks = [pod for pod in probe["pods"] if pod["pod"].startswith("tcpcheck-") and pod["connect_attempts"] == 20]
assert len(checks) == 1
check = checks[0]
assert check["connect_established"] == check["connect_errors"] == 10
failures = [s for s in check["services"] if s["service"]["name"] == "tcp-refused"]
assert len(failures) == 1 and failures[0]["error_reasons"] == {"ECONNREFUSED": 10}
load_pods = [pod for pod in final["pods"] if pod["pod"].startswith(baseline.name + "-")]
assert len(load_pods) == 1
load_pod = load_pods[0]
assert load_pod["connect_errors"] == 0
assert load_pod["connect_attempts"] == load_pod["connect_established"] == 1500  # 300 warmup + 1200 measured
assert any(s["service"]["uid"] == services["api"] and s["service"]["match"] == "cluster_ip" for s in load_pod["services"])

memory, cpu = [], []
for line in (baseline / "resources.jsonl").read_text(encoding="utf-8-sig").splitlines():
    for sample in json.loads(line):
        if not (timestamp(load["started_at"]) <= timestamp(sample["time"]) <= end):
            continue
        for container in sample.get("containers", []):
            if container["name"] == "monitor":
                memory.append(container["memory"]["workingSetBytes"] / 2**20)
                cpu.append(container["cpu"]["usageNanoCores"] / 1e6)
assert memory and cpu
result = {
    "validated": True, "baseline": str(baseline), "observed_at": final["observed_at"],
    "rate_sample_at": rate_sample["observed_at"], "http": load, "api": rows,
    "load_pod": {key: load_pod[key] for key in ("pod", "pod_uid", "connect_attempts", "connect_established", "connect_errors", "connect_mean_ms")},
    "probe": {key: check[key] for key in ("pod", "pod_uid", "connect_attempts", "connect_established", "connect_errors")},
    "monitor": {"sample_count": len(memory), "working_set_mib_max": max(memory), "cpu_millicores_mean": statistics.mean(cpu), "cpu_millicores_max": max(cpu)},
    "health": final["health"], "node_uid": node["metadata"]["uid"], "services": services,
}
(root / "verification.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps(result, indent=2, ensure_ascii=False))
