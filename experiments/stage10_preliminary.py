"""Export explicitly preliminary calibration data after a stand interruption."""
import argparse
import csv
import json
from pathlib import Path
import statistics as st
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from stage10_analysis import read,rows,describe_case

def main(base):
    plan=read(base/'stage10-plan.json'); out=base/'analysis-preliminary'; out.mkdir(exist_ok=True)
    effects=[]; correlations=[]; counts={s:0 for s in plan['scenarios']}; quality=[]
    for name in read(base/'completed.json'):
        path=base/name; assignment=read(path/'assignment.json'); assert assignment['split']=='calibration'
        counts[assignment['scenario']]+=1
        e,c=describe_case(path,plan,dict(noise_scale=[5,5,5,5])); effects+=e; correlations+=c
        data=rows(path/'measurements.jsonl'); quality.append(dict(run=name,scenario=assignment['scenario'],windows=len(data),reliable=sum(r['reliable'] for r in data)))
    for name,data in [('effects',effects),('correlations',correlations),('quality',quality)]:
        (out/(name+'.json')).write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
        with (out/(name+'.csv')).open('w',newline='',encoding='utf8') as f:
            writer=csv.DictWriter(f,fieldnames=list(data[0])); writer.writeheader(); writer.writerows(data)
    colors={'control':'#748093','pool':'#286ac7','sql':'#e17b24','tcp':'#148979'}
    labels={'acquire_ms':'Pool acquisition','server_ms':'Server SQL execution','rtt_ms':'TCP SRTT','api_p95_ms':'API histogram p95'}
    fig,axes=plt.subplots(1,4,figsize=(14,4),dpi=140)
    for ax,key in zip(axes,labels):
        for scenario in plan['scenarios']:
            for run in sorted(set(e['run'] for e in effects if e['scenario']==scenario)):
                group=sorted((e for e in effects if e['run']==run and e['metric']==key and e['plateau'] is not None),key=lambda e:e['amplitude_ms'])
                ax.plot([e['amplitude_ms'] for e in group],[e['plateau'] for e in group],marker='o',color=colors[scenario],alpha=.75)
            ax.plot([],[],color=colors[scenario],label=f'{scenario} (n={counts[scenario]})')
        ax.set(title=labels[key],xlabel='Applied forcing (ms)',ylabel='Observed plateau (ms)'); ax.grid(alpha=.2)
    axes[0].legend(fontsize=8); fig.suptitle('PRELIMINARY CALIBRATION ONLY — interrupted series, no held-out accuracy estimate')
    fig.tight_layout(); fig.savefig(out/'calibration-response.png'); fig.savefig(out/'calibration-response.pdf'); plt.close(fig)
    summary=dict(status='incomplete calibration only',counts=counts,quality=quality,held_out_runs=0)
    (out/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('directory',type=Path); main(p.parse_args().directory.resolve())
