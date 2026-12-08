package kubemetrics

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"net/netip"
	"sort"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"bpfgo/internal/groupdetector"
)

const (
	Attempt      uint8 = 1
	Established  uint8 = 2
	ConnectError uint8 = 3
	Accept       uint8 = 4
)

var bounds = []float64{.0001, .00025, .0005, .001, .0025, .005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5}

var rateEpoch = time.Now()

// Sub uses Go's monotonic clock for in-process event times. Wall-clock
// corrections (common in a VM) must not expire or merge the rate buckets.
func rateSecond(when time.Time) int64 {
	return rateEpoch.Unix() + int64(when.Sub(rateEpoch)/time.Second)
}

type Event struct {
	Cgroup    uint64
	Kind      uint8
	LocalPort uint16
	Remote    netip.AddrPort
	Error     int32
	Duration  time.Duration
	When      time.Time
}
type rateBucket struct {
	Second            int64
	Out, In, Attempts uint64
}
type seriesKey struct {
	PodUID  string
	Service ServiceIdentity
}
type Series struct {
	Identity      Identity          `json:"identity"`
	Service       ServiceIdentity   `json:"service"`
	Attempts      uint64            `json:"connect_attempts"`
	Established   uint64            `json:"connect_established"`
	Accepted      uint64            `json:"accepted"`
	Errors        uint64            `json:"connect_errors"`
	ErrorReasons  map[string]uint64 `json:"error_reasons"`
	DurationSum   float64           `json:"connect_duration_sum_seconds"`
	DurationCount uint64            `json:"connect_duration_count"`
	Buckets       []uint64          `json:"-"`
	Rates         [60]rateBucket    `json:"-"`
	LastSeen      time.Time         `json:"-"`
}
type PodSummary struct {
	Identity
	Attempts          uint64   `json:"connect_attempts"`
	Established       uint64   `json:"connect_established"`
	Accepted          uint64   `json:"accepted"`
	Errors            uint64   `json:"connect_errors"`
	ConnectMeanMS     *float64 `json:"connect_mean_ms"`
	ConnectSamples    uint64   `json:"connect_samples"`
	OutboundPerSecond float64  `json:"outbound_connections_per_second"`
	InboundPerSecond  float64  `json:"inbound_connections_per_second"`
	AttemptsPerSecond float64  `json:"connect_attempts_per_second"`
	Services          []Series `json:"services"`
}
type Monitor struct {
	detector       *groupdetector.Engine // configured before readers/goroutines start
	metadata       *Metadata
	mu             sync.Mutex
	series         map[seriesKey]*Series
	pending        []Event
	queue          queueDiagnostics
	attached       atomic.Bool
	readerAlive    atomic.Bool
	perfLost       atomic.Uint64
	outputErrors   atomic.Uint64
	trackingErrors atomic.Uint64
	unattributed   atomic.Uint64
	queueDropped   atomic.Uint64
	seriesDropped  atomic.Uint64
	metadataErrors atomic.Uint64
}

func NewMonitor(metadata *Metadata) *Monitor {
	m := &Monitor{metadata: metadata, series: map[seriesKey]*Series{}}
	m.readerAlive.Store(true)
	return m
}
func (m *Monitor) Attached()             { m.attached.Store(true) }
func (m *Monitor) ReaderStopped()        { m.readerAlive.Store(false) }
func (m *Monitor) PerfLost(count uint64) { m.perfLost.Add(count) }
func (m *Monitor) KernelDrops(output, tracking uint64) {
	m.outputErrors.Store(output)
	m.trackingErrors.Store(tracking)
}
func (m *Monitor) Ready() bool {
	_, updated, _ := m.metadata.Pods()
	return m.attached.Load() && m.readerAlive.Load() && time.Since(updated) < 30*time.Second
}

