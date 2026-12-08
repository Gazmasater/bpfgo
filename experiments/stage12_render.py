"""Standalone research figures from completed measured data. No model fitting."""
import csv,json,math,datetime
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from stage12_summarize import BASE

OUT=BASE/'analysis';FIG=OUT/'figures';FIG.mkdir(parents=True,exist_ok=True)
plt.rcParams.update({'font.size':9,'axes.spines.top':False,'axes.spines.right':False,'figure.dpi':130})

def rows(path):
    with path.open() as f:
        return [{k:(None if v=='' else float(v) if k not in ('window','name','postmaster_start') and v not in ('True','False') else v) for k,v in r.items()} for r in csv.DictReader(f)]

def save(fig,name):
    fig.savefig(FIG/(name+'.png'),dpi=160,bbox_inches='tight')
    fig.savefig(FIG/(name+'.svg'),bbox_inches='tight');plt.close(fig)

def diagnostic_series(data,key,mult=1,time_scale=1):
    x,y=[],[];previous=None
    for row in data:
        now=row['seconds']
        if previous is not None and now-previous>15:
            x.append((previous+now)*.5*time_scale);y.append(math.nan)
        x.append(now*time_scale)
        y.append(row[key]*mult if row.get(key) is not None else math.nan)
        previous=now
    return x,y

