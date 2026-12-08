package groupdetector

import (
	"encoding/json"
	"fmt"
	"math"
	"net/http"
	"sort"
	"strconv"
	"sync"
	"time"
)

type Member struct {
	Pod       string            `json:"pod"`
	UID       string            `json:"pod_uid"`
	Namespace string            `json:"namespace"`
	Node      string            `json:"node"`
	NodeUID   string            `json:"node_uid"`
	Signature string            `json:"replica_signature"`
	Labels    map[string]string `json:"-"`
	Mapped    bool              `json:"cgroup_mapped"`
}
type Service struct {
	Name        string          `json:"name"`
	Namespace   string          `json:"namespace"`
	UID         string          `json:"uid"`
	InboundPods map[string]bool `json:"-"`
}
type Inventory struct {
	Members  []Member
	Services []Service
}
type Counts struct {
	Attempts           uint64  `json:"attempts"`
	Established        uint64  `json:"established"`
	Accepted           uint64  `json:"accepted"`
	Errors             uint64  `json:"errors"`
	DurationSumSeconds float64 `json:"duration_sum_seconds"`
}
type Observation struct {
	PodUID, ServiceUID string
	Kind               uint8 // 1 attempt, 2 established, 3 error, 4 accept (TCP event ABI)
	Duration           time.Duration
	When               time.Time
}
type PodWindow struct {
	Member
	Counts
	ConnectionRate float64  `json:"connections_per_second"`
	AttemptRate    float64  `json:"attempts_per_second"`
	ErrorRatio     *float64 `json:"error_ratio"`
	MeanMS         *float64 `json:"connect_mean_ms"`
}
type Deviation struct {
	Pod           string   `json:"pod"`
	UID           string   `json:"pod_uid"`
	Value         *float64 `json:"value"`
	Delta         *float64 `json:"delta"`
	RelativeDelta *float64 `json:"relative_delta"`
	Score         *float64 `json:"threshold_score"`
	Samples       uint64   `json:"samples"`
	State         string   `json:"state"`
	Consecutive   int      `json:"consecutive_windows"`
}
type Comparison struct {
	Metric       string      `json:"metric"`
	Unit         string      `json:"unit"`
	Reference    *float64    `json:"reference_median"`
	GroupAverage *float64    `json:"reynolds_average"`
	MAD          *float64    `json:"mad"`
	Threshold    *float64    `json:"deviation_threshold"`
	State        string      `json:"state"`
	Reason       string      `json:"reason,omitempty"`
	Values       []Deviation `json:"values"`
}
type OrbitResult struct {
	ID          string             `json:"id"`
	Service     Service            `json:"service"`
	Direction   string             `json:"direction"`
	Edges       []Edge             `json:"edges"`
	Members     []PodWindow        `json:"members"`
	Comparisons []Comparison       `json:"comparisons"`
	CommonMode  []CommonComparison `json:"common_mode"`
}
type GroupResult struct {
	Name         string        `json:"name"`
	State        string        `json:"state"`
	Group        Group         `json:"group"`
	Slots        []Member      `json:"slots"`
	NodeOrbits   [][]string    `json:"node_orbits"`
	Dependencies []OrbitResult `json:"dependency_orbits"`
}
type Report struct {
	State          string        `json:"state"`
	Reason         string        `json:"reason,omitempty"`
	Reliable       bool          `json:"reliable"`
	ObservedAt     time.Time     `json:"observed_at"`
	WindowStart    time.Time     `json:"window_start"`
	WindowEnd      time.Time     `json:"window_end"`
	ElapsedSeconds float64       `json:"elapsed_seconds"`
	Sequence       uint64        `json:"window_sequence"`
	Config         Config        `json:"config"`
	Groups         []GroupResult `json:"groups"`
}
type key struct{ Pod, Service, Direction string }
type topology struct {
	spec     ReplicaGroup
	group    Group
	members  []Member
	services []Service
	orbits   [][]Edge
}
type Engine struct {
	mu              sync.Mutex
	config          Config
	topology        []topology
	signature       string
	invalid         string
	start, lastTick time.Time
	counts          map[key]Counts
	streak          map[string]int
	badWindow       bool
	healthy         bool
	lastLoss        uint64
	report          Report
}

func New(c Config) (*Engine, error) {
	if err := c.Validate(); err != nil {
		return nil, err
	}
	return &Engine{config: c, invalid: "inventory unavailable", counts: map[key]Counts{}, streak: map[string]int{}, report: Report{State: "warming_up", Config: c, Groups: []GroupResult{}}}, nil
}

