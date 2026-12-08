package groupdetector

import (
	"fmt"
	"math"
	"reflect"
	"testing"
)

func TestExplicitSymmetricGroupsAndProjection(t *testing.T) {
	for n, order := range map[int]int{3: 6, 4: 24, 5: 120} {
		generators := []Permutation{}
		for i := 0; i < n-1; i++ {
			p := make(Permutation, n)
			for j := range p {
				p[j] = j
			}
			p[i], p[i+1] = p[i+1], p[i]
			generators = append(generators, p)
		}
		g, err := Generate(n, generators)
		if err != nil {
			t.Fatal(err)
		}
		if len(g.Elements) != order {
			t.Fatalf("S%d order: %d", n, len(g.Elements))
		}
		seen := map[string]bool{}
		for _, p := range g.Elements {
			seen[fmt.Sprint(p)] = true
		}
		for _, p := range g.Elements {
			for _, q := range g.Elements {
				if !seen[fmt.Sprint(Compose(p, q))] {
					t.Fatal("not closed under composition")
				}
			}
		}
		values := make([]float64, n)
		for i := range values {
			values[i] = float64(i*i + 1)
		}
		projected := g.Project(values)
		for i, v := range g.Project(projected) {
			if math.Abs(v-projected[i]) > 1e-10 {
				t.Fatal("projection not idempotent")
			}
		}
		for _, p := range g.Elements {
			permuted := make([]float64, n)
			for i, j := range p {
				permuted[j] = values[i]
			}
			for i, v := range g.Project(permuted) {
				if math.Abs(v-projected[i]) > 1e-10 {
					t.Fatal("projection not invariant")
				}
			}
		}
	}
}
func TestDependencyOrbitsAndForbiddenPermutations(t *testing.T) {
	g, _ := Generate(3, []Permutation{{1, 0, 2}, {0, 2, 1}})
	pods := []string{"p0", "p1", "p2"}
	colors := []string{"api-v1", "api-v1", "api-v1"}
	edges := []Edge{}
	for _, p := range pods {
		edges = append(edges, Edge{p, "postgres", "outbound"}, Edge{"api-service", p, "inbound"})
	}
	orbits, err := g.EdgeOrbits(pods, colors, edges)
	if err != nil || len(orbits) != 2 || len(orbits[0]) != 3 || len(orbits[1]) != 3 {
		t.Fatalf("bad edge orbits: %v %v", orbits, err)
	}
	colors[2] = "api-v2"
	if _, err = g.EdgeOrbits(pods, colors, edges); err == nil {
		t.Fatal("permuted incompatible revisions")
	}
	colors[2] = "api-v1"
	if _, err = g.EdgeOrbits(pods, colors, edges[:5]); err == nil {
		t.Fatal("accepted asymmetric declared graph")
	}
	for _, bad := range []Permutation{{0, 0, 2}, {0, 1}, {0, 1, 3}} {
		if _, err := Generate(3, []Permutation{bad}); err == nil {
			t.Fatal("accepted invalid bijection")
		}
	}
	subgroup, _ := Generate(3, []Permutation{{1, 0, 2}})
	if !reflect.DeepEqual(subgroup.Orbits(), [][]int{{0, 1}, {2}}) {
		t.Fatal(subgroup.Orbits())
	}
	if !reflect.DeepEqual(subgroup.Project([]float64{2, 4, 10}), []float64{3, 3, 10}) {
		t.Fatal("subgroup projection mixes fixed vertex")
	}
}
