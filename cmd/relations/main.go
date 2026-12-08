// relations is an analytical structural experiment, not a live eBPF capture.
package main

import (
	"bpfgo/internal/symmetry"
	"encoding/csv"
	"fmt"
	"math/rand"
	"os"
	"strconv"
)

func main() {
	w := csv.NewWriter(os.Stdout)
	defer w.Flush()
	w.Write([]string{"api_pods", "total_vertices", "seed", "scenario", "mode", "true_affected", "detected_affected", "fp", "fn", "reference_buckets"})
	for _, n := range []int{3, 10, 30, 100} {
		g, edges := symmetry.PairedRedisFixture(n)
		orbit, err := symmetry.PairOrbits(g, edges)
		if err != nil {
			panic(err)
		}
		index := map[symmetry.Pair]int{}
		for i, e := range edges {
			index[e] = i
		}
		for seed := int64(0); seed < 5; seed++ {
			rng := rand.New(rand.NewSource(seed))
			target := rng.Intn(n)
			foreign := (target + 1 + rng.Intn(n-1)) % n
			for _, scenario := range []string{"normal", "foreign_one", "foreign_all", "simultaneous_relabel"} {
				observed := append([]symmetry.Pair{}, g.Declared...)
				truth := map[int]bool{}
				for i := range observed {
					e := &observed[i]
					if e.To == 2*n {
						continue
					}
					if scenario == "foreign_one" && e.From == target {
						e.To = n + foreign
						truth[e.From] = true
					}
					if scenario == "foreign_all" {
						e.To = n + (e.From+1)%n
						truth[e.From] = true
					}
				}
				if scenario == "simultaneous_relabel" {
					p := rng.Perm(n)
					for i, e := range observed {
						observed[i].From = p[e.From]
						if e.To != 2*n {
							observed[i].To = n + p[e.To-n]
						}
					}
				}
				for _, mode := range []string{"individual", "service-residual", "orbits", "ownership-control"} {
					bucket := func(e symmetry.Pair) string {
						switch mode {
						case "individual":
							return fmt.Sprint(e)
						case "service-residual":
							return g.Services[e.From] + "/" + g.Services[e.To] + "/" + e.Kind
						case "orbits":
							return strconv.Itoa(orbit[index[e]])
						default:
							if e.To == 2*n {
								return "shared-pg"
							}
							if e.To == n+e.From {
								return "own-redis"
							}
							return "foreign-redis"
						}
					}
					// Every mode gets the same declared graph and exact same flows.
					// Per-source identity survives Service projection. The common detector
					// is positive traffic in a bucket absent from the expected topology,
					// confirmed in two windows. No anomaly labels enter this loop.
					expected := map[string]bool{}
					for _, e := range g.Declared {
						expected[bucket(e)] = true
					}
					streak := make([]int, n)
					detected := map[int]bool{}
					for frame := 0; frame < 2; frame++ {
						bad := make([]bool, n)
						for _, e := range observed {
							if !expected[bucket(e)] {
								bad[e.From] = true
							}
						}
						for i, b := range bad {
							if b {
								streak[i]++
							} else {
								streak[i] = 0
							}
							if streak[i] >= 2 {
								detected[i] = true
							}
						}
					}
					fp, fn := 0, 0
					for i := 0; i < n; i++ {
						if detected[i] && !truth[i] {
							fp++
						}
						if truth[i] && !detected[i] {
							fn++
						}
					}
					w.Write([]string{strconv.Itoa(n), strconv.Itoa(2*n + 1), strconv.FormatInt(seed, 10), scenario, mode, strconv.Itoa(len(truth)), strconv.Itoa(len(detected)), strconv.Itoa(fp), strconv.Itoa(fn), strconv.Itoa(len(expected))})
				}
			}
		}
	}
	if err := w.Error(); err != nil {
		panic(err)
	}
}
