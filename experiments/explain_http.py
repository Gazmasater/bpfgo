"""Correlate HTTP errors to API logs; keep HTTP evidence outside TCP scoring."""
import bisect
import collections
import datetime as dt
import json
import hashlib
from pathlib import Path
import statistics
import sys

def timestamp(value): return dt.datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()

def category(error):
    if 'SQLSTATE 53300' in error: return 'postgres_connection_limit'
    if 'context canceled' in error: return 'shutdown_cancellation'
    if 'failed SASL auth' in error: return 'postgres_authentication'
    if 'failed to receive message' in error: return 'postgres_connection_protocol_read'
    if 'dial error' in error: return 'tcp_dial'
    if 'deadline exceeded' in error: return 'deadline_phase_unspecified'
    return 'other'

def audit(directory):
    samples=[json.loads(line) for line in (directory/'requests-100.jsonl').read_text().splitlines()]
    events=[json.loads(line) for line in (directory/'events.jsonl').read_text().splitlines()]
    start=next(timestamp(e['utc']) for e in events if e['event']=='scale_ready')
    end=max(timestamp(e['utc']) for e in events if e['event']=='window' and e['phase']=='normal')
    logs=collections.defaultdict(list); log_counts=collections.Counter(); examples={}
    for line in (directory/'before-cleanup-api.log').read_text().splitlines():
        if '{' not in line: continue
        row=json.loads(line[line.index('{'):]); error=row.get('error')
        if not error: continue
        kind=category(error); log_counts[kind]+=1; examples.setdefault(kind,error)
        logs[row['instance']].append((timestamp(row['time']),kind,error))
    for rows in logs.values(): rows.sort()
    times={pod:[row[0] for row in rows] for pod,rows in logs.items()}
    errors=[s for s in samples if s['status']==503]
    matched=collections.Counter(); unmatched=ambiguous=0
    for s in errors:
        t=timestamp(s['completed_utc']); rows=logs.get(s['pod'],[]); ts=times.get(s['pod'],[])
        lo=bisect.bisect_left(ts,t-.5); hi=bisect.bisect_right(ts,t+.05)
        if hi-lo==1: matched[rows[lo][1]]+=1
        elif hi==lo: unmatched+=1
        else: ambiguous+=1
    normal=[s for s in samples if s.get('started_utc') and s.get('completed_utc')
            and timestamp(s['started_utc'])>=start and timestamp(s['completed_utc'])<=end]
    normal_errors=[s for s in normal if s['status']==503]
    result=dict(directory=directory.name,total_requests=len(samples),
        source_sha256={name:hashlib.sha256((directory/name).read_bytes()).hexdigest()
                       for name in ('requests-100.jsonl','events.jsonl','before-cleanup-api.log','cleanup.json')},
        status_counts=dict(collections.Counter(str(s['status']) for s in samples)),
        transport_errors=dict(collections.Counter(s.get('error','') for s in samples if s.get('error'))),
        http_503=len(errors),error_bodies=dict(collections.Counter(s.get('response_body','') for s in errors)),
        latency_503_ms=dict(median=statistics.median(s['latency_ms'] for s in errors),
                           min=min(s['latency_ms'] for s in errors),max=max(s['latency_ms'] for s in errors)) if errors else None,
        matched_api_log_categories=dict(matched),unmatched_503=unmatched,ambiguous_503=ambiguous,
        match_rule='same Pod; exactly one query-failed log between completion-0.5s and completion+0.05s; no request IDs',
        all_api_log_categories=dict(log_counts),error_examples=examples,
        no_fault_interval=dict(start_utc=dt.datetime.fromtimestamp(start,dt.timezone.utc).isoformat(),
             end_utc=dt.datetime.fromtimestamp(end,dt.timezone.utc).isoformat(),requests=len(normal),
             seconds=end-start,rule='requests fully contained in first three normal windows',
             http_503=len(normal_errors),status_counts=dict(collections.Counter(str(s['status']) for s in normal))),
        cleanup=json.loads((directory/'cleanup.json').read_text()),
        tcp_quality_labels_modified=False)
    (directory/'http-explanation.json').write_text(json.dumps(result,indent=2)+'\n')
    return result

if __name__=='__main__':
    for arg in sys.argv[1:]: print(json.dumps(audit(Path(arg)),indent=2))
