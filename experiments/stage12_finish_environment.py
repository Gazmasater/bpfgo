"""Final ownership-checked cleanup and comparison with the untouched original lab."""
import datetime,json,subprocess
from pathlib import Path
from stage12_summarize import ROOT,BASE
from stage12_status import cleanup_complete
CONFIG=str(ROOT.parent/'kind-go-lab/.kube/config-linux');NS='bpfgo-stage12'

def command(*args):
    value=subprocess.run(list(args),capture_output=True,text=True,timeout=60)
    if value.returncode:raise RuntimeError(str(args[:4])+': '+value.stderr[-1500:])
    return value.stdout
def kube(*args):return command('kubectl','--kubeconfig',CONFIG,*args)
def specs(value):return {p['kind']+'/'+p['metadata']['name']:p['spec'] for p in value['items']}

def main():
    assert (BASE/'offline-analysis-complete.json').exists()
    assert read_json(BASE/'analysis/integrity.json')['passed']
    assert (BASE/'stop-windows-monitor').exists()
    assert all(cleanup_complete(p.parent) for p in BASE.glob('*/assignment.json'))
    folder=BASE/'final-environment';folder.mkdir()
    def save(name,value):(folder/name).write_text(json.dumps(value,indent=2)+'\n')
    original=read_json(BASE/'inventory.json')
    before=json.loads(original['lab']['stdout'])
    current=json.loads(kube('-n','go-lab','get','deployment,statefulset,daemonset,service','-o','json'))
    save('original-lab-current.json',current)
    unchanged=specs(before)==specs(current)
    save('original-lab-spec-comparison.json',dict(unchanged=unchanged,
        changed=[key for key in set(specs(before))|set(specs(current)) if specs(before).get(key)!=specs(current).get(key)]))
    # Do not revert an external/user change; preserve it and report any difference.
    owned=command('docker','ps','-a','--filter','label=stage12-owner='+BASE.name,'--format','{{json .}}')
    containers=[json.loads(line) for line in owned.splitlines() if line.strip()]
    save('owned-containers.json',containers);assert not containers,'Owned containers remain; inspect before removal'
    units=json.loads(command('systemctl','list-units','--all','--output=json','--no-pager'))
    prefix='s12-'+BASE.name[-6:]+'-'
    owned_units=[u for u in units if u['unit'].startswith(prefix)]
    save('owned-units.json',owned_units)
    assert not [u for u in owned_units if u['active'] not in ('inactive','failed')],'Native workload still active'
    namespace=json.loads(kube('get','namespace',NS,'-o','json'))
    assert namespace['metadata']['labels']['stage12-owner']==BASE.name
    resources=json.loads(kube('-n',NS,'get','pods,services,deployments,statefulsets,daemonsets,replicasets,jobs,cronjobs,persistentvolumeclaims,secrets,configmaps,serviceaccounts,roles,rolebindings,networkpolicies','-o','json'))
    save('namespace-before-deletion.json',namespace);save('namespace-resources-before-deletion.json',resources)
    automatic={('ConfigMap','kube-root-ca.crt'),('ServiceAccount','default')}
    unexpected=[(r['kind'],r['metadata']['name']) for r in resources['items'] if (r['kind'],r['metadata']['name']) not in automatic]
    assert not unexpected,'Namespace is not empty except automatic objects; preserve and inspect: '+str(unexpected)
    deletion=kube('delete','namespace',NS,'--wait=true','--timeout=45s')
    save('namespace-deletion.json',dict(output=deletion))
    after=json.loads(kube('get','pods','-A','-o','json'));save('all-pods-after.json',after)
    nodes=json.loads(kube('get','nodes','-o','json'));save('nodes-after.json',nodes)
    node_health=[dict(name=n['metadata']['name'],conditions=n['status'].get('conditions',[])) for n in nodes['items']]
    node_ready=bool(node_health) and all(any(c['type']=='Ready' and c['status']=='True' for c in n['conditions']) for n in node_health)
    control_health=[dict(name=p['metadata']['name'],phase=p['status'].get('phase'),
        containers=[dict(name=c['name'],ready=c.get('ready'),restarts=c.get('restartCount'),state=c.get('state')) for c in p['status'].get('containerStatuses',[])])
        for p in after['items'] if p['metadata']['namespace']=='kube-system']
    volumes=command('docker','volume','ls','--filter','label=stage12-owner='+BASE.name,'-q').splitlines()
    volume_details=json.loads(command('docker','volume','inspect',*volumes)) if volumes else []
    save('retained-owned-volumes.json',volume_details)
    node=json.loads(command('docker','inspect','go-lab-control-plane'))[0]
    original_node=json.loads(original['node']['stdout'])[0]
    save('node-identity.json',dict(same_container=node['Id']==original_node['Id'],original_id=original_node['Id'],current_id=node['Id']))
    lab_pods=[p for p in after['items'] if p['metadata']['namespace']=='go-lab']
    health=[dict(name=p['metadata']['name'],uid=p['metadata']['uid'],phase=p['status'].get('phase'),
        containers=[dict(name=c['name'],ready=c.get('ready'),restarts=c.get('restartCount'),state=c.get('state')) for c in p['status'].get('containerStatuses',[])]) for p in lab_pods]
    smoke=[]
    for pod in lab_pods:
        name=pod['metadata']['name'];ip=pod['status'].get('podIP')
        if not ip:continue
        if name.startswith('api-'):
            try:
                body=command('docker','exec','go-lab-control-plane','curl','-fsS','--max-time','5',f'http://{ip}:8080/api/items/1')
                item=json.loads(body)
                smoke.append(dict(pod=name,kind='api_read',ok=item.get('id')==1 and item.get('instance')==name,body=item))
            except Exception as error:smoke.append(dict(pod=name,kind='api_read',ok=False,error=repr(error)))
        if name.startswith('bpfgo-'):
            ports=[port['containerPort'] for container in pod['spec']['containers'] for port in container.get('ports',[]) if port.get('name')=='metrics']
            try:
                assert len(ports)==1,'Expected one explicitly declared metrics port'
                body=command('docker','exec','go-lab-control-plane','curl','-fsS','--max-time','5',f'http://{ip}:{ports[0]}/metrics')
                (folder/(name+'-metrics.prom')).write_text(body)
                smoke.append(dict(pod=name,kind='monitor_metrics',ok='bpfgo_' in body,bytes=len(body)))
            except Exception as error:smoke.append(dict(pod=name,kind='monitor_metrics',ok=False,error=repr(error)))
    original_pods=json.loads(original['pods']['stdout'])['items']
    expected_checks={kind:sum(p['metadata']['namespace']=='go-lab' and p['metadata']['name'].startswith(prefix) for p in original_pods)
        for kind,prefix in (('api_read','api-'),('monitor_metrics','bpfgo-'))}
    observed_checks={kind:sum(v['kind']==kind for v in smoke) for kind in expected_checks}
    lab_ready=bool(health) and all(p['phase']=='Running' and bool(p['containers']) and all(c['ready'] for c in p['containers']) for p in health)
    smoke_pass=expected_checks==observed_checks and bool(smoke) and all(v['ok'] for v in smoke) and lab_ready
    save('original-lab-smoke.json',dict(checks=smoke,expected_checks=expected_checks,observed_checks=observed_checks,all_original_lab_pods_ready=lab_ready,
        limitation='One read request per API plus a monitor metrics scrape verifies basic availability only, not the Stage9 full benchmark or measurement accuracy. No configuration or database mutation is requested.'))
    report=dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),stage12_active_workloads=0,
        stage12_namespace_deleted=True,original_lab_specs_unchanged=unchanged,same_kind_node_container=node['Id']==original_node['Id'],
        original_lab_pods=health,retained_data_volumes=volumes,
        original_lab_smoke_checks=smoke,original_lab_smoke_pass=smoke_pass,
        node_health=node_health,all_nodes_ready=node_ready,control_plane_pods=control_health,
        retained_native_data='/var/lib/bpfgo-stage12/runtime/postgres-rootfs/stage12',
        retained_builds='Stage12 images/binaries and raw database data are preserved as research artifacts; they are not running workloads.',
        scope='No restart, patch, scale, cache drop, swap change or network flush was applied to the original go-lab, kindnet, etcd or unrelated services.')
    save('summary.json',report);print(json.dumps(report),flush=True)

def read_json(path):return json.loads(path.read_text(encoding='utf-8-sig'))
if __name__=='__main__':main()
