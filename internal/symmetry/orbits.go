// Package symmetry computes orbits from generators without enumerating a group.
package symmetry

import (
	"bpfgo/internal/topology"
	"fmt"
)

func Orbits(g topology.Graph) ([][]int, error) {
	n := len(g.Pods)
	if n == 0 {
		return nil, fmt.Errorf("empty topology")
	}
	parent := make([]int, n)
	ids := map[string]bool{}
	for i, p := range g.Pods {
		if p.UID == "" || p.Color == "" || p.Service == "" || ids[p.UID] {
			return nil, fmt.Errorf("invalid identity at %d", i)
		}
		ids[p.UID] = true
		parent[i] = i
	}
	var find func(int) int
	find = func(i int) int {
		if parent[i] != i {
			parent[i] = find(parent[i])
		}
		return parent[i]
	}
	edges := map[topology.Edge]bool{}
	for _, e := range g.Edges {
		if e.Pod < 0 || e.Pod >= n || e.Service == "" || (e.Direction != "inbound" && e.Direction != "outbound") || edges[e] {
			return nil, fmt.Errorf("invalid edge")
		}
		edges[e] = true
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
			if g.Pods[i].Color != g.Pods[j].Color || g.Pods[i].Service != g.Pods[j].Service {
				return nil, fmt.Errorf("generator changes colors")
			}
		}
		for _, e := range g.Edges {
			mapped := e
			mapped.Pod = p[e.Pod]
			if !edges[mapped] {
				return nil, fmt.Errorf("generator changes typed dependencies")
			}
		}
		for i, j := range p {
			parent[find(j)] = find(i)
		}
	}
	result := [][]int{}
	indices := map[int]int{}
	for i := 0; i < n; i++ {
		r := find(i)
		index, ok := indices[r]
		if !ok {
			index = len(result)
			indices[r] = index
			result = append(result, nil)
		}
		result[index] = append(result[index], i)
	}
	return result, nil
}

// Adjacent swaps generate S_n for a declared equivalent set of n Pod slots.
// They are still validated against colors and edges by Orbits.
func Adjacent(n int) [][]int {
	result := make([][]int, 0, max(0, n-1))
	for i := 0; i < n-1; i++ {
		p := make([]int, n)
		for j := range p {
			p[j] = j
		}
		p[i], p[i+1] = p[i+1], p[i]
		result = append(result, p)
	}
	return result
}
