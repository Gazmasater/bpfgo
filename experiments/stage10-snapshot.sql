-- One read-only PostgreSQL round trip replaces four per-window kubectl execs.
-- Paths are the same PostgreSQL-container cgroup/net namespace used at stage 9.
SELECT json_build_object(
  'pg', (SELECT json_build_object(
    'connections',count(*),'active',count(*) FILTER (WHERE state='active'),
    'lock_waiters',count(*) FILTER (WHERE wait_event_type='Lock'),
    'io_waiters',count(*) FILTER (WHERE wait_event_type='IO'),
    'max_connections',current_setting('max_connections')::int)
    FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid()),
  'pg_cpu_text',pg_read_file('/sys/fs/cgroup/cpu.stat',0,65536),
  'tcp',pg_read_file('/proc/net/tcp',0,1048576)||E'\n'||pg_read_file('/proc/net/tcp6',0,1048576),
  'server',(SELECT json_build_object('calls',coalesce(sum(calls),0),'exec_ms',coalesce(sum(total_exec_time),0),'entries',count(*))
    FROM pg_stat_statements
    WHERE dbid=(SELECT oid FROM pg_database WHERE datname=current_database())
      AND query LIKE 'SELECT id, name, value, server_seconds FROM bpfgo_stage10_item(%')
);
