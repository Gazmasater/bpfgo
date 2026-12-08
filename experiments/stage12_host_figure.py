"""Static event figure; measured scopes remain separate and missing values stay gaps."""
import csv,datetime,json,math
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from stage12_summarize import BASE

def dt(value):return datetime.datetime.fromisoformat(value.replace('Z','+00:00'))
def number(value):
    try:return float(value)
    except (ValueError,TypeError):return math.nan
def series(rows,key):
    x=[];y=[];previous=None
    for row in rows:
        t=dt(row['utc'])
        if previous is not None and (t-previous).total_seconds()>35:x.append(t);y.append(math.nan)
        x.append(t);y.append(number(row.get(key)));previous=t
    return x,y

def refault_figure():
    with (BASE/'analysis/kindnet-refault-intervals.csv').open() as source:
        mapping=next(csv.DictReader(source))
    target=mapping['cgroup'];device=mapping['device'];page_size=int(mapping['verified_page_size'])
    selected=[];host=[]
    with (BASE/'analysis/cgroup-scope.csv').open() as source:
        for row in csv.DictReader(source):
            if row['path']=='/':host.append(row)
            if row['path']==target and row.get('memory_stat_workingset_refault_file_delta','')!='':selected.append(row)
    if not selected:
        raise RuntimeError('No continuous refault counters available; do not invent a figure')
    reads={}
    with (BASE/'analysis/cgroup-block-io.csv').open() as source:
        for row in csv.DictReader(source):
            if row['path']==target and row['device']==device:reads[row['utc']]=row
    for row in selected:
        elapsed=number(row['interval_s'])
        row['refault_mib_s']=number(row['memory_stat_workingset_refault_file_delta'])*page_size/1048576/elapsed if elapsed>0 else math.nan
        row['guest_read_mib_s']=number(reads.get(row['utc'],{}).get('rbytes_delta'))/1048576/elapsed if elapsed>0 else math.nan
        row['memory_current_mib']=number(row['memory_current'])/1048576
        row['memory_max_mib']=number(row['memory_max'])/1048576
    start=dt(selected[0]['utc']);end=dt(selected[-1]['utc'])
    host=[r for r in host if start<=dt(r['utc'])<=end]
    fig,axes=plt.subplots(4,1,figsize=(12,10),sharex=True)
    axes[0].plot(*series(selected,'memory_current_mib'),label='memory.current',lw=.9)
    axes[0].plot(*series(selected,'memory_max_mib'),label='memory.max',ls='--',c='black',lw=.9)
    for ax,rows in ((axes[1],selected),(axes[3],host)):
        for key,color,label in [('memory_some_avg10','#0072b2','Memory PSI'),('io_some_avg10','#d55e00','IO PSI')]:
            ax.plot(*series(rows,key),color=color,label=label,lw=.9)
        ax.set_ylim(0,105)
    axes[2].plot(*series(selected,'guest_read_mib_s'),label='Чтение гостевого устройства '+device,c='#009e73',lw=1)
    axes[2].plot(*series(selected,'refault_mib_s'),label='Refault страниц × '+str(page_size)+' байт',c='#cc79a7',ls='--',lw=.9)
    for ax,label in zip(axes,('kindnet: память, MiB','kindnet: PSI avg10, %','kindnet: MiB/с','WSL: PSI avg10, %')):
        ax.set_ylabel(label);ax.grid(alpha=.2);ax.legend(loc='upper left',fontsize=8,ncol=2)
    intervals=[]
    for name,label in (
        ('post-maintenance-docker-default-1800','Docker 0,25 CPU'),
        ('post-maintenance-kubernetes-default-1800','K8s 0,25 CPU'),
        ('renewal-kubernetes-cpu1-1800','K8s 1 CPU'),
        ('io-docker-no-helper-log-1800','Docker: log=none'),
    ):
        case=BASE/name
        source=case/'driver-state.json'
        if source.exists():state=json.loads(source.read_text())[0]['State']
        else:
            source=case/'salvage-assessment.json'
            if not source.exists():continue
            state=json.loads(source.read_text())['driver_state']
        begin,finish=dt(state['StartedAt']),dt(state['FinishedAt'])
        if finish<start or begin>end:continue
        intervals.append(dict(name=name,label=label,start_utc=state['StartedAt'],end_utc=state['FinishedAt'],source=source.relative_to(BASE).as_posix()))
        left,right=max(start,begin),min(end,finish)
        for ax in axes:ax.axvspan(left,right,color='#888888',alpha=.1)
        axes[0].text(left+(right-left)/2,1.02,label,transform=axes[0].get_xaxis_transform(),ha='center',fontsize=7)
    axes[2].set_ylim(bottom=0);axes[-1].set_xlim(start,end)
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter('%H:%M',tz=datetime.timezone.utc))
    axes[-1].set_xlabel('6 декабря 2026, UTC; только новый сегмент с memory.stat и io.stat')
    fig.suptitle('Повторная загрузка файловых страниц в одном контейнере kindnet\nСерый фон — основные нагрузки; промежутки включают подготовку, очистку и офлайн-разбор\nГостевые чтения не равны обязательно физическим чтениям SSD; вклад в HTTP не изолирован',fontsize=11)
    fig.tight_layout();folder=BASE/'analysis/figures'
    for ext in ('png','svg'):fig.savefig(folder/('kindnet-file-refaults.'+ext),dpi=160,bbox_inches='tight')
    plt.close(fig)
    (BASE/'analysis/kindnet-figure-method.json').write_text(json.dumps(dict(
        cgroup=target,guest_device=device,verified_page_size=page_size,samples=len(selected),
        first_utc=selected[0]['utc'],last_utc=selected[-1]['utc'],
        main_intervals=intervals,
        units='Counter delta divided by observed MONOTONIC interval. File refault pages multiplied by verified Linux PAGE_SIZE. MiB=1048576 bytes. No parent/child or device summation.',
        limitations='Only one unchanged container identity and one guest device. Original continuous segment did not record memory.stat/io.stat. Counter reads are not atomic; first/reset/missing deltas stay unknown. Gaps >35s are drawn as gaps. Correlation is not an isolated intervention on the kindnet limit.'),indent=2)+'\n')
    print(folder/'kindnet-file-refaults.png')

