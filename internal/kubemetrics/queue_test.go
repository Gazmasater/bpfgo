package kubemetrics

import (
	"encoding/json"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestQueueOverflowExpiryAndLateMetadataRemainVisible(t *testing.T) {
	metadata, uid := fixture(t)
	metadata.snapshot.CgroupPaths = map[uint64]string{200: ".", 201: "system.slice/example.scope"}
	m := NewMonitor(metadata)
	now := time.Now()
	for i := 0; i < 4097; i++ {
		m.Observe(Event{Cgroup: 200, Kind: Attempt, When: now})
	}
	view := m.queueSnapshot(now.Add(time.Second))
	if view.Depth != 4096 || view.HighWater != 4096 || view.Total.Enqueued != 4096 || view.Total.Overflow != 1 || m.queueDropped.Load() != 1 {
		t.Fatalf("queue accounting: %+v", view)
	}
	if len(view.Sources) != 1 || view.Sources[0].Scope != "non_pod_cgroup" || view.Sources[0].Path != "." {
		t.Fatalf("missing sampled source: %+v", view.Sources)
	}
	m.retryPending(now.Add(11 * time.Second))
	if len(m.pending) != 0 || m.queue.Total.Expired != 4096 || m.unattributed.Load() != 4096 {
		t.Fatal("expiry hidden or double-counted")
	}
	m.Observe(Event{Cgroup: 201, Kind: Accept, LocalPort: 8080, When: now})
	metadata.snapshot.Cgroups[201] = uid
	m.retryPending(now.Add(time.Second))
	if m.queue.Total.Resolved != 1 || len(m.pending) != 0 || len(m.series) != 1 {
		t.Fatal("late Pod metadata was not preserved")
	}
	response := httptest.NewRecorder()
	m.PodsJSON(response, httptest.NewRequest("GET", "/pods", nil))
	var result struct {
		Health map[string]uint64 `json:"health"`
		Queue  queueView         `json:"pending_diagnostics"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &result); err != nil {
		t.Fatal(err)
	}
	if len(result.Health) != 7 || result.Health["pending_queue_dropped"] != 1 || result.Queue.Total.Expired != 4096 {
		t.Fatal("diagnostics changed the frozen health schema")
	}
	response = httptest.NewRecorder()
	m.Prometheus(response, httptest.NewRequest("GET", "/metrics", nil))
	if !strings.Contains(response.Body.String(), "bpfgo_pending_expired_total 4096") {
		t.Fatal("missing Prometheus counter")
	}
}

func TestQueueDiagnosticsHaveBoundedCardinalityAndAccountForOtherSources(t *testing.T) {
	metadata, _ := fixture(t)
	m := NewMonitor(metadata)
	now := time.Now()
	for id := uint64(1000); id < 1100; id++ {
		m.Observe(Event{Cgroup: id, Kind: Attempt, When: now})
	}
	m.retryPending(now.Add(11 * time.Second))
	view := m.queueSnapshot(now)
	if len(view.Sources) != queueDiagnosticLimit || view.Other.Enqueued != 36 || view.Other.Expired != 36 || view.Total.Expired != 100 {
		t.Fatalf("unbounded or incomplete source accounting: %+v", view)
	}
}

func TestCgroupInventoryDoesNotAssignUnknownPodsOrHostCgroups(t *testing.T) {
	metadata, uid := fixture(t)
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "cgroup.controllers"), []byte("cpu"), 0600); err != nil {
		t.Fatal(err)
	}
	for _, path := range []string{"system.slice/host.scope", "kubepods/pod" + uid + "/container", "kubepods/podaaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/container", "kubepods/podaaaaaaaa1111bbbb2222cccc3333dddd.slice/container"} {
		if err := os.MkdirAll(filepath.Join(root, path), 0700); err != nil {
			t.Fatal(err)
		}
	}
	mapped, paths, err := scanCgroupInventory(root, metadata.snapshot.Pods)
	if err != nil {
		t.Fatal(err)
	}
	if len(mapped) != 2 || len(paths) < 6 {
		t.Fatalf("mapped=%v paths=%v", mapped, paths)
	}
	metadata.snapshot.Cgroups, metadata.snapshot.CgroupPaths = mapped, paths
	scopes := map[string]bool{}
	for id := range paths {
		_, scope := metadata.cgroupDetail(id)
		scopes[scope] = true
		if strings.Contains(paths[id], "podaaaaaaaa1111bbbb2222cccc3333dddd") && scope != "unmapped_pod" {
			t.Fatal("compact Pod identifier misclassified as non-Pod")
		}
	}
	for _, scope := range []string{"mapped_pod", "unmapped_pod", "non_pod_cgroup"} {
		if !scopes[scope] {
			t.Fatalf("missing diagnostic scope %s", scope)
		}
	}
}
