"""Verify the archived live group experiment: python3 scripts/verify_groups.py RESULTS_DIR."""
import itertools
import json
import math
import statistics
import sys
from pathlib import Path

root = Path(sys.argv[1])
def read(name):
    return json.loads((root / name).read_text(encoding="utf-8-sig"))

target = read("target.json")
results = {}
for phase, expected in (("normal", "normal"), ("anomaly", "anomalous"), ("recovery", "normal")):
    report = read(phase + ".json")
    assert report["reliable"] and report["elapsed_seconds"] >= 30
    group = report["groups"][0]
    assert set(map(tuple, group["group"]["permutations"])) == set(itertools.permutations(range(3)))
    assert len(group["node_orbits"]) == 1 and len(group["node_orbits"][0]) == 3
    assert len(group["dependency_orbits"]) == 2
    assert len({p["replica_signature"] for p in group["slots"]}) == 1
    for orbit in group["dependency_orbits"]:
        assert len(orbit["edges"]) == len(orbit["members"]) == 3
        pod_vertices = {"pod:" + p["pod_uid"] for p in orbit["members"]}
        service_vertex = "service:" + orbit["service"]["uid"]
        assert {e["kind"] for e in orbit["edges"]} == {orbit["direction"]}
        if orbit["direction"] == "inbound":
            assert {e["from"] for e in orbit["edges"]} == {service_vertex}
            assert {e["to"] for e in orbit["edges"]} == pod_vertices
        else:
            assert {e["to"] for e in orbit["edges"]} == {service_vertex}
            assert {e["from"] for e in orbit["edges"]} == pod_vertices
            assert all(c["state"] == "insufficient_data" for c in orbit["comparisons"])
    incoming = next(o for o in group["dependency_orbits"] if o["direction"] == "inbound")
    comparison = incoming["comparisons"][0]
    assert comparison["state"] == expected
    values = [v["value"] for v in comparison["values"]]
    assert math.isclose(comparison["reference_median"], statistics.median(values))
    assert math.isclose(comparison["reynolds_average"], statistics.mean(values))
    alerts = [v for v in comparison["values"] if v["state"] == "anomalous"]
    if phase == "anomaly":
        assert len(alerts) == 1 and alerts[0]["pod_uid"] == target["pod_uid"]
        assert alerts[0]["consecutive_windows"] >= report["config"]["confirm_windows"]
        assert alerts[0]["threshold_score"] > 1
    else:
        assert not alerts
    results[phase] = {"sequence": report["window_sequence"], "state": comparison["state"], "reference": comparison["reference_median"], "reynolds_average": comparison["reynolds_average"], "threshold": comparison["deviation_threshold"], "values": comparison["values"]}

assert results["normal"]["sequence"] < results["anomaly"]["sequence"] < results["recovery"]["sequence"]
summaries = [read(p.name) for p in root.glob("*-summary.json")]
assert len(summaries) == 2
for s in summaries:
    assert s["planned"] == s["successful"] == s["completed"]
    assert s["errors"] == s["dropped"] == 0
assert sum(s["successful"] for s in summaries) == 7400
health = read("final-pods.json")["health"]
assert all(value == 0 for key, value in health.items() if key != "unattributed_events"), health
output = {"verified": True, "target": target, "http_successful": 7400, "phases": results, "health": health}
(root / "verification.json").write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps(output, indent=2, ensure_ascii=False))
