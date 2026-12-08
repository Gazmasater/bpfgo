/* Save the actor at syscall entry: asynchronous state changes can run in
 * softirq context, where current PID/cgroup do not identify the socket owner. */
static __always_inline int tcp_metrics_enabled(void)
{
    __u32 key = 0;
    __u8 *enabled = bpf_map_lookup_elem(&tcp_metrics_config, &key);
    return enabled && *enabled;
}
static __always_inline void tcp_metric_drop(__u32 reason)
{
    __u64 *count = bpf_map_lookup_elem(&tcp_metric_drops, &reason);
    if (count) (*count)++;
}
static __always_inline void tcp_metric_emit(void *ctx, struct tcp_metric_event *event)
{
    if (bpf_perf_event_output(ctx, &tcp_metric_events, BPF_F_CURRENT_CPU,
                              event, sizeof(*event)) < 0)
        tcp_metric_drop(0);
}
static __always_inline void tcp_metric_local(struct tcp_metric_event *event, struct sock *sk)
{
    event->local_port = BPF_CORE_READ(sk, __sk_common.skc_num);
    if (event->family == AF_INET) {
        __u32 ip = ipv4_local_addr(sk);
        __builtin_memcpy(event->local_ip, &ip, 4);
    } else {
        BPF_CORE_READ_INTO(event->local_ip, sk, __sk_common.skc_v6_rcv_saddr);
    }
}
static __always_inline void tcp_metric_actor(struct tcp_metric_event *event)
{
    event->ts_ns = bpf_ktime_get_ns();
    event->start_ns = event->ts_ns;
    event->tgid = bpf_get_current_pid_tgid() >> 32;
    event->cgroup_id = bpf_get_current_cgroup_id();
    bpf_get_current_comm(event->comm, sizeof(event->comm));
}
static __always_inline void tcp_metric_connect_enter(struct trace_event_raw_sys_enter *ctx)
{
    if (!tcp_metrics_enabled()) return;
    int fd = (int)ctx->args[0];
    if (!is_socket_fd(fd)) return;
    struct sock *sk = sock_from_fd(fd);
    if (!sk || BPF_CORE_READ(sk, sk_protocol) != IPPROTO_TCP) return;
    /* A repeated connect on an established/in-progress socket is no new attempt. */
    if (BPF_CORE_READ(sk, __sk_common.skc_state) != TCP_CLOSE) return;
    struct trace_info address = {};
    if (fill_from_sockaddr_user(&address, (void *)ctx->args[1], ctx->args[2], 1) < 0) return;
    struct tcp_metric_event event = {};
    tcp_metric_actor(&event);
    event.kind = TCP_METRIC_ATTEMPT;
    event.family = address.family;
    event.remote_port = address.dport;
    if (event.family == AF_INET)
        __builtin_memcpy(event.remote_ip, &address.dst_ip4, 4);
    else if (event.family == AF_INET6)
        __builtin_memcpy(event.remote_ip, address.dst_ip6, 16);
    else return;
    tcp_metric_local(&event, sk);
    __u64 key = (__u64)sk;
    __u64 id = bpf_get_current_pid_tgid();
    if (bpf_map_update_elem(&tcp_pending, &key, &event, BPF_ANY) < 0) {
        tcp_metric_drop(1);
        return;
    }
    if (bpf_map_update_elem(&tcp_calls, &id, &key, BPF_ANY) < 0) {
        bpf_map_delete_elem(&tcp_pending, &key);
        tcp_metric_drop(1);
        return;
    }
    tcp_metric_emit(ctx, &event);
}
static __always_inline void tcp_metric_finish(void *ctx, __u64 key, __u8 kind, __s32 error)
{
    struct tcp_metric_event *pending = bpf_map_lookup_elem(&tcp_pending, &key);
    if (!pending) return; /* Already completed by the state tracepoint. */
    struct tcp_metric_event event = *pending;
    /* Only the winner of deletion may emit a terminal event. */
    if (bpf_map_delete_elem(&tcp_pending, &key) < 0) return;
    event.ts_ns = bpf_ktime_get_ns();
    event.duration_ns = event.ts_ns - event.start_ns;
    event.kind = kind;
    event.error = error;
    tcp_metric_local(&event, (struct sock *)key);
    tcp_metric_emit(ctx, &event);
}
static __always_inline void tcp_metric_connect_exit(struct trace_event_raw_sys_exit *ctx)
{
    if (!tcp_metrics_enabled()) return;
    __u64 id = bpf_get_current_pid_tgid();
    __u64 *saved = bpf_map_lookup_elem(&tcp_calls, &id);
    if (!saved) return;
    __u64 key = *saved;
    bpf_map_delete_elem(&tcp_calls, &id);
    __s64 ret = 0;
    if (read_sys_exit_ret(ctx, &ret) < 0) return;
    if (ret < 0 && ret != -EINPROGRESS && ret != -EALREADY)
        tcp_metric_finish(ctx, key, TCP_METRIC_ERROR, -ret);
    /* Success is emitted by the state transition; EINPROGRESS is pending. */
}
static __always_inline void tcp_metric_accept(void *ctx, int fd)
{
    if (!tcp_metrics_enabled()) return;
    struct sock *sk = sock_from_fd(fd);
    if (!sk || BPF_CORE_READ(sk, sk_protocol) != IPPROTO_TCP) return;
    struct tcp_metric_event event = {};
    tcp_metric_actor(&event);
    event.kind = TCP_METRIC_ACCEPT;
    event.family = BPF_CORE_READ(sk, __sk_common.skc_family);
    if (event.family != AF_INET && event.family != AF_INET6) return;
    tcp_metric_local(&event, sk);
    event.remote_port = bpf_ntohs(BPF_CORE_READ(sk, __sk_common.skc_dport));
    if (event.family == AF_INET) {
        __u32 ip = BPF_CORE_READ(sk, __sk_common.skc_daddr);
        __builtin_memcpy(event.remote_ip, &ip, 4);
    } else {
        BPF_CORE_READ_INTO(event.remote_ip, sk, __sk_common.skc_v6_daddr);
    }
    tcp_metric_emit(ctx, &event);
}
SEC("tracepoint/sock/inet_sock_set_state")
int trace_tcp_metric_state(struct trace_event_raw_inet_sock_set_state *ctx)
{
    if (!tcp_metrics_enabled()) return 0;
    __u16 protocol = BPF_CORE_READ(ctx, protocol);
    if (protocol != IPPROTO_TCP) return 0;
    __u64 key = (__u64)BPF_CORE_READ(ctx, skaddr);
    int state = BPF_CORE_READ(ctx, newstate);
    if (state == TCP_ESTABLISHED)
        tcp_metric_finish(ctx, key, TCP_METRIC_ESTABLISHED, 0);
    else if (state == TCP_CLOSE) {
        __s32 error = BPF_CORE_READ((struct sock *)key, sk_err);
        tcp_metric_finish(ctx, key, TCP_METRIC_ERROR, error);
    }
    return 0;
}