def main():
    start=dt('2026-12-06T02:30:00Z');end=dt('2026-12-06T03:32:00Z')
    selected={'host':[],'kindnet_pod':[],'etcd_container':[]}
    with (BASE/'analysis/cgroup-scope.csv').open() as f:
        for row in csv.DictReader(f):
            if not start<=dt(row['utc'])<=end:continue
            path=row['path']
            if path=='/':selected['host'].append(row)
            elif 'pod01ca9129_e177_4a61_819f_c1368b38b611.slice' in path and path.endswith('.slice'):selected['kindnet_pod'].append(row)
            elif path.endswith('cri-containerd-ce9ddf2bee388729103c54cfaa93b257f20029beeae5088d8009217d39ea4a4e.scope'):selected['etcd_container'].append(row)
    assert all(selected.values()),{k:len(v) for k,v in selected.items()}
    with (BASE/'analysis/windows-pressure.csv').open() as f:
        windows=[r for r in csv.DictReader(f) if start<=dt(r['utc'])<=end]
    fig,axes=plt.subplots(5,1,figsize=(12,11),sharex=True)
    for key,color,label in [('memory_some_avg10','#0072b2','Memory PSI'),('io_some_avg10','#d55e00','IO PSI')]:
        axes[0].plot(*series(selected['host'],key),color=color,label=label,lw=.9)
        axes[1].plot(*series(selected['kindnet_pod'],key),color=color,label=label,lw=.9)
    axes[2].plot(*series(selected['etcd_container'],'io_some_avg10'),color='#d55e00',lw=.9)
    axes[3].plot(*series(selected['kindnet_pod'],'memory_local_max_delta'),'-o',color='#6a3d9a',ms=2,lw=.8)
    axes[4].plot(*series(windows,'disk_CurrentDiskQueueLength'),color='#009e73',lw=.9,label='Текущая очередь')
    for ax,label in zip(axes,('WSL: PSI avg10, %','kindnet Pod: PSI, %','etcd: IO PSI, %','kindnet: события max\nза интервал','Windows: очередь диска')):
        ax.set_ylabel(label);ax.grid(alpha=.2)
        ax.axvline(dt('2026-12-06T03:01:10.341Z'),ls='--',c='black',lw=.8)
        ax.axvspan(dt('2026-12-06T03:09:12Z'),dt('2026-12-06T03:28:51Z'),color='#e69f00',alpha=.13)
    times=json.loads((BASE/'hold-analysis-file-times.json').read_text(encoding='utf-8-sig'))
    for ax in axes:ax.axvspan(dt(times['creation_utc']),dt(times['last_write_utc']),color='#777777',alpha=.12)
    axes[0].legend(loc='upper left',ncol=2);axes[1].legend(loc='upper left',ncol=2)
    axes[0].set_ylim(0,105);axes[1].set_ylim(0,105);axes[2].set_ylim(0,105)
    axes[-1].set_xlim(start,end);axes[-1].xaxis.set_major_formatter(mdates.DateFormatter('%H:%M',tz=datetime.timezone.utc))
    axes[-1].set_xlabel('6 декабря 2026, UTC; чёрная линия — окончание 30-минутной нагрузки')
    fig.suptitle('Поздний сбой Kubernetes и остаточное давление на хост\nОранжевый фон — автоматическое apt-обслуживание; серый — запись лога офлайн-разбора\nРодительские и дочерние cgroup не суммируются; это наблюдение, не доказательство единственной причины',fontsize=11)
    fig.tight_layout();folder=BASE/'analysis/figures';folder.mkdir(exist_ok=True)
    for ext in ('png','svg'):fig.savefig(folder/('host-io-recovery.'+ext),dpi=160,bbox_inches='tight')
    plt.close(fig)
    (BASE/'analysis/host-figure-method.json').write_text(json.dumps(dict(window_utc=[start.isoformat(),end.isoformat()],
        selected_samples={k:len(v) for k,v in selected.items()},windows_samples=len(windows),
        gaps='Missing values and gaps >35s are drawn as gaps; no interpolation of root cause.',
        scopes='Root WSL cgroup, kindnet Pod cgroup, exact unchanged etcd container cgroup, and Windows total disk queue. Do not add PSI across scopes.',
        bands='Apt service lifecycle from saved systemd journal; offline-analysis interval from Windows file creation/last-write metadata. Neither is asserted as the cause of the earlier load failure.'),indent=2)+'\n')
    print(folder/'host-io-recovery.png')
    refault_figure()

if __name__=='__main__':main()
