"""Describe memory and Go runtime during all three original 30-minute holds."""
import csv
import json
import math

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from stage12_summarize import BASE


def number(row, field):
    value = row.get(field)
    return float(value) if value not in (None, '') else math.nan


def series(rows, field, scale=1):
    x, y = [], []
    previous = None
    for row in rows:
        now = number(row, 'seconds')
        if previous is not None and now - previous > 15:
            x.append((previous + now) / 120)
            y.append(math.nan)
        x.append(now / 60)
        y.append(number(row, field) * scale)
        previous = now
    return x, y


def main():
    plt.rcParams.update({'font.size': 9, 'axes.spines.top': False, 'axes.spines.right': False})
    fig, axes = plt.subplots(4, 3, figsize=(14, 11), sharex=True, sharey='row', squeeze=False)
    coverage = {}
    for col, (environment, title) in enumerate((('linux', 'Процессы Linux внутри WSL2'),
                                               ('docker', 'Docker'), ('kubernetes', 'Kubernetes'))):
        name = f'hold-{environment}-1800'
        # Kubernetes probe also observes each Pod's separate pause-container cgroup.
        # The 30 application targets therefore account for 60 leaf cgroups there.
        expected_cgroups = 60 if environment == 'kubernetes' else 30
        with (BASE / name / 'analysis/diagnostics.csv').open() as source:
            data = [row for row in csv.DictReader(source) if 0 <= number(row, 'seconds') < 1800]
        coverage[name] = dict(samples=len(data), api_complete_samples=sum(number(row, 'api_samples') == 30 for row in data),
                              expected_api_related_cgroups=expected_cgroups,
                              api_cgroups_complete_samples=sum(number(row, 'api_cgroups') == expected_cgroups for row in data),
                              new_gc_bound_known_samples=sum(math.isfinite(number(row, 'go_gc_pause_new_max_bound_s')) for row in data))
        for row in data:
            if number(row, 'api_samples') != 30:
                for field in ('go_goroutines', 'go_heap_live_bytes', 'go_gc_pause_new_max_bound_s'):
                    row[field] = None
            if number(row, 'api_cgroups') != expected_cgroups:
                for field in ('api_memory_anon_bytes', 'api_memory_psi_some_avg10'):
                    row[field] = None
        axes[0, col].set_title(title)
        axes[0, col].plot(*series(data, 'go_goroutines'), color='#0072b2', lw=.9)
        axes[1, col].plot(*series(data, 'go_heap_live_bytes', 1 / 2**20), label='Live heap предыдущего GC, сумма', color='#0072b2', lw=.9)
        axes[1, col].plot(*series(data, 'api_memory_anon_bytes', 1 / 2**20), label='Анонимная память cgroup, наблюдённая сумма', color='#d55e00', lw=.9)
        axes[2, col].plot(*series(data, 'go_gc_pause_new_max_bound_s', 1000), color='#6a3d9a', lw=.8, marker='.', ms=2)
        axes[2, col].set_yscale('symlog', linthresh=1)
        axes[3, col].plot(*series(data, 'host_memory_psi_some_avg10'), color='#d55e00', lw=.9, label='Хост')
        axes[3, col].plot(*series(data, 'api_memory_psi_some_avg10'), color='#0072b2', lw=.9, label='Максимум среди API cgroup')
        for ax in axes[:, col]:
            ax.grid(alpha=.2)
            ax.set_xlim(0, 30)
        axes[3, col].set_ylim(-1, 105)
        axes[3, col].set_xlabel('Минуты от начала нагрузки, CLOCK_MONOTONIC')
    # Set each shared row range only after all three environments are plotted.
    # Setting an early lower bound also freezes the then-current upper bound.
    for row in axes[:3]:
        values = [float(value) for ax in row for line in ax.lines
                  for value in line.get_ydata() if math.isfinite(float(value))]
        row[0].set_ylim(0, max(values) * 1.1 if values and max(values) > 0 else 1)
    for ax, label in zip(axes[:, 0], ('Горутины, сумма 30 API', 'Память 30 API, MiB',
                                     'Новая GC-пауза: верхняя\nграница корзины, мс', 'Memory PSI some avg10, %')):
        ax.set_ylabel(label)
    axes[1, 0].legend(fontsize=7)
    axes[3, 0].legend(fontsize=7)
    fig.suptitle('Go runtime и память при 30 API, 435 RPS, PG 0,25 CPU\n'
                 'Один 30-минутный опыт на среду; общая WSL2, последовательные прогоны\n'
                 'Куча и память cgroup не складываются; в Kubernetes cgroup включают sandbox; неизвестные интервалы пусты', fontsize=11)
    fig.tight_layout()
    folder = BASE / 'analysis/figures'
    folder.mkdir(exist_ok=True)
    for extension in ('png', 'svg'):
        fig.savefig(folder / ('go-memory-long-holds.' + extension), dpi=160, bbox_inches='tight')
    plt.close(fig)
    (BASE / 'analysis/memory-figure-method.json').write_text(json.dumps(dict(
        cases=coverage,
        selection='All three originally assigned 1800s platform holds; no selection by outcome. Full scheduled main window only.',
        gaps='Missing metrics and sample gaps over 15s are gaps, not zeros. Go aggregates require all 30 API diagnostics; cgroup anonymous memory and API PSI require all expected API-related leaf cgroups: 30 for native/Docker, 60 including separate pause/sandbox cgroups for Kubernetes. These are counts of observed cgroups, not a guarantee of success of every individual file read. New GC histogram bounds depend on valid interval differences.',
        memory='Go live heap estimates objects marked live by the previous GC, not instantaneous total allocated memory or RSS. Live heap and observed cgroup anonymous-memory sums are different, overlapping quantities, not per-Pod maxima. Kubernetes includes pause/sandbox cgroups. They must not be added. No inference of a leak from one peak.',
        y_ranges='Common row limits use all finite plotted values across all three environments; no peak clipping by the first subplot range.',
        gc='Maximum upper histogram bound among newly observed GC pauses, milliseconds, symmetric logarithmic axis with linear region below 1 ms. Not the old lifetime cumulative maximum or an exact pause duration.',
        psi='Sampled some avg10: host and maximum API cgroup, not an additive total.',
    ), indent=2) + '\n')
    print(folder / 'go-memory-long-holds.png')


if __name__ == '__main__':
    main()
