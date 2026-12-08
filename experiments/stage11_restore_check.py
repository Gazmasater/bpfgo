"""Read-only verification of the restored lab after Stage 11."""
import argparse,json,datetime as dt
from pathlib import Path
from overload_live import ROOT,NODE,command,save

def verify(base):
    original=json.loads((base/'original.json').read_text());config=str(ROOT.parent/'kind-go-lab/.kube/config-linux')
    def kube(*args):return json.loads(command('kubectl','--kubeconfig',config,'-n','go-lab',*args,'-o','json'))
    api=kube('get','deployment','api');pg=kube('get','statefulset','postgres');monitor=kube('get','daemonset','bpfgo')
    dns=json.loads(command('kubectl','--kubeconfig',config,'-n','kube-system','get','deployment','coredns','-o','json'))
    pods=kube('get','pods');drivers=kube('get','pods','-l','app=bpfgo-load')
    checks=dict(api_template=api['spec']['template']==original['api']['template'],
        api_replicas=api['spec']['replicas']==original['api']['replicas'],api_ready=api['status'].get('readyReplicas')==original['api']['replicas'],
        postgres_template=pg['spec']['template']==original['postgres'],postgres_ready=pg['status'].get('readyReplicas')==1,
        monitor_template=monitor['spec']['template']==original['monitor'],monitor_ready=monitor['status'].get('numberReady')==monitor['status'].get('desiredNumberScheduled'),
        dns_replicas=dns['spec']['replicas']==original['dns_replicas'],no_load_pods=not drivers['items'])
    sql="SELECT json_build_object('functions',(SELECT count(*) FROM pg_proc WHERE proname='bpfgo_stage10_item'),'extensions',(SELECT count(*) FROM pg_extension WHERE extname='pg_stat_statements'))"
    db=json.loads(command('kubectl','--kubeconfig',config,'-n','go-lab','exec','postgres-0','--','psql','-U','lab','-d','lab','-At','-c',sql))
    checks['owned_database_objects_removed']=db==dict(functions=0,extensions=0)
    leases=[]
    for p in base.glob('run-*/action-*.json'):
        s=json.loads(p.read_text());leases.append(dict(file=p.relative_to(base).as_posix(),restored=s['restored'],phase=s['phase'],error=s.get('error')))
    checks['all_recorded_leases_restored']=all(s['restored'] and s['phase']=='restored' and not s['error'] for s in leases)
    processes=command('docker','exec',NODE,'ps','-eo','args=')
    prefix='/run/bpfgo-faults/'+base.name+'/'
    checks['no_owned_guard_or_driver']=not any(prefix in line and ('faultguard' in line or 'stage11load' in line) for line in processes.splitlines())
    body=command('curl','-fsS','--max-time','10','http://127.0.0.1:18080/api/items/1')
    checks['api_smoke']=json.loads(body).get('id')==1
    result=dict(ok=all(checks.values()),utc=dt.datetime.now(dt.timezone.utc).isoformat(),checks=checks,leases=len(leases),database=db)
    save(base/'restoration-verified.json',result);save(base/'restored-state.json',dict(api=api,postgres=pg,monitor=monitor,dns=dns,pods=pods,leases=leases))
    print(json.dumps(result),flush=True)
    if not result['ok']:raise RuntimeError('restoration mismatch')
if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('base',type=Path);args=parser.parse_args();verify(args.base.resolve())
