package kubemetrics

import (
	"sort"
	"time"
)

const queueDiagnosticLimit = 64

type queueCounters struct {
	Enqueued uint64 `json:"enqueued"`
	Resolved uint64 `json:"resolved_after_wait"`
	Expired  uint64 `json:"expired"`
	Overflow uint64 `json:"overflow"`
}

type queueSource struct {
	Cgroup uint64 `json:"cgroup_id"`
	Path   string `json:"path"`
	Scope  string `json:"scope"`
	queueCounters
}

type queueDiagnostics struct {
	Total     queueCounters
	Sources   map[uint64]*queueSource
	Other     queueCounters
	HighWater int
}

type queueView struct {
	Capacity      int           `json:"capacity"`
	Depth         int           `json:"depth"`
	HighWater     int           `json:"high_water"`
	OldestSeconds float64       `json:"oldest_seconds"`
	SourceLimit   int           `json:"source_limit"`
	Total         queueCounters `json:"total"`
	Sources       []queueSource `json:"sources"`
	Other         queueCounters `json:"other_sources"`
}

func (c *queueCounters) add(action string) {
	switch action {
	case "enqueued":
		c.Enqueued++
	case "resolved":
		c.Resolved++
	case "expired":
		c.Expired++
	case "overflow":
		c.Overflow++
	}
}

// Caller holds m.mu. This diagnostic never discards or reclassifies events.
func (m *Monitor) noteQueue(event Event, action string) {
	m.queue.Total.add(action)
	if len(m.pending) > m.queue.HighWater {
		m.queue.HighWater = len(m.pending)
	}
	if m.queue.Sources == nil {
		m.queue.Sources = make(map[uint64]*queueSource)
	}
	source := m.queue.Sources[event.Cgroup]
	if source == nil {
		if len(m.queue.Sources) >= queueDiagnosticLimit {
			m.queue.Other.add(action)
			return
		}
		path, scope := m.metadata.cgroupDetail(event.Cgroup)
		source = &queueSource{Cgroup: event.Cgroup, Path: path, Scope: scope}
		m.queue.Sources[event.Cgroup] = source
	}
	source.queueCounters.add(action)
}

// Caller holds m.mu; counters are cumulative since collector startup. Paths
// describe a sampled cgroup inventory, not proof of process or packet ownership.
func (m *Monitor) queueSnapshot(now time.Time) queueView {
	view := queueView{Capacity: 4096, Depth: len(m.pending), HighWater: m.queue.HighWater,
		SourceLimit: queueDiagnosticLimit, Total: m.queue.Total, Other: m.queue.Other,
		Sources: make([]queueSource, 0, len(m.queue.Sources))}
	for _, event := range m.pending {
		view.OldestSeconds = max(view.OldestSeconds, now.Sub(event.When).Seconds())
	}
	for _, source := range m.queue.Sources {
		copy := *source
		if copy.Path == "" {
			copy.Path, copy.Scope = m.metadata.cgroupDetail(copy.Cgroup)
		}
		view.Sources = append(view.Sources, copy)
	}
	sort.Slice(view.Sources, func(i, j int) bool { return view.Sources[i].Cgroup < view.Sources[j].Cgroup })
	return view
}
