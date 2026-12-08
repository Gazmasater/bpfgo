"""Online prototype: observed symptoms, shared candidates and adaptive export.

API failure counts are retained as control metrics but NEVER used for warning.
They include canceled requests and are not delivered HTTP 503 counts.
No causal DB/node attribution follows from correlation on one Kubernetes node.
"""
from collections import Counter, defaultdict, deque

class Monitor:
    def __init__(self, thresholds):
        self.t=thresholds; self.streak=Counter(); self.last=0; self.ring=deque(maxlen=2); self.cooldown=0

    def step(self, frame):
        t=self.t
        if not frame['reliable'] or (self.last and frame['sequence']!=self.last+1):
            self.streak.clear(); self.ring.clear(); self.cooldown=0
        self.last=frame['sequence']
        reasons=set(); individual=[]; groups=defaultdict(list)
        for p in frame['pods']:
            symptoms=[]
            if frame['reliable']:
                network=(p['tcp_samples']>=t['min_tcp_samples'] and p['tcp_ms'] is not None and p['tcp_ms']>t['tcp_connect_ms']) or (p['tcp_attempts']>=t['min_tcp_samples'] and p['tcp_error_fraction']>t['tcp_error_fraction'])
                if network: symptoms.append('tcp_connect')
                if p['pool_wait_per_request']>t['pool_wait_seconds_per_request']: symptoms.append('pool_queue')
                if p['acquire_seconds'] is not None and p['acquire_seconds']>t['acquire_seconds'] and not network and 'pool_queue' not in symptoms: symptoms.append('connection_acquisition_other')
                if p['sql_seconds'] is not None and p['sql_seconds']>t['sql_roundtrip_seconds']: symptoms.append('sql_roundtrip')
            reasons.update(symptoms)
            # Always retained, even for healthy Pods: no healthy identity disappears.
            individual.append(dict(p, symptoms=symptoms))
            if symptoms:
                groups['database',p['dependency_uid']].append(p['uid'])
                groups['node',p['node_uid']].append(p['uid'])
                groups['direction',p['direction']].append(p['uid'])
        if frame['reliable']:
            if frame['pg_cpu_cores']>=t['pg_cpu_cores'] and frame['pg_throttled_fraction']>=t['pg_throttled_fraction']: reasons.add('database_cpu_pressure')
            if frame['pg_connection_fraction']>=t['pg_connection_fraction']: reasons.add('database_connection_pressure')
        for reason in set(self.streak)|reasons:
            self.streak[reason]=self.streak[reason]+1 if reason in reasons else 0
        confirmed=sorted(r for r in reasons if self.streak[r]>=t['confirm_windows'])
        warning=bool(confirmed)
        details=[]
        if warning:
            if self.cooldown==0: details.extend(self.ring)
            details.append(frame['details']); self.cooldown=2
        elif self.cooldown:
            details.append(frame['details']); self.cooldown-=1
        self.ring.append(frame['details'])
        return dict(sequence=frame['sequence'], observed_at=frame['observed_at'], reliable=frame['reliable'],
                    warning=warning,reasons=confirmed,individual=individual,
                    shared_candidates=[dict(kind=k[0],key=k[1],pods=v) for k,v in sorted(groups.items()) if len(v)>=2],
                    attribution='correlation only; shared DB and shared node may be confounded',details=details)
