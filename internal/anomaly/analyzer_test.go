package anomaly

import (
	"bpfgo/internal/metrics"
	"bpfgo/internal/symmetry"
	"bpfgo/internal/topology"
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"testing"
)

func fixture(n int) (topology.Graph, metrics.Window) {
	g := topology.Graph{Generators: symmetry.Adjacent(n)}
	w := metrics.Window{Sequence: 1, Seconds: 10, Reliable: true}
	for i := 0; i < n; i++ {
		g.Pods = append(g.Pods, topology.Pod{UID: fmt.Sprint(i), Color: "same", Service: "pg"})
		g.Edges = append(g.Edges, topology.Edge{Pod: i, Service: "pg", Direction: "outbound"})
		w.Counts = append(w.Counts, metrics.Counts{Attempts: 50, Established: 50, DurationSum: .005})
	}
	return g, w
}
func TestLocalFaultDilutionAndCommonMode(t *testing.T) {
	for _, mode := range []string{"individual", "service", "service-residual", "orbits"} {
		t.Run(mode, func(t *testing.T) {
			g, w := fixture(30)
			a, err := New(mode, g, 20)
			if err != nil {
				t.Fatal(err)
			}
			a.Step(w)
			w.Sequence++
			a.Step(w)
			w.Counts[7].DurationSum = 4
			w.Sequence++
			if a.Step(w).ServiceAlert {
				t.Fatal("confirmed first window")
			}
			if a.Step(w).ServiceAlert {
				t.Fatal("scrape advanced evidence")
			}
			w.Sequence++
			r := a.Step(w)
			if mode == "service" {
				if r.ServiceAlert || r.Localization {
					t.Fatal("service aggregate must dilute local fault and not claim localization")
				}
			} else if !r.ServiceAlert || len(r.Affected) != 1 || r.Affected[0] != 7 {
				t.Fatalf("missed exact Pod: %+v", r)
			}
			for i := range w.Counts {
				w.Counts[i].DurationSum = 4
			}
			w.Sequence++
			a.Step(w)
			w.Sequence++
			r = a.Step(w)
			if !r.ServiceAlert {
				t.Fatal("missed common fault")
			}
			if mode != "service" && (!r.CommonAlert || len(r.Affected) != 30) {
				t.Fatal("common fault not localized")
			}
			for i := range w.Counts {
				w.Counts[i].DurationSum = .005
			}
			w.Sequence++
			if a.Step(w).ServiceAlert {
				t.Fatal("did not clear")
			}
		})
	}
}

func TestServiceResidualMatchesOrbitAndReconstructsEveryPod(t *testing.T) {
	g, w := fixture(10)
	b, _ := New("service-residual", g, 20)
	c, _ := New("orbits", g, 20)
	for seq := 1; seq <= 12; seq++ {
		w.Sequence = seq
		for i := range w.Counts {
			w.Counts[i].DurationSum = float64(i+seq) * .001
		}
		if seq >= 4 && seq <= 7 {
			w.Counts[3].DurationSum = 4
		}
		if seq == 9 {
			w.Counts[8] = metrics.Counts{Attempts: 1}
		}
		br, cr := b.Step(w), c.Step(w)
		bj, _ := json.Marshal(br)
		cj, _ := json.Marshal(cr)
		if !bytes.Equal(bj, cj) {
			t.Fatalf("different equal-partition outputs at %d", seq)
		}
		refs := []Row{}
		for _, row := range br.Rows {
			if row.Scope == "reference" {
				refs = append(refs, row)
			}
		}
		if len(br.Residuals) != 10 {
			t.Fatal("normal residuals lost")
		}
		for i, residual := range br.Residuals {
			want := metrics.Features(w.Counts[i], w.Seconds, 20)
			if residual.Valid != want.Valid {
				t.Fatal("validity lost")
			}
			for k := range want.Value {
				if want.Valid[k] && math.Abs(residual.Delta[k]+refs[residual.Group].Values[k]-want.Value[k]) > 1e-12 {
					t.Fatalf("lost feature pod=%d k=%d", i, k)
				}
			}
		}
	}
}
func TestMissingTelemetryResetsConfirmations(t *testing.T) {
	g, w := fixture(3)
	a, _ := New("orbits", g, 20)
	w.Counts[0].DurationSum = 4
	a.Step(w)
	w.Reliable = false
	w.Sequence++
	if r := a.Step(w); r.ServiceAlert || len(r.Missing) != 3 {
		t.Fatal("trusted loss")
	}
	w.Reliable = true
	w.Sequence++
	if a.Step(w).ServiceAlert {
		t.Fatal("continued invalid streak")
	}
	w.Sequence++
	if !a.Step(w).ServiceAlert {
		t.Fatal("did not resume")
	}
}
func TestAllErrorsNeedNoSuccessfulLatency(t *testing.T) {
	g, w := fixture(3)
	a, _ := New("orbits", g, 20)
	for i := range w.Counts {
		w.Counts[i] = metrics.Counts{Attempts: 50, Errors: 50}
	}
	a.Step(w)
	w.Sequence++
	r := a.Step(w)
	if !r.CommonAlert || len(r.Missing) != 0 {
		t.Fatal("missed errors")
	}
	for _, row := range r.Rows {
		if row.Valid[0] {
			t.Fatal("invented latency")
		}
	}
}

func TestDifferentFaultFeaturesAreNotACommonMode(t *testing.T) {
	for _, mode := range []string{"individual", "service-residual", "orbits"} {
		g, w := fixture(3)
		a, err := New(mode, g, 20)
		if err != nil {
			t.Fatal(err)
		}
		a.Step(w)
		w.Sequence++
		a.Step(w)
		w.Counts[0].DurationSum = 4
		w.Counts[1] = metrics.Counts{Attempts: 50, Errors: 50}
		w.Counts[2] = metrics.Counts{Attempts: 1000, Established: 1000, DurationSum: .1}
		w.Sequence++
		a.Step(w)
		w.Sequence++
		r := a.Step(w)
		if len(r.Affected) != 3 || r.CommonAlert {
			t.Fatalf("%s: mixed features mislabeled as common: %+v", mode, r)
		}
	}
}
