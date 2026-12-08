#!/usr/bin/env python3
"""Run the scoped, predeclared kind experiment from Linux/WSL; always restore.

Run from the repository root after building both stage4 images and the two
Linux helper binaries. No shell is used for subprocess commands.
"""
import argparse
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
NODE = "go-lab-control-plane"


def command(*args, timeout=30, input=None):
    p = subprocess.run([str(x) for x in args], input=input, text=True,
                       capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError(f"{args[:5]}: {p.stderr.strip()} {p.stdout.strip()}")
    return p.stdout


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


class Experiment:
    def __init__(self, kubeconfig):
        self.kubeconfig = kubeconfig
        self.plan = json.loads((ROOT / "deploy/fault-experiment.json").read_text())
        self.run_id = dt.datetime.now(dt.timezone.utc).strftime("faults-%Y%m%d-%H%M%S")
        self.output = ROOT / "results" / self.run_id
        self.output.mkdir(parents=True)
        self.remote = f"/run/bpfgo-faults/{self.run_id}"
        self.leases = []
        self.started = time.monotonic()
        self.last = None
        self.records = []
        self.trials = []
        self.load_started = False
        self.template = self.config_data = None
        save(self.output / "plan.json", self.plan)
        self.event("start", plan_sha256=hashlib.sha256((self.output / "plan.json").read_bytes()).hexdigest())
        print(self.output, flush=True)

    def kube(self, *args, **kw):
        return command("kubectl", "--kubeconfig", self.kubeconfig, "-n", "go-lab", *args, **kw)

    def node(self, *args, **kw):
        return command("docker", "exec", NODE, *args, **kw)

    def event(self, kind, **data):
        row = dict(event=kind, elapsed=time.monotonic()-self.started,
                   utc=dt.datetime.now(dt.timezone.utc).isoformat(), **data)
        with (self.output / "events.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        print(json.dumps(row), flush=True)
        return row

    def snapshot(self, endpoint):
        return self.kube("get", "--raw", f"/api/v1/namespaces/go-lab/services/bpfgo:9464/proxy/{endpoint}")

    def configure(self, template, data):
        self.kube("patch", "deployment", "api", "--type=json", "-p",
                  json.dumps([dict(op="replace", path="/spec/template", value=template)]))
        self.kube("rollout", "status", "deployment/api", "--timeout=150s", timeout=160)
        self.kube("patch", "configmap", "bpfgo-groups", "--type=json", "-p",
                  json.dumps([dict(op="replace", path="/data", value=data)]))
        self.kube("rollout", "restart", "daemonset/bpfgo")
        self.kube("rollout", "status", "daemonset/bpfgo", "--timeout=120s", timeout=130)

    def setup(self):
        deployment = json.loads(self.kube("get", "deployment", "api", "-o", "json"))
        if deployment["spec"]["replicas"] != 3:
            raise RuntimeError("experiment requires exactly 3 replicas")
        self.template = deployment["spec"]["template"]
        self.config_data = json.loads(self.kube("get", "configmap", "bpfgo-groups", "-o", "json"))["data"]
        save(self.output / "original-template.json", self.template)
        save(self.output / "original-config-data.json", self.config_data)
        template = copy.deepcopy(self.template)
        container = next(c for c in template["spec"]["containers"] if c["name"] == "api")
        container["image"] = "go-lab:stage4"
        container["env"] = [e for e in container.get("env", []) if e["name"] not in ("DB_MAX_OPEN_CONNS", "DB_MAX_IDLE_CONNS")]
        container["env"] += [dict(name="DB_MAX_OPEN_CONNS", value="16"), dict(name="DB_MAX_IDLE_CONNS", value="0")]
        config = json.loads(self.config_data["groups.json"])
        for key in ("window_seconds", "confirm_windows", "min_samples"):
            config[key] = self.plan[key]
        config["common_limits"] = self.plan["absolute_limits"]
        save(self.output / "detector-config.json", config)
        self.configure(template, {**self.config_data, "groups.json": json.dumps(config)})
        pods = json.loads(self.kube("get", "pods", "-l", "app=api", "-o", "json"))["items"]
        pods = [p for p in pods if not p["metadata"].get("deletionTimestamp")]
        if len(pods) != 3:
            raise RuntimeError("unstable API inventory")
        sandboxes = json.loads(self.node("crictl", "pods", "--namespace", "go-lab", "--name", "api", "-o", "json"))["items"]
        self.targets = []
        for p in sorted(pods, key=lambda x: x["metadata"]["name"]):
            uid = p["metadata"]["uid"]
            sandbox = next(s for s in sandboxes if s["metadata"]["uid"] == uid and s["state"] == "SANDBOX_READY")
            pid = json.loads(self.node("crictl", "inspectp", sandbox["id"]))["info"]["pid"]
            self.targets.append(dict(pod=p["metadata"]["name"], pod_uid=uid, ip=p["status"]["podIP"],
                                     sandbox_pid=pid, url=f"http://{p['status']['podIP']}:8080/api/items/1"))
        self.postgres = json.loads(self.kube("get", "service", "postgres", "-o", "json"))["spec"]["clusterIP"]
        save(self.output / "targets.json", self.targets)
        self.node("mkdir", "-p", self.remote)
        for name in ("faultguard", "faultload"):
            command("docker", "cp", ROOT / "bin" / ("bpfgo-"+name), f"{NODE}:/usr/local/bin/bpfgo-{name}")
            self.node("chmod", "755", f"/usr/local/bin/bpfgo-{name}")
        # kind's systemd /run mount is visible to exec, not Docker archive/cp.
        command("docker", "exec", "-i", NODE, "tee", self.remote+"/targets.json",
                input=(self.output / "targets.json").read_text())
        # A zero-delay, short-lived lease verifies the complete restoration path.
        probe = self.inject(self.targets[:1], "delay", "preflight", delay_ms=0, ttl=2)
        time.sleep(3)
        self.restore_leases(probe, verify_traffic=False)
        command("docker", "exec", "-d", NODE, "/usr/local/bin/bpfgo-faultload", "-targets", self.remote+"/targets.json",
                "-output", self.remote+"/requests.jsonl", "-rps", self.plan["rps_per_pod"], "-duration", "20m")
        self.load_started = True
        self.event("load_started", targets=self.targets)
        deadline = time.monotonic()+60
        while time.monotonic() < deadline:
            report = json.loads(self.snapshot("groups"))
            if report["window_sequence"] > 0 and report.get("groups"):
                self.last = report["window_sequence"]
                return
            time.sleep(1)
        raise RuntimeError("detector did not start")

    def lease_state(self, path):
        return json.loads(self.node("cat", path))

    def inject(self, targets, mode, name, delay_ms=None, ttl=None):
        leases = []
        for t in targets:
            path = f"{self.remote}/{name}-{t['pod_uid']}.json"
            self.leases.append(path)
            leases.append(path)
            command("docker", "exec", "-d", NODE, "/usr/local/bin/bpfgo-faultguard",
                    "-sandbox-pid", t["sandbox_pid"], "-pod-uid", t["pod_uid"], "-pod-ip", t["ip"],
                    "-postgres-ip", self.postgres, "-mode", mode,
                    "-delay", f"{self.plan['delay_ms'] if delay_ms is None else delay_ms}ms",
                    "-ttl", f"{ttl or self.plan['lease_seconds']}s", "-state", path)
            deadline = time.monotonic()+10
            while time.monotonic() < deadline:
                try:
                    state = self.lease_state(path)
                except RuntimeError:
                    time.sleep(.2)
                    continue
                if state["phase"] == "applied":
                    break
                if state["phase"] == "error":
                    raise RuntimeError(str(state))
                time.sleep(.2)
            else:
                raise RuntimeError("fault lease failed to apply: "+path)
        return leases

    def restore_leases(self, leases, verify_traffic=True):
        for path in leases:
            state = self.lease_state(path)
            if state["phase"] == "applied":
                self.node("/usr/local/bin/bpfgo-faultguard", "-stop", path)
            deadline = time.monotonic()+10
            while time.monotonic() < deadline:
                state = self.lease_state(path)
                if state["phase"] in ("restored", "error"):
                    break
                time.sleep(.2)
            save(self.output / Path(path).name, state)
            if not state["restored"] or state.get("error"):
                raise RuntimeError("restoration failed: "+str(state))
            if verify_traffic:
                child = next(q for q in state["qdisc_fault_stats"] if q["handle"] == "4b10:")
                if state["mode"] == "loss":
                    matched = child.get("drops", 0)
                else:
                    matched = child.get("packets", 0)
                if matched <= 0:
                    raise RuntimeError("injection did not match traffic: "+str(child))
            self.leases.remove(path)

    def collect(self, phase, trial, windows, score_offsets, affected=(), common=False, leases=()):
        base = self.last
        deadline = time.monotonic()+(self.plan["window_seconds"]+5)*windows+30
        while self.last < base+windows:
            if time.monotonic() > deadline:
                raise RuntimeError("detector window timeout")
            report = json.loads(self.snapshot("groups"))
            seq = report["window_sequence"]
            if seq == self.last:
                time.sleep(1)
                continue
            if seq != self.last+1:
                raise RuntimeError(f"window reset/gap: {self.last} -> {seq}")
            for path in leases:
                if self.lease_state(path)["phase"] != "applied":
                    raise RuntimeError("fault expired before measurement ended")
            self.last = seq
            offset = seq-base
            row = dict(phase=phase, trial=trial, offset=offset, scored=offset in score_offsets,
                       affected=list(affected), common_expected=common,
                       elapsed=time.monotonic()-self.started, report=report)
            self.records.append(row)
            with (self.output / "windows.jsonl").open("a") as f:
                f.write(json.dumps(row)+"\n")
            from analyze_faults import prediction
            pred = prediction(report)
            self.event("window", phase=phase, trial=trial, sequence=seq, offset=offset,
                       scored=row["scored"], affected=sorted(pred["affected"]), common=pred["common"], covered=pred["covered"])

    def run(self):
        self.setup()
        self.collect("normal", "initial", self.plan["normal_windows"], self.plan["normal_score_offsets"])
        for scenario in ("delay_one", "errors_one", "all_delay"):
            for i in range(self.plan["repetitions"]):
                name = f"{scenario}-{i+1}"
                targets = self.targets if scenario == "all_delay" else [self.targets[i]]
                leases = self.inject(targets, "loss" if scenario == "errors_one" else "delay", name)
                affected = [t["pod_uid"] for t in targets]
                start = self.event("fault_applied", trial=name, affected=affected, leases=leases)
                self.trials.append(dict(name=name, scenario=scenario, affected=affected, start=start["elapsed"]))
                save(self.output / "trials.json", self.trials)
                self.collect("fault", name, self.plan["fault_windows"], self.plan["fault_score_offsets"],
                             affected, scenario == "all_delay", leases)
                self.restore_leases(leases)
                self.trials[-1]["end"] = self.event("fault_restored", trial=name)["elapsed"]
                save(self.output / "trials.json", self.trials)
                self.collect("recovery", name, self.plan["recovery_windows"], self.plan["recovery_score_offsets"])
        for endpoint in ("pods", "groups", "metrics"):
            (self.output / ("final-"+endpoint+(".prom" if endpoint == "metrics" else ".json"))).write_text(self.snapshot(endpoint))
        self.event("measurement_complete")

    def cleanup(self):
        errors = []
        for path in self.leases[:]:
            try:
                self.restore_leases([path], verify_traffic=False)
            except Exception as e:
                errors.append(str(e))
        if self.load_started:
            try:
                self.node("/usr/local/bin/bpfgo-faultload", "-stop", self.remote+"/requests.jsonl")
                time.sleep(4)
                (self.output / "requests.jsonl").write_text(self.node("cat", self.remote+"/requests.jsonl"))
            except Exception as e:
                errors.append(str(e))
        if self.template is not None and self.config_data is not None:
            try:
                self.configure(self.template, self.config_data)
                restored = json.loads(self.kube("get", "deployment", "api", "-o", "json"))["spec"]["template"]
                if restored != self.template:
                    raise RuntimeError("API template differs after restoration")
                save(self.output / "restored-pods.json", json.loads(self.kube("get", "pods", "-o", "json")))
            except Exception as e:
                errors.append(str(e))
        self.event("cleanup", errors=errors)
        save(self.output / "cleanup.json", dict(ok=not errors, errors=errors))
        if errors:
            raise RuntimeError("cleanup needs attention: "+str(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubeconfig", default=str(ROOT.parent / "kind-go-lab/.kube/config-linux"))
    parser.add_argument("--restore-only", type=Path, help="restore a saved run after an interrupted controller")
    args = parser.parse_args()
    if args.restore_only:
        directory = args.restore_only.resolve()
        if directory.parent != (ROOT/"results").resolve() or not directory.name.startswith("faults-"):
            parser.error("restore directory must be this repository's results/faults-* directory")
        exp = Experiment.__new__(Experiment)
        exp.kubeconfig, exp.output, exp.run_id = args.kubeconfig, directory, directory.name
        exp.remote, exp.started = "/run/bpfgo-faults/"+directory.name, time.monotonic()
        exp.template = json.loads((directory/"original-template.json").read_text())
        exp.config_data = json.loads((directory/"original-config-data.json").read_text())
        exp.leases = []
        for path in exp.node("find", exp.remote, "-maxdepth", "1", "-type", "f", "-name", "*.json").splitlines():
            state = json.loads(exp.node("cat", path))
            if isinstance(state, dict) and "guard_pid" in state and not state.get("restored"):
                exp.leases.append(path)
        exp.load_started = subprocess.run(["docker", "exec", NODE, "test", "-f", exp.remote+"/requests.jsonl.pid"]).returncode == 0
        exp.cleanup()
        return
    exp = Experiment(args.kubeconfig)
    def interrupted(*_):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupted)
    try:
        exp.run()
    except BaseException as e:
        exp.event("aborted", error=repr(e))
        raise
    finally:
        exp.cleanup()
    from analyze_faults import analyze
    save(exp.output / "summary.json", analyze(exp.output))
    print("RESULT "+str(exp.output), flush=True)


if __name__ == "__main__":
    main()
