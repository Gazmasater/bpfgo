package main

import (
	"fmt"
	"io"
	"sync"
	"time"
)

var timingBounds = [...]float64{.001, .005, .01, .025, .05, .1, .25, .5, 1, 2, 5}

// One lock makes each histogram snapshot internally consistent. Acquire time
// includes pool wait AND opening/authentication; DBStats.WaitDuration is separate.
type timing struct {
	mu      sync.Mutex
	count   uint64
	sum     float64
	buckets [len(timingBounds)]uint64
}

func (t *timing) Observe(d time.Duration) {
	t.mu.Lock()
	defer t.mu.Unlock()
	s := d.Seconds()
	t.count++
	t.sum += s
	for i, b := range timingBounds {
		if s <= b {
			t.buckets[i]++
		}
	}
}
func (t *timing) Write(w io.Writer, name string) {
	t.mu.Lock()
	defer t.mu.Unlock()
	fmt.Fprintf(w, "# TYPE %s histogram\n", name)
	for i, b := range timingBounds {
		fmt.Fprintf(w, "%s_bucket{le=\"%g\"} %d\n", name, b, t.buckets[i])
	}
	fmt.Fprintf(w, "%s_bucket{le=\"+Inf\"} %d\n%s_sum %.9f\n%s_count %d\n", name, t.count, name, t.sum, name, t.count)
}
