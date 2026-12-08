"""Post-hoc descriptive Windows windows around the late CPU1 episode; no fitting."""
import datetime
import json
import statistics
from stage12_analyze import csvsave
from stage12_summarize import BASE


def stamp(value):
    return datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))


def main():
    windows = [
        ('cpu1_stable_before', '2026-12-06T09:45:00Z', '2026-12-06T09:48:00Z'),
        ('cpu1_late_and_management_tail', '2026-12-06T09:49:18Z', '2026-12-06T09:51:45Z'),
        ('io_control_main', '2026-12-06T09:55:33Z', '2026-12-06T10:25:33Z'),
    ]
    source = {'host': [], 'pressure': []}
    for kind in source:
        for path in sorted(BASE.glob('windows-' + kind + '*.jsonl')):
            with path.open(encoding='utf-8-sig') as handle:
                for line in handle:
                    value = json.loads(line)
                    row = {'utc': value['utc'], 'segment': path.name}
                    if kind == 'host':
                        if value.get('free_physical_kb') is not None:
                            row['available_MiB'] = value['free_physical_kb'] / 1024
                        processes = [p for p in value.get('processes', []) if p['name'] == 'vmmemWSL']
                        if processes:
                            for field in ('working_set', 'private_bytes'):
                                if all(p.get(field) is not None for p in processes):
                                    row['wsl_' + field + '_GiB'] = sum(p[field] for p in processes) / 2**30
                    else:
                        for group in ('memory', 'disk'):
                            row.update({group + '_' + k: v for k, v in value.get(group, {}).items()
                                        if isinstance(v, (int, float))})
                    source[kind].append(row)
    selected, summaries = [], []
    for name, start, end in windows:
        for kind, values in source.items():
            data = [v for v in values if stamp(start) <= stamp(v['utc']) < stamp(end)]
            selected.extend(dict(window=name, source=kind, **row) for row in data)
            fields = sorted(set().union(*(set(row) for row in data)) - {'utc', 'segment'})
            for field in fields:
                numbers = [row[field] for row in data if isinstance(row.get(field), (int, float))]
                if numbers:
                    summaries.append(dict(window=name, source=kind, start_utc=start, end_utc=end,
                        metric=field, samples=len(numbers), minimum=min(numbers),
                        median=statistics.median(numbers), maximum=max(numbers)))
    csvsave(BASE / 'analysis/windows-episode-observations.csv', selected)
    csvsave(BASE / 'analysis/windows-episode-summary.csv', summaries)
    (BASE / 'analysis/windows-episode-method.json').write_text(json.dumps(dict(
        windows=windows,
        selection='Post-hoc descriptive windows, selected after observing the CPU1 late failure. No hypothesis test, prediction, interpolation or causal time-order inference.',
        timing='Native Windows UTC. The late window includes the end of HTTP load and management/cleanup activity. Guest UTC and MONOTONIC are separately recorded and may differ by seconds.',
        scope='Host-wide counters include unrelated processes. Private bytes are not resident physical memory. PagesInput can include mapped file hard faults, not only swap. Disk aggregate PercentDiskTime is not clipped or treated as a bounded utilization percentage.'
    ), indent=2) + '\n')
    print(json.dumps(dict(observations=len(selected), summaries=len(summaries))))


if __name__ == '__main__':
    main()