func build(c Config, inventory Inventory) ([]topology, string) {
	result := []topology{}
	used := map[string]bool{}
	for _, spec := range c.Groups {
		t := topology{spec: spec}
		for _, m := range inventory.Members {
			if m.Namespace != spec.Namespace {
				continue
			}
			match := true
			for k, v := range spec.Selector {
				actual, exists := m.Labels[k]
				if !exists || actual != v {
					match = false
				}
			}
			if match {
				t.members = append(t.members, m)
			}
		}
		if len(t.members) != spec.Replicas {
			return nil, fmt.Sprintf("%s: expected %d Running Pods, found %d", spec.Name, spec.Replicas, len(t.members))
		}
		sort.Slice(t.members, func(i, j int) bool { return t.members[i].UID < t.members[j].UID })
		pods, colors := []string{}, []string{}
		for _, m := range t.members {
			if used[m.UID] {
				return nil, "replica groups overlap"
			}
			used[m.UID] = true
			if m.Signature == "" || !m.Mapped {
				return nil, spec.Name + ": Pod revision/image or cgroup identity unavailable"
			}
			pods = append(pods, "pod:"+m.UID)
			colors = append(colors, m.Namespace+"/"+m.NodeUID+"/"+m.Signature)
		}
		edges := []Edge{}
		for _, dep := range spec.Dependencies {
			var service Service
			for _, s := range inventory.Services {
				if s.Namespace == spec.Namespace && s.Name == dep.Service {
					service = s
				}
			}
			if service.UID == "" {
				return nil, spec.Name + ": dependency Service missing: " + dep.Service
			}
			t.services = append(t.services, service)
			for _, member := range t.members {
				e := Edge{From: "pod:" + member.UID, To: "service:" + service.UID, Kind: dep.Direction}
				if dep.Direction == "inbound" {
					if !service.InboundPods[member.UID] {
						return nil, spec.Name + ": incoming EndpointSlice membership absent or ambiguous"
					}
					e.From, e.To = e.To, e.From
				}
				edges = append(edges, e)
			}
		}
		t.group, _ = Generate(spec.Replicas, spec.Generators)
		var err error
		t.orbits, err = t.group.EdgeOrbits(pods, colors, edges)
		if err != nil {
			return nil, spec.Name + ": " + err.Error()
		}
		result = append(result, t)
	}
	return result, ""
}

// UpdateInventory resets the complete window and confirmation state when Pod
// UID, revision, Node or Service UID changes. A faulty Pod is never removed
// merely because it produced no events.
func (e *Engine) UpdateInventory(inventory Inventory, now time.Time) {
	top, invalid := build(e.config, inventory)
	identities := []any{invalid}
	for _, t := range top {
		identities = append(identities, t.members, t.services)
	}
	encoded, _ := json.Marshal(identities)
	e.mu.Lock()
	defer e.mu.Unlock()
	if string(encoded) == e.signature {
		return
	}
	e.signature, e.topology, e.invalid = string(encoded), top, invalid
	e.start = now
	e.counts = map[key]Counts{}
	e.streak = map[string]int{}
	e.badWindow = false
	e.report = Report{State: "warming_up", Reason: "collecting a complete stable window", Config: e.config, Sequence: e.report.Sequence, WindowStart: now.UTC(), Groups: []GroupResult{}}
	if invalid != "" {
		e.report.State = "invalid_topology"
		e.report.Reason = invalid
	}
	// Expose the explicit group and its orbits even before the first full window.
	if invalid == "" {
		e.report.Groups = e.evaluate(1, false)
	}
}

func (e *Engine) Observe(o Observation) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.invalid != "" || e.start.IsZero() {
		return
	}
	direction := "outbound"
	if o.Kind == 4 {
		direction = "inbound"
	}
	known := false
	for _, t := range e.topology {
		for _, m := range t.members {
			if m.UID != o.PodUID {
				continue
			}
			for i, d := range t.spec.Dependencies {
				if d.Direction == direction && t.services[i].UID == o.ServiceUID {
					known = true
				}
			}
		}
	}
	if !known {
		return
	}
	if o.When.Before(e.start) {
		e.badWindow = true
		return
	}
	k := key{o.PodUID, o.ServiceUID, direction}
	c := e.counts[k]
	switch o.Kind {
	case 1:
		c.Attempts++
	case 2:
		c.Established++
		c.DurationSumSeconds += o.Duration.Seconds()
	case 3:
		c.Errors++
	case 4:
		c.Accepted++
	}
	e.counts[k] = c
}

