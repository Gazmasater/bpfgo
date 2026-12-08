package symmetry

import "fmt"

// RelationGraph explicitly moves both endpoints. It is separate from the
// collector's Pod -> fixed Service graph; no additional eBPF facts are invented.
type Pair struct {
	From int    `json:"from"`
	To   int    `json:"to"`
	Kind string `json:"kind"`
}
type RelationGraph struct {
	Colors     []string `json:"colors"`
	Services   []string `json:"services"`
	Declared   []Pair   `json:"declared"`
	Generators [][]int  `json:"generators"`
}

// PairOrbits computes the action on an invariant candidate set, including
// undeclared links. It validates automorphisms against the expected topology,
// never against the observed faulty traffic. No group enumeration is needed.
func PairOrbits(g RelationGraph, candidates []Pair) ([]int, error) {
	n := len(g.Colors)
	if n == 0 || len(g.Services) != n {
		return nil, fmt.Errorf("invalid vertices")
	}
	valid := func(e Pair) bool { return e.From >= 0 && e.From < n && e.To >= 0 && e.To < n && e.Kind != "" }
	expected := map[Pair]bool{}
	for _, e := range g.Declared {
		if !valid(e) || expected[e] {
			return nil, fmt.Errorf("invalid declared edge")
		}
		expected[e] = true
	}
	index := map[Pair]int{}
	parent := make([]int, len(candidates))
	for i, e := range candidates {
		if _, ok := index[e]; ok || !valid(e) {
			return nil, fmt.Errorf("invalid candidate")
		}
		index[e] = i
		parent[i] = i
	}
	var find func(int) int
	find = func(i int) int {
		if parent[i] != i {
			parent[i] = find(parent[i])
		}
		return parent[i]
	}
	for _, p := range g.Generators {
		if len(p) != n {
			return nil, fmt.Errorf("generator dimension")
		}
		seen := make([]bool, n)
		for i, j := range p {
			if j < 0 || j >= n || seen[j] {
				return nil, fmt.Errorf("not a permutation")
			}
			seen[j] = true
			if g.Colors[i] != g.Colors[j] || g.Services[i] != g.Services[j] {
				return nil, fmt.Errorf("changed vertex type")
			}
		}
		apply := func(e Pair) Pair { return Pair{p[e.From], p[e.To], e.Kind} }
		for e := range expected {
			if !expected[apply(e)] {
				return nil, fmt.Errorf("changed declared relation")
			}
		}
		for i, e := range candidates {
			j, ok := index[apply(e)]
			if !ok {
				return nil, fmt.Errorf("candidate set is not invariant")
			}
			parent[find(j)] = find(i)
		}
	}
	labels := make([]int, len(candidates))
	ids := map[int]int{}
	for i := range labels {
		root := find(i)
		label, ok := ids[root]
		if !ok {
			label = len(ids)
			ids[root] = label
		}
		labels[i] = label
	}
	return labels, nil
}

// PairedRedisFixture describes n APIs, n private Redis Pods and one fixed PG.
// The generators exchange API/Redis pairs together, generating diagonal S_n.
func PairedRedisFixture(n int) (RelationGraph, []Pair) {
	g := RelationGraph{}
	for i := 0; i < n; i++ {
		g.Colors = append(g.Colors, "api")
		g.Services = append(g.Services, "api")
	}
	for i := 0; i < n; i++ {
		g.Colors = append(g.Colors, "redis")
		g.Services = append(g.Services, "redis")
	}
	g.Colors = append(g.Colors, "pg")
	g.Services = append(g.Services, "pg")
	candidates := []Pair{}
	for i := 0; i < n; i++ {
		g.Declared = append(g.Declared, Pair{i, n + i, "tcp"}, Pair{i, 2 * n, "tcp"})
		for j := 0; j < n; j++ {
			candidates = append(candidates, Pair{i, n + j, "tcp"})
		}
		candidates = append(candidates, Pair{i, 2 * n, "tcp"})
	}
	for i := 0; i < n-1; i++ {
		p := make([]int, 2*n+1)
		for j := range p {
			p[j] = j
		}
		p[i], p[i+1] = p[i+1], p[i]
		p[n+i], p[n+i+1] = p[n+i+1], p[n+i]
		g.Generators = append(g.Generators, p)
	}
	return g, candidates
}
