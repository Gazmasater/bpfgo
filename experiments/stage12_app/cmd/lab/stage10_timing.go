package main

import (
	"fmt"
	"io"
	"sync"
	"time"
)

// Dedicated optional API histogram. Existing stage-9 histograms stay unchanged.
// A 200ms boundary avoids treating an interpolated 100..250ms bucket as an SLO.
var stage10Bounds = [...]float64{.001, .005, .01, .025, .05, .075, .1, .125, .15, .175, .2, .225, .25, .275, .3, .325, .35, .4, .45, .5, .75, 1, 1.5, 2, 5}

type stage10Timing struct {
	mu      sync.Mutex
	count   uint64
	sum     float64
	buckets [len(stage10Bounds)]uint64
}

func (t *stage10Timing) Observe(d time.Duration) {
	t.mu.Lock()
	defer t.mu.Unlock()
	s := d.Seconds()
	t.count++
	t.sum += s
	for i, b := range stage10Bounds {
		if s <= b {
			t.buckets[i]++
		}
	}
}

func (t *stage10Timing) Write(w io.Writer, name string) {
	t.mu.Lock()
	defer t.mu.Unlock()
	fmt.Fprintf(w, "# TYPE %s histogram\n", name)
	for i, b := range stage10Bounds {
		fmt.Fprintf(w, "%s_bucket{le=\"%g\"} %d\n", name, b, t.buckets[i])
	}
	fmt.Fprintf(w, "%s_bucket{le=\"+Inf\"} %d\n%s_sum %.9f\n%s_count %d\n", name, t.count, name, t.sum, name, t.count)
}