// Tick is called by the collector, never by HTTP readers. Intervals use Go's
// monotonic clock and do not overlap; repeated scrapes cannot confirm an alert.
func (e *Engine) Tick(now time.Time, healthy bool, lossTotal uint64) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if !healthy || lossTotal != e.lastLoss {
		e.badWindow = true
	}
	e.lastLoss, e.healthy, e.lastTick = lossTotal, healthy, now
	if e.invalid != "" || e.start.IsZero() {
		return
	}
	elapsed := now.Sub(e.start).Seconds()
	if elapsed < float64(e.config.WindowSeconds) {
		return
	}
	valid := !e.badWindow && elapsed < 1.5*float64(e.config.WindowSeconds)
	groups := e.evaluate(elapsed, valid)
	state := "normal"
	for _, g := range groups {
		state = worse(state, g.State)
	}
	reason := ""
	if !valid {
		state = "telemetry_degraded"
		reason = "loss, stale metadata, late attribution or collector gap in this window"
		e.streak = map[string]int{}
	}
	e.report = Report{State: state, Reason: reason, Reliable: valid, WindowStart: e.start.UTC(), WindowEnd: now.UTC(), ElapsedSeconds: elapsed, Sequence: e.report.Sequence + 1, Config: e.config, Groups: groups}
	e.start = now
	e.counts = map[key]Counts{}
	e.badWindow = false
}

func worse(a, b string) string {
	priority := map[string]int{"normal": 0, "insufficient_data": 1, "partial": 1, "suspect": 2, "anomalous": 3, "telemetry_degraded": 4}
	if priority[b] > priority[a] {
		return b
	}
	return a
}
func ptr(v float64) *float64 { return &v }
func median(values []float64) float64 {
	v := append([]float64(nil), values...)
	sort.Float64s(v)
	if len(v)%2 == 1 {
		return v[len(v)/2]
	}
	return (v[len(v)/2-1] + v[len(v)/2]) / 2
}

func (e *Engine) evaluate(seconds float64, valid bool) []GroupResult {
	results := []GroupResult{}
	for _, t := range e.topology {
		result := GroupResult{Name: t.spec.Name, State: "normal", Group: t.group, Slots: t.members, NodeOrbits: [][]string{}, Dependencies: []OrbitResult{}}
		for _, orbit := range t.group.Orbits() {
			uids := []string{}
			for _, i := range orbit {
				uids = append(uids, t.members[i].UID)
			}
			result.NodeOrbits = append(result.NodeOrbits, uids)
		}
		assessed, missing := 0, 0
		for _, edges := range t.orbits {
			first := edges[0]
			serviceVertex := first.To
			if first.Kind == "inbound" {
				serviceVertex = first.From
			}
			var service Service
			for _, s := range t.services {
				if "service:"+s.UID == serviceVertex {
					service = s
				}
			}
			orbit := OrbitResult{Service: service, Direction: first.Kind, Edges: edges, Members: []PodWindow{}, Comparisons: []Comparison{}}
			for _, m := range t.members {
				for _, edge := range edges {
					if edge.From != "pod:"+m.UID && edge.To != "pod:"+m.UID {
						continue
					}
					c := e.counts[key{m.UID, service.UID, first.Kind}]
					p := PodWindow{Member: m, Counts: c, ConnectionRate: float64(c.Established) / seconds, AttemptRate: float64(c.Attempts) / seconds}
					if first.Kind == "inbound" {
						p.ConnectionRate = float64(c.Accepted) / seconds
					}
					if c.Established+c.Errors > 0 {
						p.ErrorRatio = ptr(float64(c.Errors) / float64(c.Established+c.Errors))
					}
					if c.Established > 0 {
						p.MeanMS = ptr(1000 * c.DurationSumSeconds / float64(c.Established))
					}
					orbit.Members = append(orbit.Members, p)
				}
			}
			orbit.ID = t.spec.Name + "/" + first.Kind + "/" + service.UID + "/" + orbit.Members[0].UID
			metrics := []string{"connection_rate"}
			if first.Kind == "outbound" {
				metrics = append(metrics, "attempt_rate", "error_ratio", "connect_mean_ms")
			}
			for _, metric := range metrics {
				comparison := e.compare(t, orbit, metric, valid)
				if comparison.State == "insufficient_data" {
					missing++
				} else {
					assessed++
				}
				result.State = worse(result.State, comparison.State)
				orbit.Comparisons = append(orbit.Comparisons, comparison)
				if limit, enabled := e.config.CommonLimits[metric]; enabled && orbit.Direction == "outbound" {
					common := e.compareCommon(orbit, metric, limit, valid)
					result.State = worse(result.State, common.State)
					orbit.CommonMode = append(orbit.CommonMode, common)
				}
			}
			result.Dependencies = append(result.Dependencies, orbit)
		}
		if missing > 0 && assessed > 0 && result.State == "insufficient_data" {
			result.State = "partial"
		}
		results = append(results, result)
	}
	return results
}

