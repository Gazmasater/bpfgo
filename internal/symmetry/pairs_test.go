package symmetry

import "testing"

func TestPairedRelations(t *testing.T) {
	for _, n := range []int{3, 10, 30, 100} {
		g, edges := PairedRedisFixture(n)
		labels, err := PairOrbits(g, edges)
		if err != nil {
			t.Fatal(err)
		}
		kinds := map[string]int{}
		for i, e := range edges {
			kind := "foreign"
			if e.To == n+e.From {
				kind = "own"
			}
			if e.To == 2*n {
				kind = "shared"
			}
			if label, ok := kinds[kind]; ok && label != labels[i] {
				t.Fatal("split transitive class")
			}
			kinds[kind] = labels[i]
		}
		if kinds["foreign"] == kinds["own"] || kinds["shared"] == kinds["own"] || kinds["foreign"] == kinds["shared"] {
			t.Fatal("lost relation")
		}
		// Swapping just the APIs is the false symmetry a Service partition admits.
		g.Generators[0][n], g.Generators[0][n+1] = n, n+1
		if _, err := PairOrbits(g, edges); err == nil {
			t.Fatal("accepted unpaired swap")
		}
	}
}

func TestRejectMalformedPairActions(t *testing.T) {
	g, e := PairedRedisFixture(3)
	if _, err := PairOrbits(g, e[:len(e)-1]); err == nil {
		t.Fatal("accepted nonclosed candidates")
	}
	g.Generators[0][0] = 999
	if _, err := PairOrbits(g, e); err == nil {
		t.Fatal("accepted invalid generator")
	}
}
