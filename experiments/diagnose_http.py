#!/usr/bin/env python3
"""Repeat the 100-Pod workload with request bodies, absolute time and app logs.

No classifier labels HTTP failures as TCP faults. Logs are saved BEFORE rollout
cleanup; stage5 deleted those Pod logs on restore. Existing leased tc injection
and restoration are reused without changing eBPF.
"""
import json
import argparse
import signal
from live import Live, PLAN, save
from fault_experiment import command, NODE

class Diagnosis(Live):
    def evidence(self, label):
        failures=[]
        for name,args in [
            ('api',('logs','-l','app=api','--all-containers=true','--prefix=true','--tail=-1','--max-log-requests=10')),
            ('postgres',('logs','postgres-0','--timestamps=true','--tail=-1')),
            ('events',('get','events','-o','json')),
            ('pods',('get','pods','-o','json')),
            ('postgres-cpu',('exec','postgres-0','--','cat','/sys/fs/cgroup/cpu.stat')),
            ('postgres-cpu-max',('exec','postgres-0','--','cat','/sys/fs/cgroup/cpu.max')),
        ]:
            try: (self.output/f'{label}-{name}.log').write_text(self.kube(*args,timeout=60))
            except Exception as e: failures.append(str(e))
        for name,path in [('cpu','/proc/pressure/cpu'),('memory','/proc/pressure/memory'),('cgroup','/sys/fs/cgroup/cpu.stat')]:
            try: (self.output/f'{label}-{name}.txt').write_text(self.node('cat',path))
            except Exception as e: failures.append(str(e))
        save(self.output/f'{label}-evidence-errors.json',failures)

    def run(self):
        self.prepare(); self.scale(100)
        self.event('diagnostic_load',purpose='503 reproduction; no analyzer benchmarks during live load')
        self.collect_live('normal','initial',3)
        self.evidence('baseline')
        for scenario in ('delay_one','errors_one','all_delay'):
            selected=self.targets if scenario=='all_delay' else self.targets[:1]
            name='100-'+scenario
            leases=self.inject(selected,'loss' if scenario=='errors_one' else 'delay',name)
            start=self.event('fault_applied',pods=100,trial=name,targets=[p['pod_uid'] for p in selected])['elapsed']
            self.collect_live('fault',name,3,list(range(100)) if scenario=='all_delay' else [0],start,leases)
            self.evidence(scenario)
            self.restore_leases(leases)
            self.event('fault_restored',pods=100,trial=name)
            self.collect_live('recovery',name,2)
        self.stop_load()
        self.evidence('finished')

class PooledControl(Diagnosis):
    def run(self):
        self.prepare()
        template=json.loads(self.kube('get','deployment','api','-o','json'))['spec']['template']
        container=next(c for c in template['spec']['containers'] if c['name']=='api')
        for item in container['env']:
            if item['name']=='DB_MAX_IDLE_CONNS': item['value']='1'
        self.template_patch('deployment','api',template); self.rollout('deployment/api')
        self.scale(100)
        self.event('diagnostic_load',purpose='no-fault control: DB_MAX_IDLE_CONNS=1, all other workload settings unchanged')
        self.collect_live('normal','pooled-control',3)
        self.stop_load(); self.evidence('finished')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pooled-control',action='store_true')
    args=parser.parse_args()
    run=PooledControl() if args.pooled_control else Diagnosis()
    def interrupt(*_): raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM,interrupt)
    try: run.run()
    except BaseException as e: run.event('aborted',error=repr(e)); raise
    finally:
        run.evidence('before-cleanup')
        run.cleanup_live()
    print('RESULT '+str(run.output),flush=True)