def main():
    # Rendering consumes the saved analysis; it must not rewrite scientific tables.
    cases=json.loads((OUT/'summary.json').read_text(encoding='utf-8-sig'))['cases']
    byname={c['name']:c for c in cases}
    paired=[c for c in cases if c.get('study')=='warm_confirmation']
    if paired:
        fig,axes=plt.subplots(1,3,figsize=(11,3.8))
        for repeat in range(5):
            pair=[next((c for c in paired if c['repeat']==repeat and c['warm']==w),None) for w in ('pool_only','sql_all')]
            if not all(pair):continue
            for ax,key,mult in zip(axes,('cohort_error_fraction','full_slo_seconds','full_longest_healthy_streak_seconds'),(100,1,1)):
                ax.plot([0,1],[c[key]*mult for c in pair],'-o',label=str(repeat+1),alpha=.8)
        for ax,label in zip(axes,('Ошибки HTTP, %','Секунды с p95 ≥ 200 мс','Макс. здоровый участок, с')):
            ax.set(xticks=[0,1],xticklabels=['Открыт пул','Прогрет SQL'],ylabel=label);ax.grid(axis='y',alpha=.2);ax.set_ylim(bottom=0)
        axes[-1].legend(title='Повтор',ncol=2)
        fig.suptitle('Пять пар на общем хосте: 30 API, 435 RPS, PostgreSQL 0,25 CPU\nВесь прогон; стартовые сбои включены')
        fig.tight_layout();save(fig,'warm-confirmation')
        cold=sorted((c for c in paired if c['warm']=='pool_only'),key=lambda c:c['cohort_error_fraction'])
        if cold:
            representative=cold[len(cold)//2]
            mate=next((c for c in paired if c['warm']=='sql_all' and c['repeat']==representative['repeat']),None)
            if mate:
                fig,axes=plt.subplots(4,1,figsize=(10,9),sharex=True)
                for c,label,color in ((representative,'Открыт пул','#1f77b4'),(mate,'Прогрет SQL','#e69f00')):
                    h=[r for r in rows(BASE/c['name']/'analysis/http-1s.csv') if 0<=r['second']<120]
                    d=[r for r in rows(BASE/c['name']/'analysis/diagnostics.csv') if -5<=r['seconds']<120]
                    axes[0].plot([v['second'] for v in h],[v['p95_ms'] for v in h],color=color,lw=1,label=label)
                    for ax,key,mult in zip(axes[1:],('pg_throttle_period_fraction','db_InUse','host_io_psi_some_avg10'),(100,1,1)):
                        ax.plot(*diagnostic_series(d,key,mult),'-o',ms=2,color=color,lw=1,label=label)
                axes[0].axhline(200,c='#d62728',ls='--',lw=.8);axes[0].set_yscale('symlog',linthresh=10)
                for ax,label in zip(axes,('HTTP p95, мс','Throttled periods, %','Занятые соединения','Host IO PSI avg10, %')):
                    ax.set_ylabel(label);ax.grid(alpha=.2);ax.axvline(0,c='gray',ls=':',lw=.8);ax.set_ylim(bottom=0)
                axes[0].legend();axes[-1].set(xlabel='Время от начала нагрузки, с',xlim=(-5,120))
                fig.suptitle(f"Динамика: медианный по ошибкам cold-повтор {representative['repeat']+1} и его пара\nВыбран описательно после опыта; все пять пар показаны отдельно")
                fig.tight_layout();save(fig,'warm-dynamics')

    sham=[c for c in cases if c.get('study')=='warm_sham_confirmation']
    if sham:
        fig,axes=plt.subplots(1,3,figsize=(11,4.2));missing_pairs=[]
        for repeat in range(5):
            pair=[next((c for c in sham if c['repeat']==repeat and c['warm']==w),None) for w in ('pool_wait','sql_all')]
            if not any(pair):continue
            if not all(pair):missing_pairs.append(repeat+1)
            for ax,key,mult in zip(axes,('cohort_error_fraction','full_slo_seconds','full_longest_healthy_streak_seconds'),(100,1,1)):
                ax.plot([i for i,c in enumerate(pair) if c],[c[key]*mult for c in pair if c],
                    marker='o',ls='-' if all(pair) else 'None',color=plt.cm.tab10(repeat),label=str(repeat+1),alpha=.8)
        for ax,label in zip(axes,('Ошибки HTTP, %','Секунды с p95 ≥ 200 мс','Макс. здоровый участок, с')):
            ax.set(xticks=[0,1],xticklabels=['Пауза\n(цель 3,4 с)','Прогрет SQL'],ylabel=label);ax.grid(axis='y',alpha=.2);ax.set_ylim(bottom=0)
        axes[-1].legend(title='Повтор',ncol=2)
        fig.suptitle('Контроль времени ожидания: пять запланированных пар\nОдинаковое открытие пула, затем дополнительная пауза либо SQL-прогрев')
        if missing_pairs:fig.text(.5,.015,'Неполная пара '+', '.join(map(str,missing_pairs))+': основной SQL-прогон не начат из-за отказа подготовки; доступная точка сохранена.',ha='center',fontsize=8)
        fig.tight_layout(rect=(0,.06 if missing_pairs else 0,1,1));save(fig,'warm-sham-control')

    old=[c for c in cases if c.get('study')=='old_baseline_levels']
    if old:
        fig,axes=plt.subplots(1,3,figsize=(13,4))
        for cpu,color in ((.25,'#d55e00'),(1,'#0072b2')):
            for repeat in (0,1):
                a=sorted((c for c in old if c['pg_cpu']==cpu and c['repeat']==repeat),key=lambda c:c['configured_total_rps'])
                for ax,key,mult in zip(axes,('cohort_error_fraction','full_slo_seconds','pg_cores_median'),(100,1,1)):
                    ax.plot([c['configured_total_rps'] for c in a],[c[key]*mult if c.get(key) is not None else math.nan for c in a],
                            color=color,marker='o' if repeat==0 else 'x',ls='-' if repeat==0 else '--',label=f'PG {cpu:g} CPU, повтор {repeat+1}')
        for ax,label in zip(axes,('Ошибки HTTP, %','Секунды с p95 ≥ 200 мс','Медиана наблюдённого CPU PG\nпосле 12 с, ядра')):
            ax.set(xlabel='Суммарная заданная нагрузка, RPS',ylabel=label,xticks=[609,696,783,826.5]);ax.grid(alpha=.2);ax.set_ylim(bottom=0)
        axes[0].legend(fontsize=7)
        fig.suptitle('Прежние уровни нагрузки после SQL-прогрева, 30 API\nПо два 120-секундных прогона; это не оценка стационарной границы насыщения')
        fig.tight_layout();save(fig,'old-levels-cpu-control')

        high_names=[f'oldlevel-{repeat}-826p5-cpu{cpu}' for repeat in (0,1) for cpu in ('0p25','1')]
        if all(name in byname for name in high_names):
            fig,axes=plt.subplots(6,2,figsize=(12,13),sharex=True,squeeze=False)
            for repeat in (0,1):
                for cpu,label,color in (('0p25','PG 0,25 CPU','#d55e00'),('1','PG 1 CPU','#0072b2')):
                    name=f'oldlevel-{repeat}-826p5-cpu{cpu}'
                    h=[r for r in rows(BASE/name/'analysis/http-1s.csv') if 0<=r['second']<120]
                    d=[r for r in rows(BASE/name/'analysis/diagnostics.csv') if 0<=r['seconds']<120]
                    axes[0,repeat].plot([v['second'] for v in h],[v['p95_ms'] for v in h],color=color,lw=.8,label=label)
                    for ax,key,mult in zip(axes[1:,repeat],('pg_cores','pg_throttle_period_fraction','db_InUse','host_memory_psi_some_avg10','host_io_psi_some_avg10'),(1,100,1,1,1)):
                        ax.plot(*diagnostic_series(d,key,mult),'-o',ms=2,color=color,lw=.8,label=label)
                axes[0,repeat].set_title(f'Повтор {repeat+1}')
                axes[0,repeat].set_yscale('symlog',linthresh=10)
                axes[0,repeat].axhline(200,c='gray',ls='--',lw=.8)
                axes[1,repeat].axhline(.25,c='gray',ls='--',lw=.8)
                for ax,label in zip(axes[:,repeat],('HTTP p95, мс','PG CPU, ядра','PG throttled periods, %','Занятые соединения','Host memory PSI avg10, %','Host IO PSI avg10, %')):
                    ax.set(ylabel=label,xlim=(0,120));ax.set_ylim(bottom=0);ax.grid(alpha=.2)
                axes[0,repeat].legend(fontsize=8);axes[-1,repeat].set_xlabel('Монотонное время от начала нагрузки, с')
            fig.suptitle('Динамика при 826,5 RPS: показаны оба повтора и обе квоты\nВыбран максимальный заданный уровень; опыты разнесены во времени на общем хосте')
            fig.tight_layout();save(fig,'cpu-control-dynamics')

    holds=[c for c in cases if c.get('study')=='long_constant']
    if holds:
        fig,axes=plt.subplots(3,3,figsize=(14,9),squeeze=False)
        for ri,env in enumerate(('linux','docker','kubernetes')):
            for ci,duration in enumerate((300,900,1800)):
                ax=axes[ri,ci];c=next((x for x in holds if x['environment']==env and x['duration']==duration),None)
                ax.set(title=f'{env}: {duration//60} мин',xlabel='Монотонное время, мин',ylabel='HTTP p95 за 1 с, мс')
                if not c:ax.text(.5,.5,'Нет завершённого опыта',ha='center',transform=ax.transAxes);continue
                h=[r for r in rows(BASE/c['name']/'analysis/http-1s.csv') if 0<=r['second']<duration]
                d=[r for r in rows(BASE/c['name']/'analysis/diagnostics.csv') if 0<=r['seconds']<duration]
                ax.plot([v['second']/60 for v in h],[v['p95_ms'] for v in h],lw=.7,color='#1f77b4')
                ax.axhline(200,color='#d62728',ls='--',lw=1,label='SLO 200 мс')
                ax.set_yscale('symlog',linthresh=10);ax.set_ylim(0,max(4000,1.1*max((v['p95_ms'] or 0 for v in h),default=0)));ax.set_xlim(0,duration/60)
                for v in d:
                    if v.get('db_MaxLifetimeClosed_delta') and v['db_MaxLifetimeClosed_delta']>0 and 0<=v['seconds']<=duration:
                        ax.axvline(v['seconds']/60,color='#e69f00',alpha=.12,lw=.8)
                restart=c.get('restarts')
                restart_label=str(restart) if restart is not None else f">= {c.get('observed_main_pg_restarts_lower_bound', '?')} (final unknown)"
                ax.text(.02,.97,f"HTTP errors {100*c.get('cohort_error_fraction',0):.2f}%\nrestarts {restart_label}",va='top',transform=ax.transAxes,fontsize=8)
        fig.suptitle('Постоянные 435 RPS, 30 API, PG 0,25 CPU, SQL прогрет; все среды на общей WSL2\nОранжевые отметки: зарегистрирована замена соединений по сроку жизни; без интерполяции причин')
        fig.tight_layout();save(fig,'constant-holds')

    scale=[c for c in cases if c.get('study')=='pod_scaling']
    if scale:
        fig,axes=plt.subplots(2,3,figsize=(12,7),squeeze=False)
        # The two rate designs are taken from assignments, not inferred from outcomes.
        for ri,axis in enumerate(('fixed_total','fixed_per_pod')):
            selected=[c for c in scale if c.get('load_axis')==axis]
            for rep in sorted(set(c['repeat'] for c in selected)):
                a=sorted((c for c in selected if c['repeat']==rep),key=lambda c:c['pods'])
                for ax,key,mult in zip(axes[ri],('full_median_1s_p95','cohort_error_fraction','pg_cores_median'),(1,100,1)):
                    ax.plot([c['pods'] for c in a],[c[key]*mult if c.get(key) is not None else math.nan for c in a],'-o',label=f'Повтор {rep+1}')
            for ax,label in zip(axes[ri],('Медиана секундных p95, мс','Ошибки HTTP, %','Медиана CPU PG после 12 с, ядра')):
                ax.set(xlabel='Количество API',ylabel=label,xticks=[1,3,5,10,20,30]);ax.grid(alpha=.2);ax.set_ylim(bottom=0)
            axes[ri,0].set_title('Всего 435 RPS' if axis=='fixed_total' else '14,5 RPS на каждый API')
            axes[ri,-1].legend()
        fig.suptitle('Kubernetes: по два 60-секундных прогона на каждое число API и схему нагрузки\nОдинаковые лимиты на API и неизменная БД; долговременная устойчивость здесь не проверяется')
        fig.tight_layout();save(fig,'pod-scaling')

    history=[c for c in cases if c.get('study')=='hysteresis_recovery']
    if history:
        fig,axes=plt.subplots(len(history),2,figsize=(12,2.4*len(history)),squeeze=False)
        for i,c in enumerate(sorted(history,key=lambda c:c['repeat'])):
            for j,phase in enumerate(('analysis','analysis-recovery')):
                path=BASE/c['name']/phase/'http-1s.csv';ax=axes[i,j]
                if not path.exists():
                    failed_reset=(BASE/c['name']/'recovery-failure.json').exists() or (BASE/c['name']/'recovery-failure-assessment.json').exists()
                    message='Прогрев завершился ошибкой;\nпроверка восстановления не началась' if failed_reset else 'Технический сбой контроллера;\nрезультат восстановления неизвестен'
                    ax.text(.5,.5,message,ha='center',va='center',transform=ax.transAxes)
                    ax.set_title(f"Повтор {c['repeat']+1}: "+('отказ протокола' if failed_reset else 'неполное наблюдение'))
                    ax.set_axis_off();continue
                limit=c['duration'] if j==0 else 120
                h=[r for r in rows(path) if 0<=r['second']<limit]
                ax.plot([v['second'] for v in h],[v['p95_ms'] for v in h],lw=.8)
                ax.axhline(200,c='#d62728',ls='--',lw=.8);ax.set_yscale('symlog',linthresh=10);ax.set_ylim(0,max(4000,1.1*max((v['p95_ms'] or 0 for v in h),default=0)))
                ax.set(xlabel='Монотонное время, с',ylabel='p95, мс',title=f"Повтор {c['repeat']+1}: "+('435 → 1050 → 435 RPS' if j==0 else 'После паузы и прогрева, 435 RPS'))
                if j==0:
                    for t in (120,240):ax.axvline(t,c='gray',ls=':',lw=.8)
        fig.suptitle('История нагрузки и восстановление без запрошенного перезапуска процессов\nАвтоматические перезапуски PostgreSQL во время перегрузки учитываются отдельно')
        fig.tight_layout();save(fig,'history-recovery')

    contrasts=(('docker','post-maintenance-docker-default-1800','renewal-docker-no-lifetime-1800','Без срока жизни соединений'),
               ('kubernetes','post-maintenance-kubernetes-default-1800','renewal-kubernetes-cpu1-1800','PostgreSQL 1 CPU'))
    if any(control in byname for _,_,control,_ in contrasts):
        fig,axes=plt.subplots(2,4,figsize=(16,7),squeeze=False)
        for i,(env,baseline,control,control_label) in enumerate(contrasts):
            for name,label,color in ((baseline,'PG 0,25 CPU; lifetime 5 мин','#777777'),(control,control_label,'#0072b2')):
                if name not in byname:continue
                h=[r for r in rows(BASE/name/'analysis/http-1s.csv') if 0<=r['second']<1800]
                d=[r for r in rows(BASE/name/'analysis/diagnostics.csv') if 0<=r['seconds']<1800]
                axes[i,0].plot([v['second']/60 for v in h],[v['p95_ms'] for v in h],lw=.7,color=color,label=label)
                for ax,key,mult in zip(axes[i,1:],('pg_throttle_period_fraction','db_InUse','db_OpenConnections'),(100,1,1)):
                    ax.plot(*diagnostic_series(d,key,mult,1/60),lw=.8,color=color,label=label)
            axes[i,0].axhline(200,c='#d62728',ls='--',lw=.8);axes[i,0].set_yscale('symlog',linthresh=10)
            for ax,label in zip(axes[i],('HTTP p95, мс','PG throttled periods, %','Занятые соединения','Фактически открытые соединения')):
                ax.set(xlim=(0,30),xlabel='Монотонное время, мин',ylabel=label,title=env);ax.set_ylim(bottom=0);ax.grid(alpha=.2)
            axes[i,0].legend(fontsize=7)
        fig.suptitle('Два отдельных 30-минутных вмешательства при 435 RPS\nНовые исходные режимы после обслуживания Ubuntu; по одной паре, общий хост')
        fig.tight_layout();save(fig,'renewal-counterfactuals')

    io_control='io-docker-no-helper-log-1800';io_reference='post-maintenance-docker-default-1800'
    if io_control in byname and io_reference in byname:
        fig,axes=plt.subplots(2,2,figsize=(13,7),sharex=True)
        for name,label,color in ((io_reference,'Обычные логи helpers','#777777'),(io_control,'Без дублирования логов helpers','#0072b2')):
            h=[r for r in rows(BASE/name/'analysis/http-1s.csv') if 0<=r['second']<1800]
            d=[r for r in rows(BASE/name/'analysis/diagnostics.csv') if 0<=r['seconds']<1800]
            axes[0,0].plot([v['second']/60 for v in h],[v['p95_ms'] for v in h],color=color,lw=.7,label=label)
            axes[0,1].plot([v['second']/60 for v in h],[v['success'] for v in h],color=color,lw=.7,label=label)
            for ax,key in ((axes[1,0],'host_io_psi_some_avg10'),(axes[1,1],'db_MaxLifetimeClosed')):
                ax.plot(*diagnostic_series(d,key,1,1/60),color=color,lw=.8,label=label)
        axes[0,0].set_yscale('symlog',linthresh=10);axes[0,0].axhline(200,c='#d62728',ls='--',lw=.8)
        axes[0,1].axhline(435,c='#d62728',ls='--',lw=.8)
        for ax,label in zip(axes.flat,('HTTP p95, мс','Успешные HTTP за секунду','Host IO PSI avg10, %','Накопленные закрытия по lifetime')):
            ax.set(xlabel='Монотонное время, мин',ylabel=label,xlim=(0,30));ax.grid(alpha=.2)
        axes[0,0].legend(fontsize=8)
        fig.suptitle('Контроль дублирования вывода Docker helpers при 435 RPS\nPG 0,25 CPU, lifetime 5 мин; исходные stdout сохранены в обоих опытах\nПо одному разнесённому во времени прогону; состояние общего хоста могло различаться')
        fig.tight_layout();save(fig,'measurement-io-control')

    target='hold-kubernetes-900'
    if target in byname:
        h=[r for r in rows(BASE/target/'analysis/http-1s.csv') if 0<=r['second']<900]
        d=[r for r in rows(BASE/target/'analysis/diagnostics.csv') if 0<=r['seconds']<900]
        fig,axes=plt.subplots(5,1,figsize=(11,11),sharex=True)
        axes[0].plot([v['second']/60 for v in h],[v['p95_ms'] for v in h],lw=.8)
        axes[0].axhline(200,c='#d62728',ls='--',lw=.8);axes[0].set_yscale('symlog',linthresh=10)
        for ax,key,mult in zip(axes[1:],('pg_throttle_period_fraction','db_InUse','host_io_psi_some_avg10','db_MaxLifetimeClosed_delta'),(100,1,1,1)):
            ax.plot(*diagnostic_series(d,key,mult,1/60),'-o',ms=2,lw=.8)
        previous=None
        for v in d:
            current=v.get('postmaster_start')
            if current and previous and current!=previous and 0<=v['seconds']<900:
                for ax in axes:ax.axvline(v['seconds']/60,c='#d55e00',ls=':',alpha=.7,lw=.9)
            if current:previous=current
        for ax,label in zip(axes,('HTTP p95, мс','PG throttled periods, %','Занятые соединения','Host IO PSI avg10, %','Закрытия по lifetime / срез')):
            ax.set_ylabel(label);ax.grid(alpha=.2);ax.set_ylim(bottom=0)
        axes[-1].set(xlabel='Монотонное время, мин',xlim=(0,15))
        fig.suptitle('Первое 15-минутное удержание Kubernetes: наблюдаемые события\nВертикальные линии — впервые замеченная смена postmaster, с точностью периода диагностики')
        fig.tight_layout();save(fig,'kubernetes-15min-mechanism')

    clock_path=OUT/'independent-clocks.csv'
    if clock_path.exists():
        with clock_path.open() as f:c=list(csv.DictReader(f))
        if c:
            fig,axes=plt.subplots(2,1,figsize=(11,6),sharex=True)
            for segment in sorted({v['segment'] for v in c}):
                a=[v for v in c if v['segment']==segment]
                for ax,key in zip(axes,('utc_minus_monotonic_s','raw_minus_monotonic_s')):
                    t,values=[],[];previous=None
                    for row in a:
                        current=datetime.datetime.fromisoformat(row['utc'])
                        if previous is not None and not 0<(current-previous).total_seconds()<=35:
                            t.append(current);values.append(math.nan)
                        t.append(current);values.append(float(row[key]));previous=current
                    ax.plot(t,values,label=segment,lw=.9)
            axes[0].set_ylabel('ΔUTC − ΔMONOTONIC, с');axes[1].set_ylabel('ΔRAW − ΔMONOTONIC, с')
            for ax in axes:ax.grid(alpha=.2)
            axes[0].legend(fontsize=7);axes[1].set_xlabel('Записанное время UTC');fig.autofmt_xdate()
            fig.suptitle('Независимые часы WSL2: расхождение показаний\nКаждый сегмент имеет собственный ноль; причина не устанавливается одним этим графиком')
            fig.tight_layout();save(fig,'clock-domains')
    (OUT/'render-method.json').write_text(json.dumps(dict(
        diagnostic_gaps='Missing metrics and diagnostic sampling gaps over 15 MONOTONIC seconds break the plotted lines. No zero filling or interpolation across those gaps.',
        http_gaps='HTTP CSV has explicit one-second bins. No completed observations gives an undefined p95, plotted as a gap; zero completed-success count remains a known count, not a latency measurement.',
        clocks='Segments are separate. Missing clock samples with recorded UTC gaps over 35s, or nonincreasing UTC, break the plotted lines. This does not infer a cause of clock drift.',
        selection='Warm dynamics uses the median cold error outcome, explicitly descriptive, with diagnostics from -5 to 120s. Other main-load time series are restricted to [0,T), so preparation/cleanup values do not set their axis ranges. CPU dynamics shows both repetitions at the highest preassigned rate. Long-hold and recovery panels include all assigned observations available, with unavailable recovery outcomes labelled.',
        healthy_streak='Descriptive longest streak: each observed HTTP second has p95<200ms, zero errors/drops and scheduled>0. This does not itself verify the offered-rate target or unchanged process identity; strict rate/process admission is evaluated separately.'
    ),indent=2)+'\n')
    print(FIG)

if __name__=='__main__':main()
