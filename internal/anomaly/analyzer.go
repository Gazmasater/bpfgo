// Package anomaly compares independent, service, and orbit model allocation.
// It consumes the same collector windows; it never receives experiment labels.
package anomaly

import (
	"bpfgo/internal/metrics"
	"bpfgo/internal/symmetry"
	"bpfgo/internal/topology"
	"fmt"
	"math"
	"slices"
	"unsafe"
)

type Moment struct {
	Mean, Variance float64
	N              uint64
}

func (m *Moment) Update(x float64) {
	if m.N == 0 {
		m.Mean = x
		m.N = 1
		return
	}
	d := x - m.Mean
	m.Mean += .1 * d
	m.Variance = .9 * (m.Variance + .1*d*d)
	m.N++
}

type Model [3]Moment
type Row struct {
	Scope  string     `json:"scope"`
	ID     string     `json:"id"`
	Values [3]float64 `json:"values"` // latency ms, error fraction, attempts/s
	Valid  [3]bool    `json:"valid"`  // invalid zero values are not measurements
	State  string     `json:"state"`
}
type Result struct {
	Sequence     int        `json:"sequence"`
	Reliable     bool       `json:"reliable"`
	ServiceAlert bool       `json:"service_alert"`
	CommonAlert  bool       `json:"common_alert"`
	Localization bool       `json:"localization_supported"`
	Affected     []int      `json:"affected"`
	Missing      []int      `json:"missing"`
	Rows         []Row      `json:"rows"`
	Residuals    []Residual `json:"residuals,omitempty"` // Graph.Pods order; includes normal Pods
}

// Delta + the referenced row reconstructs each valid feature (float tolerance).
// If the reference is invalid its value is zero and Delta carries the value.
type Residual struct {
	Group int        `json:"group"`
	Delta [3]float64 `json:"delta"`
	Valid [3]bool    `json:"valid"`
}
type Analyzer struct {
	mode    string
	graph   topology.Graph // shared immutable topology, reported separately
	groups  [][]int
	models  []Model
	streak  [][3]uint8
	common  [][2]uint8
	values  []metrics.Vector
	scratch []float64
	min     uint64
	last    int
	result  Result
}

