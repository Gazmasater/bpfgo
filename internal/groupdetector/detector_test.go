package groupdetector

import (
	"fmt"
	"net/http/httptest"
	"reflect"
	"sync"
	"testing"
	"time"
)

func fixture(t *testing.T) (*Engine, Inventory, time.Time) {
	t.Helper()
	c := Config{WindowSeconds: 30, ConfirmWindows: 2, MinSamples: 20, MinOrbitEvents: 60, RelativeThreshold: .5, MADMultiplier: 3.5, RateFloor: 1, LatencyFloorMS: 1, ErrorRatioFloor: .05, Groups: []ReplicaGroup{{Name: "api", Namespace: "lab", Selector: map[string]string{"app": "api"}, Replicas: 3, Generators: []Permutation{{1, 0, 2}, {0, 2, 1}}, Dependencies: []Dependency{{"api", "inbound"}, {"postgres", "outbound"}}}}}
	e, err := New(c)
	if err != nil {
		t.Fatal(err)
	}
	inv := Inventory{Services: []Service{{Name: "api", Namespace: "lab", UID: "svc-api", InboundPods: map[string]bool{"p0": true, "p1": true, "p2": true}}, {Name: "postgres", Namespace: "lab", UID: "svc-pg"}}}
	for i := 0; i < 3; i++ {
		id := fmt.Sprintf("p%d", i)
		inv.Members = append(inv.Members, Member{Pod: id, UID: id, Namespace: "lab", Node: "node", NodeUID: "node-uid", Signature: "revision-1", Labels: map[string]string{"app": "api"}, Mapped: true})
	}
	now := time.Now()
	e.UpdateInventory(inv, now)
	e.Tick(now, true, 0)
	return e, inv, now
}
func incoming(e *Engine, counts [3]int, now time.Time) {
	for i, count := range counts {
		for j := 0; j < count; j++ {
			e.Observe(Observation{PodUID: fmt.Sprintf("p%d", i), ServiceUID: "svc-api", Kind: 4, When: now})
		}
	}
}
func comparison(e *Engine, metric string) Comparison {
	for _, o := range e.report.Groups[0].Dependencies {
		for _, c := range o.Comparisons {
			if c.Metric == metric {
				return c
			}
		}
	}
	panic("comparison missing")
}
func TestBalancedSkewConfirmationRecoveryAndScrapeIdempotence(t *testing.T) {
	e, _, now := fixture(t)
	incoming(e, [3]int{200, 205, 195}, now.Add(time.Second))
	e.Tick(now.Add(30*time.Second), true, 0)
	if c := comparison(e, "connection_rate"); c.State != "normal" || *c.Reference != 200./30 {
		t.Fatalf("balanced: %+v", c)
	}
	if e.report.State != "partial" {
		t.Fatal("pooled database without enough samples must remain explicitly unassessed")
	}
	incoming(e, [3]int{200, 200, 800}, now.Add(31*time.Second))
	e.Tick(now.Add(60*time.Second), true, 0)
	if c := comparison(e, "connection_rate"); c.State != "suspect" || *c.GroupAverage <= *c.Reference {
		t.Fatalf("first skew: %+v", c)
	}
	for i := 0; i < 10; i++ {
		e.JSON(httptest.NewRecorder(), httptest.NewRequest("GET", "/groups", nil))
		e.Tick(now.Add(60*time.Second), true, 0)
	}
	if c := comparison(e, "connection_rate"); c.State != "suspect" || c.Values[2].Consecutive != 1 {
		t.Fatal("scrapes advanced confirmation")
	}
	incoming(e, [3]int{200, 200, 800}, now.Add(61*time.Second))
	e.Tick(now.Add(90*time.Second), true, 0)
	if !reflect.DeepEqual(e.report.AlertPods(), []string{"p2"}) {
		t.Fatal(e.report.AlertPods())
	}
	incoming(e, [3]int{200, 200, 200}, now.Add(91*time.Second))
	e.Tick(now.Add(120*time.Second), true, 0)
	if comparison(e, "connection_rate").State != "normal" || len(e.report.AlertPods()) != 0 {
		t.Fatal("recovery did not clear anomaly")
	}
}
func TestZeroTrafficPodNotRemovedFromOrbit(t *testing.T) {
	e, _, now := fixture(t)
	for window := 0; window < 2; window++ {
		incoming(e, [3]int{200, 0, 200}, now.Add(time.Duration(30*window+1)*time.Second))
		e.Tick(now.Add(time.Duration(30*(window+1))*time.Second), true, 0)
	}
	if !reflect.DeepEqual(e.report.AlertPods(), []string{"p1"}) {
		t.Fatal("silent peer was dropped", e.report.AlertPods())
	}
}
func TestLatencyErrorsAndCommonMode(t *testing.T) {
	e, _, now := fixture(t)
	for window := 0; window < 2; window++ {
		for pod := 0; pod < 3; pod++ {
			id := fmt.Sprintf("p%d", pod)
			duration := time.Millisecond
			if pod == 2 {
				duration = 10 * time.Millisecond
			}
			when := now.Add(time.Duration(30*window+1) * time.Second)
			for i := 0; i < 100; i++ {
				e.Observe(Observation{PodUID: id, ServiceUID: "svc-pg", Kind: 1, When: when})
				e.Observe(Observation{PodUID: id, ServiceUID: "svc-pg", Kind: 2, When: when, Duration: duration})
			}
			if pod == 2 {
				for i := 0; i < 20; i++ {
					e.Observe(Observation{PodUID: id, ServiceUID: "svc-pg", Kind: 1, When: when})
					e.Observe(Observation{PodUID: id, ServiceUID: "svc-pg", Kind: 3, When: when})
				}
			}
		}
		e.Tick(now.Add(time.Duration(30*(window+1))*time.Second), true, 0)
	}
	if comparison(e, "connect_mean_ms").State != "anomalous" || comparison(e, "error_ratio").State != "anomalous" {
		t.Fatal("did not detect latency/error outlier")
	}
	for pod := 0; pod < 3; pod++ {
		for i := 0; i < 100; i++ {
			e.Observe(Observation{PodUID: fmt.Sprintf("p%d", pod), ServiceUID: "svc-pg", Kind: 2, Duration: 10 * time.Millisecond, When: now.Add(61 * time.Second)})
		}
	}
	e.Tick(now.Add(90*time.Second), true, 0)
	if comparison(e, "connect_mean_ms").State != "normal" {
		t.Fatal("peer detector must not claim to detect uniform/common-mode slowdown")
	}
}
func TestLossTopologyChangeAndInsufficientSamples(t *testing.T) {
	e, inventory, now := fixture(t)
	incoming(e, [3]int{200, 200, 800}, now.Add(time.Second))
	e.Tick(now.Add(30*time.Second), true, 1)
	if e.report.Reliable || e.report.State != "telemetry_degraded" || len(e.report.AlertPods()) != 0 {
		t.Fatal("trusted lossy telemetry")
	}
	incoming(e, [3]int{200, 200, 800}, now.Add(31*time.Second))
	e.Tick(now.Add(60*time.Second), true, 1)
	if comparison(e, "connection_rate").State != "suspect" {
		t.Fatal("loss window contributed to confirmation")
	}
	inventory.Members[2].UID = "replacement"
	inventory.Services[0].InboundPods["replacement"] = true
	e.UpdateInventory(inventory, now.Add(61*time.Second))
	if len(e.streak) != 0 || e.report.State != "warming_up" {
		t.Fatal("new UID inherited history")
	}
	inventory.Members[2].Signature = "revision-2"
	e.UpdateInventory(inventory, now.Add(62*time.Second))
	if e.report.State != "invalid_topology" {
		t.Fatal("mixed revisions accepted")
	}
	e, _, now = fixture(t)
	incoming(e, [3]int{1, 1, 1}, now.Add(time.Second))
	e.Tick(now.Add(30*time.Second), true, 0)
	if comparison(e, "connection_rate").State != "insufficient_data" {
		t.Fatal("idle traffic classified healthy")
	}
	e.Tick(now.Add(31*time.Second), false, 0)
	if e.reportLocked(now.Add(31 * time.Second)).Reliable {
		t.Fatal("stale source considered reliable")
	}
}
func TestConcurrentReadObserveAndTick(t *testing.T) {
	e, _, now := fixture(t)
	var wg sync.WaitGroup
	for worker := 0; worker < 3; worker++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := 0; i < 100; i++ {
				incoming(e, [3]int{1, 1, 1}, now.Add(time.Second))
				e.JSON(httptest.NewRecorder(), httptest.NewRequest("GET", "/groups", nil))
				e.Prometheus(httptest.NewRecorder())
			}
		}()
	}
	wg.Wait()
	e.Tick(now.Add(30*time.Second), true, 0)
	if comparison(e, "connection_rate").State != "normal" {
		t.Fatal("concurrent accounting drift")
	}
}