func (m *Monitor) Observe(event Event) {
	if event.When.IsZero() {
		event.When = time.Now()
	}
	if m.record(event) {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if len(m.pending) >= 4096 {
		m.queueDropped.Add(1)
		m.noteQueue(event, "overflow")
		return
	}
	m.pending = append(m.pending, event)
	m.noteQueue(event, "enqueued")
}

func (m *Monitor) record(event Event) bool {
	pod, service, ok := m.metadata.Resolve(event.Cgroup, event.Kind, event.LocalPort, event.Remote)
	if !ok {
		return false
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	key := seriesKey{pod.PodUID, service}
	s := m.series[key]
	if s == nil {
		if len(m.series) >= 10000 {
			m.seriesDropped.Add(1)
			return true
		}
		s = &Series{Identity: pod, Service: service, ErrorReasons: map[string]uint64{}, Buckets: make([]uint64, len(bounds))}
		m.series[key] = s
	}
	s.LastSeen = event.When
	second := rateSecond(event.When)
	bucket := &s.Rates[(second%60+60)%60]
	if bucket.Second != second {
		*bucket = rateBucket{Second: second}
	}
	switch event.Kind {
	case Attempt:
		s.Attempts++
		bucket.Attempts++
	case Established:
		s.Established++
		bucket.Out++
		seconds := event.Duration.Seconds()
		if seconds >= 0 {
			s.DurationCount++
			s.DurationSum += seconds
			for i, bound := range bounds {
				if seconds <= bound {
					s.Buckets[i]++
				}
			}
		}
	case ConnectError:
		s.Errors++
		s.ErrorReasons[errorReason(event.Error)]++
	case Accept:
		s.Accepted++
		bucket.In++
	}
	if m.detector != nil {
		m.detector.Observe(groupdetector.Observation{PodUID: pod.PodUID, ServiceUID: service.UID, Kind: event.Kind, Duration: event.Duration, When: event.When})
	}
	return true
}

func errorReason(errno int32) string {
	switch errno {
	case 0:
		return "closed_before_established"
	case 111:
		return "ECONNREFUSED"
	case 110:
		return "ETIMEDOUT"
	case 101:
		return "ENETUNREACH"
	case 113:
		return "EHOSTUNREACH"
	case 99:
		return "EADDRNOTAVAIL"
	case 13:
		return "EACCES"
	case 1:
		return "EPERM"
	case 4:
		return "EINTR"
	default:
		return "errno_" + strconv.Itoa(int(errno))
	}
}

func rates(s *Series, now time.Time) (out, in, attempts float64) {
	second := rateSecond(now)
	for _, bucket := range s.Rates {
		if bucket.Second > second-60 && bucket.Second <= second {
			out += float64(bucket.Out)
			in += float64(bucket.In)
			attempts += float64(bucket.Attempts)
		}
	}
	return out / 60, in / 60, attempts / 60
}

func (m *Monitor) Run(ctx context.Context) {
	ticker := time.NewTicker(2 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if err := m.metadata.Refresh(ctx); err != nil {
				m.metadataErrors.Add(1)
				log.Printf("Kubernetes metadata refresh: %v", err)
			}
			m.retryPending(time.Now())
			m.updateDetector(time.Now())
		}
	}
}

func (m *Monitor) retryPending(now time.Time) {
	pods, _, _ := m.metadata.Pods()
	active := make(map[string]bool, len(pods))
	for _, pod := range pods {
		active[pod.PodUID] = pod.Phase != "Deleted"
	}
	m.mu.Lock()
	pending := m.pending
	m.pending = nil
	for key, s := range m.series {
		if !active[key.PodUID] && now.Sub(s.LastSeen) > 10*time.Minute {
			delete(m.series, key)
		}
	}
	m.mu.Unlock()
	for _, event := range pending {
		if m.record(event) {
			m.mu.Lock()
			m.noteQueue(event, "resolved")
			m.mu.Unlock()
			continue
		}
		if now.Sub(event.When) > 10*time.Second {
			m.unattributed.Add(1)
			m.mu.Lock()
			m.noteQueue(event, "expired")
			m.mu.Unlock()
			continue
		}
		m.mu.Lock()
		if len(m.pending) < 4096 {
			m.pending = append(m.pending, event)
		} else {
			m.queueDropped.Add(1)
			m.noteQueue(event, "overflow")
		}
		m.mu.Unlock()
	}
}

func (m *Monitor) Health(w http.ResponseWriter, _ *http.Request) {
	if !m.Ready() {
		http.Error(w, "collector or metadata not ready", http.StatusServiceUnavailable)
		return
	}
	fmt.Fprintln(w, "ready")
}

func (m *Monitor) PodsJSON(w http.ResponseWriter, _ *http.Request) {
	pods, updated, cgroups := m.metadata.Pods()
	now := time.Now()
	m.mu.Lock()
	defer m.mu.Unlock()
	result := make([]PodSummary, 0, len(pods))
	for _, pod := range pods {
		summary := PodSummary{Identity: pod, Services: []Series{}}
		var sum float64
		for key, s := range m.series {
			if key.PodUID != pod.PodUID {
				continue
			}
			summary.Attempts += s.Attempts
			summary.Established += s.Established
			summary.Accepted += s.Accepted
			summary.Errors += s.Errors
			summary.ConnectSamples += s.DurationCount
			sum += s.DurationSum
			out, in, attempts := rates(s, now)
			summary.OutboundPerSecond += out
			summary.InboundPerSecond += in
			summary.AttemptsPerSecond += attempts
			copy := *s
			copy.Identity = pod
			summary.Services = append(summary.Services, copy)
		}
		if summary.ConnectSamples > 0 {
			mean := sum / float64(summary.ConnectSamples) * 1000
			summary.ConnectMeanMS = &mean
		}
		sort.Slice(summary.Services, func(i, j int) bool { return summary.Services[i].Service.UID < summary.Services[j].Service.UID })
		result = append(result, summary)
	}
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(map[string]any{"observed_at": now.UTC(), "rate_window_seconds": 60,
		"metadata_updated_at": updated.UTC(), "mapped_cgroups": cgroups, "pods": result,
		"pending_diagnostics": m.queueSnapshot(now),
		"health": map[string]uint64{"perf_lost": m.perfLost.Load(), "kernel_output_errors": m.outputErrors.Load(),
			"tracking_errors": m.trackingErrors.Load(), "unattributed_events": m.unattributed.Load(),
			"pending_queue_dropped": m.queueDropped.Load(), "series_dropped": m.seriesDropped.Load(), "metadata_errors": m.metadataErrors.Load()}})
}

func podLabels(pod Identity) string {
	return "namespace=" + strconv.Quote(pod.Namespace) + ",pod=" + strconv.Quote(pod.Pod) + ",pod_uid=" + strconv.Quote(pod.PodUID) + ",node=" + strconv.Quote(pod.Node) + ",node_uid=" + strconv.Quote(pod.NodeUID)
}
func serviceLabels(service ServiceIdentity) string {
	return ",service_namespace=" + strconv.Quote(service.Namespace) + ",service=" + strconv.Quote(service.Name) + ",service_uid=" + strconv.Quote(service.UID) + ",service_match=" + strconv.Quote(service.Match)
}

func (m *Monitor) Prometheus(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	if m.detector != nil {
		m.detector.Prometheus(w)
	}
	now := time.Now()
	pods, updated, cgroups := m.metadata.Pods()
	fmt.Fprintf(w, "# TYPE bpfgo_metadata_age_seconds gauge\nbpfgo_metadata_age_seconds %g\nbpfgo_mapped_cgroups %d\n", now.Sub(updated).Seconds(), cgroups)
	for name, value := range map[string]uint64{"perf_lost": m.perfLost.Load(), "kernel_output_errors": m.outputErrors.Load(), "tracking_errors": m.trackingErrors.Load(), "unattributed_events": m.unattributed.Load(), "pending_queue_dropped": m.queueDropped.Load(), "series_dropped": m.seriesDropped.Load(), "metadata_errors": m.metadataErrors.Load()} {
		fmt.Fprintf(w, "# TYPE bpfgo_tcp_%s_total counter\nbpfgo_tcp_%s_total %d\n", name, name, value)
	}
	for _, pod := range pods {
		fmt.Fprintf(w, "bpfgo_pod_info{%s,phase=%q} 1\n", podLabels(pod), pod.Phase)
	}
	for _, name := range []string{"connect_attempts", "connect_errors", "connections", "connect_failures"} {
		fmt.Fprintf(w, "# TYPE bpfgo_tcp_%s_total counter\n", name)
	}
	fmt.Fprintln(w, "# TYPE bpfgo_tcp_connect_duration_seconds histogram\n# TYPE bpfgo_tcp_connections_per_second gauge\n# TYPE bpfgo_tcp_connect_attempts_per_second gauge")
	m.mu.Lock()
	defer m.mu.Unlock()
	queue := m.queueSnapshot(now)
	fmt.Fprintf(w, "# TYPE bpfgo_pending_events gauge\nbpfgo_pending_events %d\n# TYPE bpfgo_pending_oldest_seconds gauge\nbpfgo_pending_oldest_seconds %g\n", queue.Depth, queue.OldestSeconds)
	for name, value := range map[string]uint64{"enqueued": m.queue.Total.Enqueued, "resolved": m.queue.Total.Resolved, "expired": m.queue.Total.Expired, "overflow": m.queue.Total.Overflow} {
		fmt.Fprintf(w, "# TYPE bpfgo_pending_%s_total counter\nbpfgo_pending_%s_total %d\n", name, name, value)
	}
	series := make([]*Series, 0, len(m.series))
	for _, s := range m.series {
		series = append(series, s)
	}
	sort.Slice(series, func(i, j int) bool {
		return series[i].Identity.PodUID+series[i].Service.UID+series[i].Service.Match < series[j].Identity.PodUID+series[j].Service.UID+series[j].Service.Match
	})
	// Inventory alone is present before a Pod creates its first connection.
	for _, s := range series {
		labels := podLabels(s.Identity) + serviceLabels(s.Service)
		fmt.Fprintf(w, "bpfgo_tcp_connect_attempts_total{%s} %d\nbpfgo_tcp_connect_errors_total{%s} %d\n", labels, s.Attempts, labels, s.Errors)
		fmt.Fprintf(w, "bpfgo_tcp_connections_total{%s,direction=\"outbound\"} %d\nbpfgo_tcp_connections_total{%s,direction=\"inbound\"} %d\n", labels, s.Established, labels, s.Accepted)
		for reason, count := range s.ErrorReasons {
			fmt.Fprintf(w, "bpfgo_tcp_connect_failures_total{%s,reason=%q} %d\n", labels, reason, count)
		}
		for i, bound := range bounds {
			fmt.Fprintf(w, "bpfgo_tcp_connect_duration_seconds_bucket{%s,le=%q} %d\n", labels, strconv.FormatFloat(bound, 'g', -1, 64), s.Buckets[i])
		}
		fmt.Fprintf(w, "bpfgo_tcp_connect_duration_seconds_bucket{%s,le=\"+Inf\"} %d\nbpfgo_tcp_connect_duration_seconds_sum{%s} %g\nbpfgo_tcp_connect_duration_seconds_count{%s} %d\n", labels, s.DurationCount, labels, s.DurationSum, labels, s.DurationCount)
		out, in, attempts := rates(s, now)
		fmt.Fprintf(w, "bpfgo_tcp_connections_per_second{%s,direction=\"outbound\"} %g\nbpfgo_tcp_connections_per_second{%s,direction=\"inbound\"} %g\nbpfgo_tcp_connect_attempts_per_second{%s} %g\n", labels, out, labels, in, labels, attempts)
	}
}

func ParseIP(family uint16, address [16]byte) netip.Addr {
	if family == 2 {
		return netip.AddrFrom4([4]byte(address[:4]))
	}
	return netip.AddrFrom16(address).Unmap()
}
