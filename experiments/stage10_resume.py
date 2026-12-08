"""Resume an execution-aborted series without changing its frozen protocol.

Only unfinished cases are retried. Completed cases, order, model, scoring and
raw artifacts are immutable. Requires successful restoration before resuming.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import signal
import sys
import time

from stage10 import ResponseExperiment, ROOT, PLAN7, command, digest, save, now
from stage10_analysis import read, rows, calibrate


def inspect(base):
    base = base.resolve()
    if base.parent != (ROOT/'experiments/results').resolve():
        raise ValueError('expected a direct experiment results directory')
    provenance = read(base/'provenance.json')
    if digest(base/'stage10-plan.json') != provenance['plan_sha256']:
        raise ValueError('plan was changed')
    for path, expected in provenance['source_sha256'].items():
        local = ROOT/path
        if path.startswith('kind-go-lab/'):
            local = ROOT.parent/'kind-go-lab/cmd/lab'/Path(path).name
        if digest(base/'source'/path) != expected or digest(local) != expected:
            raise ValueError('frozen source differs: '+path)
    scoring = read(base/'scoring-freeze.json')
    for path, expected in scoring['source_sha256'].items():
        if digest(base/'scoring-source'/path) != expected or digest(ROOT/path) != expected:
            raise ValueError('frozen scoring differs: '+path)
    if digest(ROOT/'bin/bpfgo-faultload') != provenance['driver_sha256']:
        raise ValueError('stage9 driver differs')
    completed = read(base/'completed.json')
    order = read(base/'order.json')
    if completed != [f'run-{i:03d}' for i in range(len(completed))]:
        raise ValueError('completed cases are not a contiguous prefix')
    if len(completed) >= len(order):
        raise ValueError('series is already complete')
    latest = scoring['t']
    for i, name in enumerate(completed):
        case = base/name
        assignment = read(case/'assignment.json')
        expected = dict(zip(('split','scenario','repeat','amplitudes'), order[i]))
        if assignment != expected:
            raise ValueError('case assignment differs: '+name)
        for file, expected_hash in read(case/'manifest.json').items():
            if digest(case/file) != expected_hash:
                raise ValueError('completed case was changed: '+name+'/'+file)
        latest = max(latest, rows(case/'measurements.jsonl')[-1]['t'])
    model = None
    if (base/'frozen-model.json').exists():
        freeze = read(base/'model-freeze.json')
        if digest(base/'frozen-model.json') != freeze['sha256']:
            raise ValueError('model was changed')
        model = read(base/'frozen-model.json')
        if model != calibrate(base):
            raise ValueError('calibration replay differs')
        latest = max(latest, freeze['t'])
    if time.monotonic() <= latest:
        raise ValueError('monotonic epoch changed; a new independent series is required')
    next_name = f'run-{len(completed):03d}'
    unfinished = [p for p in base.glob('run-*') if p.name not in completed]
    if any(p.name != next_name for p in unfinished):
        raise ValueError('unexpected unfinished cases')
    return dict(base=base, provenance=provenance, plan=read(base/'stage10-plan.json'),
                order=order, completed=completed, model=model, unfinished=unfinished)


def resume(state):
    base = state['base']
    # Never run two orchestrators, and never rely on a stale cleanup marker.
    for proc in Path('/proc').glob('[0-9]*/cmdline'):
        if proc.parent.name == str(os.getpid()):
            continue
        try:
            args = proc.read_bytes().split(b'\0')
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        if args and Path(os.fsdecode(args[0])).name.startswith('python') and any(
            Path(os.fsdecode(a)).name in ('stage10.py','stage10_resume.py') for a in args[1:] if a
        ):
            raise RuntimeError('another stage10 orchestrator is running')
    for file, created in (('cleanup.json',None),('function-cleanup.json','function-created.json'),
                          ('extension-cleanup.json','extension-created.json')):
        if created is not None and not (base/created).exists():
            continue
        if not (base/file).exists() or not read(base/file)['ok']:
            raise RuntimeError('successful --restore-only is required first')
    run = ResponseExperiment.__new__(ResponseExperiment)
    run.base = run.output = base
    run.remote_base = run.remote = '/run/bpfgo-faults/'+base.name
    run.kubeconfig = str(ROOT.parent/'kind-go-lab/.kube/config-linux')
    run.original = read(base/'original.json')
    run.started = time.monotonic()
    run.leases = []; run.driver_pods = []; run.node_driver = run.load_path = None
    run.stage_plan = state['plan']
    run.experiment_plan = dict(state['plan'], thresholds=PLAN7['thresholds'])
    run.plan = dict(delay_ms=0, lease_seconds=state['plan']['lease_seconds'])
    run.completed = state['completed'][:]; run.model = state['model']
    run.function_created = run.extension_created = False
    actual = dict(
        api=json.loads(run.kube('get','deployment','api','-o','json'))['spec'],
        postgres=json.loads(run.kube('get','statefulset','postgres','-o','json'))['spec']['template'],
        monitor=json.loads(run.kube('get','daemonset','bpfgo','-o','json'))['spec']['template'],
        dns_replicas=json.loads(command('kubectl','--kubeconfig',run.kubeconfig,'-n','kube-system','get','deployment','coredns','-o','json'))['spec']['replicas'])
    if actual != run.original:
        raise RuntimeError('live templates differ from the original restored state')
    for image, expected in state['provenance']['images'].items():
        if command('docker','image','inspect',image,'--format','{{.Id}}').strip() != expected:
            raise RuntimeError('frozen image differs: '+image)
    history = base/'resume-history'/('attempt-'+str(time.monotonic_ns()))
    history.mkdir(parents=True)
    # One filesystem API end-to-end; checked absolute source/destination paths.
    paths = state['unfinished'] + [base/f for f in (
        'cleanup.json','function-cleanup.json','extension-cleanup.json',
        'function-created.json','extension-created.json','preflight.json') if (base/f).exists()]
    for source in paths:
        destination = history/source.name
        if not source.resolve().is_relative_to(base) or not destination.resolve().is_relative_to(base):
            raise RuntimeError('archive path escapes results directory')
        source.rename(destination)
    save(history/'resume.json', dict(utc=now(), t=time.monotonic(), completed=run.completed,
        next_case=f'run-{len(run.completed):03d}', helper_sha256=digest(Path(__file__)),
        policy='Retry execution-aborted cases only; retain every partial attempt; never replace a completed answer.'))
    (history/'stage10_resume.py').write_bytes(Path(__file__).read_bytes())
    original = copy.deepcopy(run.original)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        run.prepare()
        if run.original != original:
            raise RuntimeError('templates changed during resume preparation')
        for number in range(len(run.completed), len(state['order'])):
            split, scenario, repeat, amplitudes = state['order'][number]
            if split == 'test' and run.model is None:
                run.model = calibrate(base)
                save(base/'frozen-model.json', run.model)
                save(base/'model-freeze.json', dict(utc=now(),t=time.monotonic(),
                    sha256=digest(base/'frozen-model.json'),completed=run.completed[:]))
            run.case(number,split,scenario,repeat,amplitudes)
    except BaseException as e:
        run.event('aborted',error=repr(e)); raise
    finally:
        run.cleanup()
    print('STAGE10_RESULT '+str(base),flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--check-only',action='store_true',help='check frozen artifacts without touching the cluster')
    args = parser.parse_args()
    state = inspect(args.directory)
    if args.check_only:
        print(json.dumps(dict(completed=len(state['completed']),remaining=len(state['order'])-len(state['completed']),frozen_model=state['model'] is not None)))
    else:
        resume(state)