func New(mode string, graph topology.Graph, min uint64) (*Analyzer, error) {
	if mode != "individual" && mode != "service" && mode != "service-residual" && mode != "orbits" {
		return nil, fmt.Errorf("unknown mode")
	}
	if min == 0 || len(graph.Pods) == 0 {
		return nil, fmt.Errorf("empty topology or sample minimum")
	}
	seen := map[string]bool{}
	for _, p := range graph.Pods {
		if p.UID == "" || p.Service == "" || seen[p.UID] {
			return nil, fmt.Errorf("invalid Pod identity")
		}
		seen[p.UID] = true
	}
	var orbits [][]int
	if mode == "orbits" {
		var err error
		orbits, err = symmetry.Orbits(graph)
		if err != nil {
			return nil, err
		}
	}
	a := &Analyzer{mode: mode, graph: graph, min: min}
	n := len(graph.Pods)
	if mode == "individual" {
		for i := 0; i < n; i++ {
			a.groups = append(a.groups, []int{i})
		}
	} else if mode == "orbits" {
		a.groups = orbits
	} else {
		index := map[string]int{}
		for i, p := range graph.Pods {
			j, ok := index[p.Service]
			if !ok {
				j = len(a.groups)
				index[p.Service] = j
				a.groups = append(a.groups, nil)
			}
			a.groups[j] = append(a.groups[j], i)
		}
	}
	a.models = make([]Model, len(a.groups))
	a.common = make([][2]uint8, len(a.groups))
	if mode == "service" {
		a.streak = make([][3]uint8, len(a.groups))
	} else {
		a.streak = make([][3]uint8, n)
	}
	if mode == "orbits" || mode == "service-residual" {
		a.values = make([]metrics.Vector, n)
		a.scratch = make([]float64, 0, n)
	}
	rows := len(a.groups)
	if mode == "orbits" || mode == "service-residual" {
		rows += n
	}
	a.result = Result{Localization: mode != "service", Affected: make([]int, 0, n), Missing: make([]int, 0, n), Rows: make([]Row, 0, rows)}
	if mode == "orbits" || mode == "service-residual" {
		a.result.Residuals = make([]Residual, n)
	}
	return a, nil
}
func (a *Analyzer) Reset()          { clear(a.models); clear(a.streak); clear(a.common); a.last = 0 }
func (a *Analyzer) ModelBytes() int { return len(a.models) * int(unsafe.Sizeof(Model{})) }
func (a *Analyzer) StateBytes() int {
	n := int(unsafe.Sizeof(*a)) + cap(a.models)*int(unsafe.Sizeof(Model{})) + cap(a.streak)*3 + cap(a.common)*2 + cap(a.values)*int(unsafe.Sizeof(metrics.Vector{})) + cap(a.scratch)*8
	n += cap(a.result.Affected)*int(unsafe.Sizeof(int(0))) + cap(a.result.Missing)*int(unsafe.Sizeof(int(0))) + cap(a.result.Rows)*int(unsafe.Sizeof(Row{})) + cap(a.groups)*int(unsafe.Sizeof([]int{}))
	n += cap(a.result.Residuals) * int(unsafe.Sizeof(Residual{}))
	for _, g := range a.groups {
		n += cap(g) * int(unsafe.Sizeof(int(0)))
	}
	return n // payload/capacity accounting; excludes allocator rounding and shared topology
}
func threshold(m Moment, k int) float64 {
	if k == 0 {
		return math.Max(20, m.Mean+3.5*math.Sqrt(m.Variance))
	}
	if k == 1 {
		return math.Max(.1, m.Mean+3.5*math.Sqrt(m.Variance))
	}
	return math.Max(1, math.Max(.5*math.Abs(m.Mean), 3.5*math.Sqrt(m.Variance)))
}
func breach(m Moment, k int, x float64) bool {
	if k == 2 {
		return m.N > 0 && math.Abs(x-m.Mean) > threshold(m, k)
	}
	return x > threshold(m, k)
}
func advance(s *uint8, b bool) {
	if !b {
		*s = 0
	} else if *s < 2 {
		*s++
	}
}
func row(scope, id string, v metrics.Vector, state string) Row {
	return Row{Scope: scope, ID: id, State: state, Values: v.Value, Valid: v.Valid}
}
func median(v []float64) float64 {
	slices.Sort(v)
	n := len(v)
	if n%2 == 1 {
		return v[n/2]
	}
	return (v[n/2-1] + v[n/2]) / 2
}

