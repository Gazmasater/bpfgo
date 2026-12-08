// Package groupdetector implements explicitly generated finite permutation
// groups and a peer detector. No graph-automorphism search is performed.
package groupdetector

import (
	"fmt"
	"slices"
	"sort"
)

// Permutation maps old slot i to new slot p[i].
type Permutation []int

func (p Permutation) Valid(n int) bool {
	if len(p) != n {
		return false
	}
	seen := make([]bool, n)
	for _, j := range p {
		if j < 0 || j >= n || seen[j] {
			return false
		}
		seen[j] = true
	}
	return true
}

// Compose returns a ∘ b (apply b first).
func Compose(a, b Permutation) Permutation {
	p := make(Permutation, len(a))
	for i := range p {
		p[i] = a[b[i]]
	}
	return p
}

type Group struct {
	Degree     int           `json:"degree"`
	Generators []Permutation `json:"generators"`
	Elements   []Permutation `json:"permutations"`
}

func Generate(n int, generators []Permutation) (Group, error) {
	if n < 1 || n > 5 {
		return Group{}, fmt.Errorf("explicit groups support 1..5 slots")
	}
	identity := make(Permutation, n)
	for i := range identity {
		identity[i] = i
	}
	g := Group{Degree: n}
	for _, p := range generators {
		if !p.Valid(n) {
			return Group{}, fmt.Errorf("invalid permutation %v for degree %d", p, n)
		}
		g.Generators = append(g.Generators, slices.Clone(p))
	}
	g.Elements = []Permutation{identity}
	seen := map[string]bool{fmt.Sprint(identity): true}
	for cursor := 0; cursor < len(g.Elements); cursor++ {
		for _, generator := range g.Generators {
			p := Compose(generator, g.Elements[cursor])
			key := fmt.Sprint(p)
			if !seen[key] {
				seen[key] = true
				g.Elements = append(g.Elements, p)
			}
		}
	}
	sort.Slice(g.Elements, func(i, j int) bool { return slices.Compare(g.Elements[i], g.Elements[j]) < 0 })
	return g, nil
}

func (g Group) Orbits() [][]int {
	seen := make([]bool, g.Degree)
	orbits := [][]int{}
	for i := 0; i < g.Degree; i++ {
		if seen[i] {
			continue
		}
		set := map[int]bool{}
		for _, p := range g.Elements {
			set[p[i]] = true
			seen[p[i]] = true
		}
		orbit := []int{}
		for j := range set {
			orbit = append(orbit, j)
		}
		sort.Ints(orbit)
		orbits = append(orbits, orbit)
	}
	return orbits
}

// Project is the Reynolds average |G|^-1 sum(g*x). It is constant on each
// orbit, invariant under relabeling by G, and idempotent.
func (g Group) Project(values []float64) []float64 {
	if len(values) != g.Degree {
		panic("group projection dimension mismatch")
	}
	result := make([]float64, g.Degree)
	for _, p := range g.Elements {
		for i, value := range values {
			result[p[i]] += value / float64(len(g.Elements))
		}
	}
	return result
}

type Edge struct {
	From string `json:"from"`
	To   string `json:"to"`
	Kind string `json:"kind"`
}

// EdgeOrbits verifies that each supplied permutation preserves node colors and
// the declared directed, typed graph. Non-Pod vertices (Services) remain fixed.
func (g Group) EdgeOrbits(pods, colors []string, edges []Edge) ([][]Edge, error) {
	if len(pods) != g.Degree || len(colors) != g.Degree {
		return nil, fmt.Errorf("graph dimension mismatch")
	}
	index := map[string]int{}
	for i, pod := range pods {
		if _, ok := index[pod]; ok {
			return nil, fmt.Errorf("duplicate vertex %s", pod)
		}
		index[pod] = i
	}
	apply := func(p Permutation, e Edge) Edge {
		if i, ok := index[e.From]; ok {
			e.From = pods[p[i]]
		}
		if i, ok := index[e.To]; ok {
			e.To = pods[p[i]]
		}
		return e
	}
	set := map[Edge]bool{}
	for _, e := range edges {
		if set[e] {
			return nil, fmt.Errorf("duplicate dependency")
		}
		set[e] = true
	}
	for _, p := range g.Elements {
		for i, j := range p {
			if colors[i] != colors[j] {
				return nil, fmt.Errorf("permutation exchanges non-equivalent Pod slots %d and %d", i, j)
			}
		}
		for _, e := range edges {
			if !set[apply(p, e)] {
				return nil, fmt.Errorf("permutation does not preserve dependency %+v", e)
			}
		}
	}
	seen := map[Edge]bool{}
	result := [][]Edge{}
	for _, e := range edges {
		if seen[e] {
			continue
		}
		orbit := []Edge{}
		for _, p := range g.Elements {
			next := apply(p, e)
			if !seen[next] {
				seen[next] = true
				orbit = append(orbit, next)
			}
		}
		sort.Slice(orbit, func(i, j int) bool { return fmt.Sprint(orbit[i]) < fmt.Sprint(orbit[j]) })
		result = append(result, orbit)
	}
	return result, nil
}
