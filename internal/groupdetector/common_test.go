package groupdetector

import (
	"fmt"
	"math"
	"testing"
	"time"
)

func commonResult(e *Engine, metric string) CommonComparison {
	for _, o := range e.report.Groups[0].Dependencies {
		for _, c := range o.CommonMode {
			if c.Metric == metric {
				return c
			}
		}
	}
	panic("common result missing")
}

func TestCommonErrorsAndThresholdValidation(t *testing.T) {
	e, _, now := fixture(t)
	e.config.CommonLimits = map[string]float64{"error_ratio": .1}
	for window := 0; window < 2; window++ {
		for i := 0; i < 3; i++ {
			for j := 0; j < 30; j++ {
				e.Observe(Observation{PodUID: fmt.Sprintf("p%d", i), ServiceUID: "svc-pg", Kind: 3, When: now.Add(time.Duration(30*window+1) * time.Second)})
			}
		}
		e.Tick(now.Add(time.Duration(30*(window+1))*time.Second), true, 0)
	}
	if comparison(e, "error_ratio").State != "normal" || commonResult(e, "error_ratio").State != "anomalous" {
		t.Fatal("identical errors must trigger the absolute rule, not peer deviation")
	}
	for _, limits := range []map[string]float64{
		{"unknown": 1}, {"error_ratio": 1.01}, {"connect_mean_ms": 0},
		{"connect_mean_ms": math.Inf(1)}, {"error_ratio": math.NaN()},
	} {
		e.config.CommonLimits = limits
		if e.config.Validate() == nil {
			t.Fatalf("accepted invalid limits %v", limits)
		}
	}
}

func TestCommonRequiresEveryMemberAndConsecutiveEligibleWindows(t *testing.T) {
	e, _, _ := fixture(t)
	orbit := OrbitResult{ID: "test/outbound/postgres"}
	for i := 0; i < 3; i++ {
		orbit.Members = append(orbit.Members, PodWindow{Member: Member{Pod: fmt.Sprintf("pod-%d", i), UID: fmt.Sprintf("p%d", i)}, Counts: Counts{Established: 30}, MeanMS: ptr(80)})
	}
	check := func(want string) {
		t.Helper()
		if got := e.compareCommon(orbit, "connect_mean_ms", 20, true).State; got != want {
			t.Fatalf("got %s, want %s", got, want)
		}
	}
	orbit.Members[2].MeanMS = ptr(20) // equality is not a breach
	check("normal")
	orbit.Members[2].MeanMS = ptr(80)
	check("suspect")
	orbit.Members[2].Established = 1
	check("insufficient_data") // must erase the previous confirmation
	orbit.Members[2].Established = 30
	check("suspect")
	check("anomalous")
}
func TestCommonSlowdownIndependentOfPeerMedian(t *testing.T) {
	e, _, now := fixture(t)
	e.config.CommonLimits = map[string]float64{"connect_mean_ms": 20, "error_ratio": .1}
	for window := 0; window < 2; window++ {
		for i := 0; i < 3; i++ {
			for j := 0; j < 30; j++ {
				e.Observe(Observation{PodUID: fmt.Sprintf("p%d", i), ServiceUID: "svc-pg", Kind: 2, Duration: 80 * time.Millisecond, When: now.Add(time.Duration(30*window+1) * time.Second)})
			}
		}
		e.Tick(now.Add(time.Duration(30*(window+1))*time.Second), true, 0)
		if comparison(e, "connect_mean_ms").State != "normal" {
			t.Fatal("common slowdown mislabeled as peer outlier")
		}
	}
	c := commonResult(e, "connect_mean_ms")
	if c.State != "anomalous" || c.Breaching != 3 || c.Consecutive != 2 || len(e.report.AlertPods()) != 3 {
		t.Fatalf("missed common mode: %+v", c)
	}
	for i := 0; i < 3; i++ {
		for j := 0; j < 30; j++ {
			e.Observe(Observation{PodUID: fmt.Sprintf("p%d", i), ServiceUID: "svc-pg", Kind: 2, Duration: time.Millisecond, When: now.Add(61 * time.Second)})
		}
	}
	e.Tick(now.Add(90*time.Second), true, 0)
	if commonResult(e, "connect_mean_ms").State != "normal" {
		t.Fatal("common alarm did not recover")
	}
}
func TestSingleFailureIsNotCommonAndMissingSamplesAbstain(t *testing.T) {
	e, _, now := fixture(t)
	e.config.CommonLimits = map[string]float64{"connect_mean_ms": 20, "error_ratio": .1}
	for window := 0; window < 2; window++ {
		for i := 0; i < 3; i++ {
			for j := 0; j < 30; j++ {
				kind := uint8(2)
				if i == 2 {
					kind = 3
				}
				e.Observe(Observation{PodUID: fmt.Sprintf("p%d", i), ServiceUID: "svc-pg", Kind: kind, Duration: time.Millisecond, When: now.Add(time.Duration(30*window+1) * time.Second)})
			}
		}
		e.Tick(now.Add(time.Duration(30*(window+1))*time.Second), true, 0)
	}
	if commonResult(e, "error_ratio").State != "normal" || comparison(e, "error_ratio").State != "anomalous" {
		t.Fatal("confused local and common errors")
	}
	if commonResult(e, "connect_mean_ms").State != "insufficient_data" {
		t.Fatal("missing latency samples treated as healthy")
	}
	// An invalid window must not accumulate common confirmations.
	e.Tick(now.Add(90*time.Second), false, 1)
	if e.report.Reliable || commonResult(e, "error_ratio").State != "insufficient_data" {
		t.Fatal("trusted degraded source")
	}
}