func (e *Engine) compare(t topology, orbit OrbitResult, metric string, valid bool) Comparison {
	c := Comparison{Metric: metric, State: "normal", Values: []Deviation{}, Unit: "connections/second"}
	floor, highOnly := e.config.RateFloor, false
	if metric == "error_ratio" {
		floor, highOnly, c.Unit = e.config.ErrorRatioFloor, true, "fraction"
	}
	if metric == "connect_mean_ms" {
		floor, highOnly, c.Unit = e.config.LatencyFloorMS, true, "milliseconds"
	}
	values, projected := []float64{}, make([]float64, len(t.members))
	enough := valid && len(orbit.Members) >= 3
	var events uint64
	for _, p := range orbit.Members {
		d := Deviation{Pod: p.Pod, UID: p.UID, State: "insufficient_data"}
		switch metric {
		case "connection_rate":
			d.Value = ptr(p.ConnectionRate)
			d.Samples = p.Established
			if orbit.Direction == "inbound" {
				d.Samples = p.Accepted
			}
		case "attempt_rate":
			d.Value, d.Samples = ptr(p.AttemptRate), p.Attempts
		case "error_ratio":
			d.Value, d.Samples = p.ErrorRatio, p.Established+p.Errors
		case "connect_mean_ms":
			d.Value, d.Samples = p.MeanMS, p.Established
		}
		events += d.Samples
		if d.Value == nil || (highOnly && d.Samples < e.config.MinSamples) {
			enough = false
		}
		if d.Value != nil {
			values = append(values, *d.Value)
			for i, m := range t.members {
				if m.UID == p.UID {
					projected[i] = *d.Value
				}
			}
		}
		c.Values = append(c.Values, d)
	}
	if !highOnly && events < e.config.MinOrbitEvents {
		enough = false
	}
	if !enough {
		c.State, c.Reason = "insufficient_data", "requires complete telemetry, at least 3 orbit members and the configured sample counts"
		for _, p := range orbit.Members {
			delete(e.streak, orbit.ID+"/"+metric+"/"+p.UID+"/high")
			delete(e.streak, orbit.ID+"/"+metric+"/"+p.UID+"/low")
		}
		return c
	}
	reference := median(values)
	diffs := []float64{}
	for _, v := range values {
		diffs = append(diffs, math.Abs(v-reference))
	}
	mad := median(diffs)
	threshold := math.Max(floor, math.Max(e.config.RelativeThreshold*math.Abs(reference), e.config.MADMultiplier*1.4826*mad))
	projection := t.group.Project(projected)
	for i, m := range t.members {
		if m.UID == orbit.Members[0].UID {
			c.GroupAverage = ptr(projection[i])
		}
	}
	c.Reference, c.MAD, c.Threshold = ptr(reference), ptr(mad), ptr(threshold)
	for i := range c.Values {
		d := &c.Values[i]
		delta := *d.Value - reference
		d.Delta, d.Score, d.State = ptr(delta), ptr(math.Abs(delta)/threshold), "normal"
		if reference != 0 {
			d.RelativeDelta = ptr(delta / math.Abs(reference))
		}
		base := orbit.ID + "/" + metric + "/" + d.UID + "/"
		if math.Abs(delta) > threshold && (!highOnly || delta > 0) {
			direction, other := "high", "low"
			if delta < 0 {
				direction, other = other, direction
			}
			delete(e.streak, base+other)
			e.streak[base+direction]++
			d.Consecutive = e.streak[base+direction]
			d.State = "suspect"
			if d.Consecutive >= e.config.ConfirmWindows {
				d.State = "anomalous"
			}
			c.State = worse(c.State, d.State)
		} else {
			delete(e.streak, base+"high")
			delete(e.streak, base+"low")
		}
	}
	return c
}

