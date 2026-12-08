"""Post-hoc descriptive zoom of the late failure in the completed 1-CPU control."""
import json
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from stage12_render import BASE, OUT, rows, diagnostic_series, save


def main():
    name = 'renewal-kubernetes-cpu1-1800'
    http = [row for row in rows(BASE / name / 'analysis/http-1s.csv') if 1700 <= row['second'] < 1800]
    data = [row for row in rows(BASE / name / 'analysis/diagnostics.csv') if 1695 <= row['seconds'] < 1800]
    assert len(http) == 100 and data
    fig, axes = plt.subplots(4, 2, figsize=(14, 11), sharex=True, squeeze=False)
    axes[0, 0].plot([row['second'] for row in http], [row['p95_ms'] for row in http], lw=.9)
    axes[0, 0].axhline(200, c='#d55e00', ls='--', lw=.8)
    axes[0, 0].set_yscale('symlog', linthresh=10)
    axes[0, 1].bar([row['second'] for row in http], [row['errors'] for row in http], color='#d55e00', width=.8)
    axes[1, 0].plot(*diagnostic_series(data, 'pg_cores'), '-o', ms=3, lw=.9)
    axes[1, 0].axhline(1, c='#d55e00', ls='--', lw=.8, label='Квота 1 CPU')
    axes[1, 0].legend(fontsize=8)
    axes[1, 1].plot(*diagnostic_series(data, 'pg_throttle_period_fraction', 100), '-o', ms=3, lw=.9)
    for field, label, color in (('db_OpenConnections', 'Открытые', '#0072b2'), ('db_InUse', 'Занятые', '#d55e00')):
        axes[2, 0].plot(*diagnostic_series(data, field), '-o', ms=3, lw=.9, label=label, color=color)
    axes[2, 0].legend(fontsize=8)
    axes[2, 1].plot(*diagnostic_series(data, 'db_MaxLifetimeClosed'), '-o', ms=3, lw=.9)
    for field, label, color in (('host_memory_psi_some_avg10', 'Memory PSI', '#0072b2'), ('host_io_psi_some_avg10', 'IO PSI', '#d55e00')):
        axes[3, 0].plot(*diagnostic_series(data, field), '-o', ms=3, lw=.9, label=label, color=color)
    axes[3, 0].legend(fontsize=8)
    axes[3, 1].plot(*diagnostic_series(data, 'go_gc_pause_new_max_bound_s', 1000), '-o', ms=3, lw=.9, color='#6a3d9a')
    axes[3, 1].set_yscale('symlog', linthresh=1)
    labels = ('HTTP p95, мс', 'Ошибки HTTP за секунду', 'PG CPU, ядра', 'PG throttled periods, %',
              'Соединения, сумма 30 API', 'Закрытия по lifetime, накопленно', 'Host PSI some avg10, %', 'Новая GC-пауза: верхняя\nграница корзины, мс')
    for index, (ax, label) in enumerate(zip(axes.flat, labels)):
        ax.set_ylabel(label)
        ax.set_xlim(1700, 1800)
        if index != 5:
            ax.set_ylim(bottom=0)
        ax.grid(alpha=.2)
        ax.axvspan(1727, 1736, color='#999999', alpha=.12)
    for ax in axes[-1]:
        ax.set_xlabel('Секунды CLOCK_MONOTONIC от начала нагрузки')
    fig.suptitle('Поздний сбой при 30 API, 435 RPS, PostgreSQL 1 CPU\n'
                 'Описательное приближение последних 100 секунд, выбранное после опыта; полный прогон показан отдельно\n'
                 'Серый фон: первый эпизод нарушения p95; диагностика раз в 5 с, PSI — avg10, порядок отсчётов не доказывает первичный триггер', fontsize=11)
    fig.tight_layout()
    save(fig, 'late-cpu1-episode')
    (OUT / 'late-cpu1-figure-method.json').write_text(json.dumps(dict(
        case=name, window_seconds=[1700, 1800], band_seconds=[1727, 1736],
        selection='Post-hoc descriptive zoom after observing the late failure. Not a forecast, selected predictor, or independent validation. Full 1800s outcome is retained in the long-control figure and tables.',
        scope='HTTP completion-time bins; diagnostics restricted to the main interval. All 97 HTTP errors are in bins 1728 through 1735; other p95-only violations remain visible. Missing metrics and >15s diagnostic gaps stay gaps.',
        interpretation='OpenConnections is actual occupancy of the adaptive pool, not a configured minimum. Lifetime closes are a cumulative count. PG CPU and throttled-period fraction are different quantities on separate axes. New GC values are histogram upper bounds; PSI avg10 and 5s sampling cannot establish exact event order or the first cause.'
    ), indent=2) + '\n')
    print(OUT / 'figures/late-cpu1-episode.png')


if __name__ == '__main__':
    main()
