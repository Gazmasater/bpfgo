package symmetry

import (
	"bpfgo/internal/groupdetector"
	"bpfgo/internal/topology"
	"fmt"
	"reflect"
	"testing"
)

func graph(n int) topology.Graph {
	g := topology.Graph{Generators: Adjacent(n)}
	for i := 0; i < n; i++ {
		g.Pods = append(g.Pods, topology.Pod{UID: fmt.Sprint(i), Color: "same", Service: "pg"})
		g.Edges = append(g.Edges, topology.Edge{Pod: i, Service: "pg", Direction: "outbound"})
	}
	return g
}
func TestGeneratorOrbitsMatchExplicitAndScale(t *testing.T) {
	for _, n := range []int{3, 5, 10, 30, 100} {
		g := graph(n)
		o, err := Orbits(g)
		if err != nil || len(o) != 1 || len(o[0]) != n {
			t.Fatalf("n=%d %v %v", n, o, err)
		}
		if n <= 5 {
			p := []groupdetector.Permutation{}
			for _, v := range g.Generators {
				p = append(p, v)
			}
			explicit, _ := groupdetector.Generate(n, p)
			if !reflect.DeepEqual(o, explicit.Orbits()) {
				t.Fatal("wrong orbit")
			}
		}
	}
}
func TestRejectFalseSymmetry(t *testing.T) {
	g := graph(3)
	g.Pods[1].Color = "different-node"
	if _, err := Orbits(g); err == nil {
		t.Fatal("exchanged colors")
	}
	g = graph(3)
	g.Edges[1].Service = "other-db"
	if _, err := Orbits(g); err == nil {
		t.Fatal("exchanged dependencies")
	}
	g = graph(3)
	g.Generators[0] = []int{1, 1, 2}
	if _, err := Orbits(g); err == nil {
		t.Fatal("accepted non-bijection")
	}
	g = graph(3)
	g.Generators = [][]int{{1, 0, 2}}
	o, err := Orbits(g)
	if err != nil || len(o) != 2 {
		t.Fatal("merged separate orbits")
	}
}