func (e *Engine) reportLocked(now time.Time) Report {
	r := e.report
	r.ObservedAt = now.UTC()
	if !e.healthy || e.badWindow || now.Sub(e.lastTick) > 10*time.Second {
		r.Reliable = false
		if e.invalid == "" {
			r.State, r.Reason = "telemetry_degraded", "collector unavailable or metadata stale"
		}
	}
	return r
}
func (e *Engine) JSON(w http.ResponseWriter, _ *http.Request) {
	e.mu.Lock()
	defer e.mu.Unlock()
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(e.reportLocked(time.Now()))
}
func (e *Engine) Prometheus(w http.ResponseWriter) {
	e.mu.Lock()
	defer e.mu.Unlock()
	r := e.reportLocked(time.Now())
	fmt.Fprintln(w, "# TYPE bpfgo_group_window_valid gauge\n# TYPE bpfgo_group_reference gauge\n# TYPE bpfgo_group_member_value gauge\n# TYPE bpfgo_group_deviation_score gauge\n# TYPE bpfgo_group_anomaly gauge\n# TYPE bpfgo_group_order gauge\n# TYPE bpfgo_group_common_anomaly gauge\n# TYPE bpfgo_group_common_eligible gauge")
	ready := 0
	if r.Reliable {
		ready = 1
	}
	fmt.Fprintf(w, "bpfgo_group_window_valid %d\n", ready)
	for _, g := range r.Groups {
		fmt.Fprintf(w, "bpfgo_group_order{group=%q} %d\n", g.Name, len(g.Group.Elements))
		for _, o := range g.Dependencies {
			for _, c := range o.CommonMode {
				labels := "group=" + strconv.Quote(g.Name) + ",orbit=" + strconv.Quote(o.ID) + ",service=" + strconv.Quote(o.Service.Name) + ",metric=" + strconv.Quote(c.Metric)
				alert, eligible := 0, 0
				if r.Reliable && c.State != "insufficient_data" {
					eligible = 1
				}
				if r.Reliable && c.State == "anomalous" {
					alert = 1
				}
				fmt.Fprintf(w, "bpfgo_group_common_anomaly{%s} %d\nbpfgo_group_common_eligible{%s} %d\n", labels, alert, labels, eligible)
			}
			for _, c := range o.Comparisons {
				labels := "group=" + strconv.Quote(g.Name) + ",orbit=" + strconv.Quote(o.ID) + ",service=" + strconv.Quote(o.Service.Name) + ",service_uid=" + strconv.Quote(o.Service.UID) + ",direction=" + strconv.Quote(o.Direction) + ",metric=" + strconv.Quote(c.Metric)
				if r.Reliable && c.Reference != nil {
					fmt.Fprintf(w, "bpfgo_group_reference{%s} %g\n", labels, *c.Reference)
				}
				for _, d := range c.Values {
					memberLabels := labels + ",pod=" + strconv.Quote(d.Pod) + ",pod_uid=" + strconv.Quote(d.UID)
					alert := 0
					if r.Reliable && d.State == "anomalous" {
						alert = 1
					}
					fmt.Fprintf(w, "bpfgo_group_anomaly{%s} %d\n", memberLabels, alert)
					if r.Reliable && d.Value != nil {
						fmt.Fprintf(w, "bpfgo_group_member_value{%s} %g\n", memberLabels, *d.Value)
					}
					if r.Reliable && d.Score != nil {
						fmt.Fprintf(w, "bpfgo_group_deviation_score{%s} %g\n", memberLabels, *d.Score)
					}
				}
			}
		}
	}
}

// Only used for stable display/order in tests and diagnostic tools.
func (r Report) AlertPods() []string {
	set := map[string]bool{}
	if r.Reliable {
		for _, g := range r.Groups {
			for _, o := range g.Dependencies {
				for _, common := range o.CommonMode {
					if common.State == "anomalous" {
						for _, member := range o.Members {
							set[member.UID] = true
						}
					}
				}
				for _, c := range o.Comparisons {
					for _, d := range c.Values {
						if d.State == "anomalous" {
							set[d.UID] = true
						}
					}
				}
			}
		}
	}
	result := []string{}
	for uid := range set {
		result = append(result, uid)
	}
	sort.Strings(result)
	return result
}
