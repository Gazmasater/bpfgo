"""Read actual cgroup settings, binaries, and clock domains from saved measurements."""
import collections,datetime,json,statistics
from pathlib import Path
from stage12_analyze import read,rows,csvsave,utc
from stage12_summarize import BASE
from stage12_status import measurement_complete

def resource_groups(sample):
    grouped=collections.defaultdict(set);api_targets=set();commands=collections.defaultdict(set)
    for p in sample['processes']:
        kind='pg' if p['target']=='postgres' or p['target'].endswith('-pg') else 'api'
        grouped[kind].add(p['cgroup'])
        if kind=='api':api_targets.add(p['target'])
        stat=p['files'].get('stat','')
        if '(' in stat and ')' in stat:commands[p['cgroup']].add(stat.split('(',1)[1].rsplit(')',1)[0])
    return grouped,api_targets,commands

def main():
    settings=[];clocks=[];coverage=[]
    for case in sorted(BASE.iterdir()):
        if not case.is_dir() or not measurement_complete(case) or not (case/'diagnostics.jsonl').exists():continue
        job=read(case/'assignment.json')
        build_path=case/'build.json'
        # Early pilots did not archive per-case build metadata. Preserve that
        # uncertainty; never substitute a later build into historical evidence.
        build=read(build_path) if build_path.exists() else {}
        binaries=build.get('binaries',{})
        first=last=None;main_first=main_last=None;captured=False
        anchor_path=case/'analysis/clock-anchor.json'
        anchor=read(anchor_path)['origin'] if anchor_path.exists() else None
        for sample in rows(case/'diagnostics.jsonl'):
            if first is None:first=sample
            last=sample
            if anchor is not None and 'monotonic' in sample and 0<=sample['monotonic']-anchor<job['duration']:
                if main_first is None:main_first=sample
                main_last=sample
            if captured:continue
            grouped,api_targets,commands=resource_groups(sample)
            if len(api_targets)!=job['pods'] or not grouped['pg']:continue
            for kind,groups in grouped.items():
                for group in sorted(groups):
                    c=sample['cgroups'][group]
                    settings.append(dict(name=case.name,environment=job.get('environment','kubernetes'),role=kind,cgroup=group,
                        process_names=';'.join(sorted(commands[group])),sandbox_only=commands[group]=={'pause'},
                        cpu_max=c.get('cpu.max','').strip(),cpu_weight=c.get('cpu.weight','').strip(),memory_max=c.get('memory.max','').strip(),
                        memory_swap_max=c.get('memory.swap.max','').strip(),pids_max=c.get('pids.max','').strip(),
                        app_sha256=binaries.get('lab'),load_sha256=binaries.get('load'),observer_sha256=binaries.get('probe'),
                        go=build.get('go','').strip() or None,image=build.get('image'),build_metadata_captured=bool(build)))
            captured=True
        coverage.append(dict(name=case.name,resource_settings_captured=captured,expected_api_targets=job['pods'],build_metadata_captured=bool(build)))
        for scope,a,b in (('entire_probe_recording',first,last),('samples_inside_main_load',main_first,main_last)):
            if not a or not b:continue
            elapsed=b['elapsed']-a['elapsed']
            raw=b['monotonic_raw']-a['monotonic_raw'] if 'monotonic_raw' in a else None
            wall=utc(b['utc'])-utc(a['utc'])
            clocks.append(dict(name=case.name,environment=job.get('environment','kubernetes'),scope=scope,
                configured_hold_monotonic_s=job['duration'],go_monotonic_span_s=elapsed,utc_span_s=wall,
                syscall_monotonic_span_s=b.get('monotonic',0)-a.get('monotonic',0) if 'monotonic' in a else None,
                raw_span_s=raw,utc_per_monotonic=wall/elapsed if elapsed>0 else None,
                raw_per_monotonic=raw/elapsed if raw is not None and elapsed>0 else None,
                note='Span between observed probe samples, not interpolation to the exact load boundaries.'))
    out=BASE/'analysis';out.mkdir(exist_ok=True)
    csvsave(out/'observed-resource-limits.csv',settings);csvsave(out/'clock-spans.csv',clocks);csvsave(out/'resource-audit-coverage.csv',coverage)
    (out/'environment-comparison.json').write_text(json.dumps(dict(
        native='Application, PostgreSQL, generator and diagnostic probe run as native Ubuntu-24.04 WSL2 processes in systemd service/scope cgroups, communicating over localhost. PostgreSQL uses chroot with the same Alpine image filesystem. No Docker helper is used for native generation/probing; the unrelated/background Docker/kind environment stays running. Not bare-metal Linux.',
        docker='Docker Desktop containers on kind bridge, direct container IP for PostgreSQL, Docker volumes.',
        kubernetes='kind on Docker Desktop, PostgreSQL Service DNS and ClusterIP, containerd, emptyDir; readiness/liveness/startup probes.',
        preserved='Same Go application binary, original load binary, PostgreSQL image content, schema/query, pool 4/4, API CPU/memory, PG CPU/memory by assignment.',
        unmatched='CPU weight/shares, network path, storage path, namespace/scheduler/process supervisor, probes, startup timing, generator/observer execution and stdout transport, shared host state and measurement attribution scope. Matching hard quotas is not equivalent to matching CPU scheduling shares.',
        resource_limits='Observed leaf cgroup limits in CSV. Kubernetes sandbox pause cgroups are included and explicitly flagged; they do not represent additional application instances. Coverage is checked by distinct API targets, not by cgroup count. Per-API limits are fixed; total API entitlement grows with Pod count. No dedicated CPU cores.',
        timing='Hold durations follow CLOCK_MONOTONIC, as the unchanged Go generator does. Independent UTC/RAW observations are retained; clock adjustments were not made.',
        collector='Original eBPF collector stays scoped to go-lab. Stage12 uses separate diagnostics in bpfgo-stage12, so this is not an exact measurement-overhead replay of Stage11.',
        counts=dict(resource_rows=len(settings),clock_spans=len(clocks)),
        uncaptured_cases=[r['name'] for r in coverage if not r['resource_settings_captured']],
        missing_per_case_build_metadata=[r['name'] for r in coverage if not r['build_metadata_captured']],
        build_metadata_limit='Early pilots without build.json retain unknown per-case binary/version metadata. Later builds are not substituted. Actual cgroup settings remain independently observed.'),indent=2)+'\n')
    print(json.dumps(dict(resource_rows=len(settings),clock_spans=len(clocks),uncaptured_cases=[r['name'] for r in coverage if not r['resource_settings_captured']],missing_build_metadata=[r['name'] for r in coverage if not r['build_metadata_captured']])))

if __name__=='__main__':main()
