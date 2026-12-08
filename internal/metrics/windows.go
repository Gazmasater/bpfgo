// Package metrics is the common window input contract for every analyzer.
package metrics

import "bpfgo/internal/topology"

type Counts struct {
	Attempts    uint64  `json:"attempts"`
	Established uint64  `json:"established"`
	Errors      uint64  `json:"errors"`
	DurationSum float64 `json:"duration_sum_seconds"`
}
type Window struct {
	Sequence int      `json:"sequence"`
	Seconds  float64  `json:"seconds"`
	Reliable bool     `json:"reliable"`
	Counts   []Counts `json:"counts"` // immutable order from Graph.Pods
}

// Labels are only read by experiment scoring, never by the analyzer.
type Frame struct {
	Window     Window  `json:"window"`
	Phase      string  `json:"phase"`
	Trial      string  `json:"trial"`
	Scored     bool    `json:"scored"`
	Affected   []int   `json:"affected"`
	Common     bool    `json:"common"`
	Elapsed    float64 `json:"elapsed"`
	FaultStart float64 `json:"fault_start,omitempty"`
}
type Dataset struct {
	Source     string         `json:"source"`
	Graph      topology.Graph `json:"graph"`
	MinSamples uint64         `json:"min_samples"`
	Frames     []Frame        `json:"frames"`
}
type Vector struct {
	Value [3]float64
	Valid [3]bool
}

func Features(c Counts, seconds float64, minimum uint64) Vector {
	v := Vector{}
	if seconds <= 0 {
		return v
	}
	v.Value[2], v.Valid[2] = float64(c.Attempts)/seconds, true
	if c.Established >= minimum {
		v.Value[0], v.Valid[0] = 1000*c.DurationSum/float64(c.Established), true
	}
	if c.Established+c.Errors >= minimum {
		v.Value[1], v.Valid[1] = float64(c.Errors)/float64(c.Established+c.Errors), true
	}
	return v
}
func Add(a, b Counts) Counts {
	return Counts{a.Attempts + b.Attempts, a.Established + b.Established, a.Errors + b.Errors, a.DurationSum + b.DurationSum}
}