// Step returns storage owned by the analyzer, valid until the next call.
// Consecutive evidence only advances on new, contiguous, reliable windows.
func (a *Analyzer) Step(w metrics.Window) *Result {
	if w.Sequence == a.last && a.last != 0 {
		return &a.result
	}
	if w.Sequence <= 0 || (a.last != 0 && w.Sequence != a.last+1) {
		clear(a.streak)
		clear(a.common)
	}
	a.last = w.Sequence
	r := &a.result
	r.Sequence = w.Sequence
	r.Reliable = w.Reliable && len(w.Counts) == len(a.graph.Pods) && w.Seconds > 0
	r.ServiceAlert = false
	r.CommonAlert = false
	r.Rows = r.Rows[:0]
	r.Affected = r.Affected[:0]
	r.Missing = r.Missing[:0]
	clear(r.Residuals)
	if !r.Reliable {
		clear(a.streak)
		clear(a.common)
		for i := range a.graph.Pods {
			r.Missing = append(r.Missing, i)
		}
		return r
	}
	if a.mode == "orbits" || a.mode == "service-residual" {
		for i, c := range w.Counts {
			a.values[i] = metrics.Features(c, w.Seconds, a.min)
		}
	}
	commonConfirmed := [2]bool{true, true}
	for gi, group := range a.groups {
		if a.mode == "service" {
			c := metrics.Counts{}
			for _, i := range group {
				c = metrics.Add(c, w.Counts[i])
			}
			v := metrics.Features(c, w.Seconds, a.min*uint64(len(group)))
			state := "normal"
			bad, ready := false, v.Valid[1]
			for k, x := range v.Value {
				b := v.Valid[k] && breach(a.models[gi][k], k, x)
				advance(&a.streak[gi][k], b)
				if a.streak[gi][k] >= 2 {
					bad = true
				} else if b {
					state = "suspect"
				}
				if v.Valid[k] && !b {
					a.models[gi][k].Update(x)
				}
			}
			if !ready {
				state = "insufficient_data"
				r.Missing = append(r.Missing, group...)
			}
			if bad {
				state = "anomalous"
				r.ServiceAlert = true
				if a.mode == "individual" {
					r.Affected = append(r.Affected, group[0])
				}
			}
			id, scope := a.graph.Pods[group[0]].Service, "service"
			if a.mode == "individual" {
				id, scope = a.graph.Pods[group[0]].UID, "pod"
			}
			r.Rows = append(r.Rows, row(scope, id, v, state))
			continue
		}
		// Identical detector and update policy for individual, Service-residual,
		// and orbit modes. Only the partition/model assignment differs.
		ref := metrics.Vector{}
		thresholds := [3]float64{}
		common := [2]bool{true, true}
		singleBreach := [3]bool{}
		// A singleton median is the observation and its MAD is zero. Avoid
		// sorting/copying it; the detector below is still shared by all modes.
		if len(group) == 1 {
			ref = metrics.Features(w.Counts[group[0]], w.Seconds, a.min)
		} else {
			for k := 0; k < 3; k++ {
				a.scratch = a.scratch[:0]
				for _, i := range group {
					if a.values[i].Valid[k] {
						a.scratch = append(a.scratch, a.values[i].Value[k])
					}
				}
				if len(a.scratch) == len(group) {
					ref.Valid[k] = true
					ref.Value[k] = median(a.scratch)
				}
				if ref.Valid[k] {
					for j := range a.scratch {
						a.scratch[j] = math.Abs(a.scratch[j] - ref.Value[k])
					}
					mad := median(a.scratch)
					floor := 1.
					if k == 1 {
						floor = .05
					}
					thresholds[k] = math.Max(floor, math.Max(.5*math.Abs(ref.Value[k]), 3.5*1.4826*mad))
				}
			}
		}
		for _, i := range group {
			v := ref
			if len(group) > 1 {
				v = a.values[i]
			}
			state := "normal"
			bad := false
			if !v.Valid[1] {
				r.Missing = append(r.Missing, i)
				state = "insufficient_data"
			}
			for k, x := range v.Value {
				absolute := v.Valid[k] && breach(a.models[gi][k], k, x)
				if len(group) == 1 {
					singleBreach[k] = absolute
				}
				peer := false
				if len(group) >= 3 && ref.Valid[k] {
					delta := x - ref.Value[k]
					if k == 2 {
						delta = math.Abs(delta)
					}
					peer = delta > thresholds[k]
				}
				advance(&a.streak[i][k], absolute || peer)
				if k < 2 {
					common[k] = common[k] && v.Valid[k] && absolute
				}
				if a.streak[i][k] >= 2 {
					bad = true
				} else if absolute || peer {
					state = "suspect"
				}
			}
			if bad {
				state = "anomalous"
				r.Affected = append(r.Affected, i)
				r.ServiceAlert = true
			}
			if a.mode == "individual" || state != "normal" {
				r.Rows = append(r.Rows, row("pod", a.graph.Pods[i].UID, v, state))
			}
			if a.mode != "individual" {
				d := Residual{Group: gi, Valid: v.Valid}
				for k := range d.Delta {
					if v.Valid[k] {
						d.Delta[k] = v.Value[k] - ref.Value[k]
					}
				}
				r.Residuals[i] = d
			}
		}
		state := "normal"
		for k := 0; k < 2; k++ {
			advance(&a.common[gi][k], common[k])
			commonConfirmed[k] = commonConfirmed[k] && a.common[gi][k] >= 2
			if a.common[gi][k] >= 2 {
				r.CommonAlert = true
				state = "anomalous"
			}
		}
		for k, x := range ref.Value {
			bad := singleBreach[k]
			if len(group) != 1 {
				bad = breach(a.models[gi][k], k, x)
			}
			if ref.Valid[k] && !bad {
				a.models[gi][k].Update(x)
			}
		}
		if a.mode != "individual" {
			r.Rows = append(r.Rows, row("reference", a.graph.Pods[group[0]].UID, ref, state))
		}
	}
	if a.mode != "service" {
		// Same common-mode rule for every localizing mode: the SAME absolute
		// latency/error feature is confirmed across ALL monitored Pods.
		r.CommonAlert = commonConfirmed[0] || commonConfirmed[1]
	}
	return r
}
