package kubemetrics

import (
	"encoding/json"
	"net/http/httptest"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func fixture(t *testing.T) (*Metadata, string) {
	t.Helper()
	uid := "11111111-2222-3333-4444-555555555555"
	var pods []Pod
	var services []Service
	var slices []EndpointSlice
	for _, entry := range []struct {
		value string
		out   any
	}{
		{`[{"metadata":{"name":"api-1","namespace":"lab","uid":"` + uid + `"},"spec":{"nodeName":"node-1"},"status":{"phase":"Running","podIP":"10.0.0.2"}}]`, &pods},
		{`[{"metadata":{"name":"api","namespace":"lab","uid":"svc-api"},"spec":{"clusterIPs":["10.96.0.10","fd00::10"],"ports":[{"port":8080,"protocol":"TCP"}]}},{"metadata":{"name":"postgres","namespace":"lab","uid":"svc-pg"},"spec":{"clusterIP":"10.96.0.20","ports":[{"port":5432,"protocol":"TCP"}]}}]`, &services},
		{`[{"metadata":{"namespace":"lab","labels":{"kubernetes.io/service-name":"api"}},"ports":[{"port":8080,"protocol":"TCP"}],"endpoints":[{"targetRef":{"uid":"` + uid + `"},"addresses":["10.0.0.2"]}]}]`, &slices},
	} {
		if err := json.Unmarshal([]byte(entry.value), entry.out); err != nil {
			t.Fatal(err)
		}
	}
	snapshot := makeSnapshot(pods, services, slices, "node-uid", time.Now())
	snapshot.Cgroups[100] = uid
	return &Metadata{snapshot: snapshot}, uid
}

func TestIdleCountersPersistUntilPodDeleted(t *testing.T) {
	metadata, uid := fixture(t)
	monitor := NewMonitor(metadata)
	now := time.Now()
	monitor.Observe(Event{Cgroup: 100, Kind: Accept, LocalPort: 8080, When: now.Add(-11 * time.Minute)})
	monitor.retryPending(now)
	if len(monitor.series) != 1 {
		t.Fatal("active Pod lost its idle counters")
	}
	delete(metadata.snapshot.Pods, uid)
	monitor.retryPending(now)
	if len(monitor.series) != 0 {
		t.Fatal("deleted Pod series were not reclaimed")
	}
}

func TestServiceAttributionPreservesVIPAndAmbiguity(t *testing.T) {
	m, uid := fixture(t)
	pod, service, ok := m.Resolve(100, Established, 40000, netip.MustParseAddrPort("10.96.0.20:5432"))
	if !ok || pod.PodUID != uid || service.UID != "svc-pg" || service.Match != "cluster_ip" {
		t.Fatalf("bad outgoing attribution: %+v %+v", pod, service)
	}
	_, service, _ = m.Resolve(100, Attempt, 0, netip.MustParseAddrPort("[fd00::10]:8080"))
	if service.UID != "svc-api" {
		t.Fatal("IPv6 VIP not resolved")
	}
	_, service, _ = m.Resolve(100, Accept, 8080, netip.MustParseAddrPort("10.0.0.3:40000"))
	if service.UID != "svc-api" || service.Match != "endpoint_membership" {
		t.Fatalf("bad incoming attribution: %+v", service)
	}
	m.snapshot.Membership[membershipKey(uid, 8080)] = append(m.snapshot.Membership[membershipKey(uid, 8080)], ServiceIdentity{UID: "second-service"})
	_, service, _ = m.Resolve(100, Accept, 8080, netip.MustParseAddrPort("10.0.0.3:40000"))
	if service.UID != "" || service.Match != "ambiguous" {
		t.Fatalf("must not guess one of several services: %+v", service)
	}
	if _, _, ok := m.Resolve(999, Accept, 8080, netip.MustParseAddrPort("10.0.0.2:40000")); ok {
		t.Fatal("IP address must not substitute for cgroup ownership")
	}
}

func TestCgroupScanAndPodUIDIsolation(t *testing.T) {
	m, uid := fixture(t)
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "cgroup.controllers"), []byte("cpu memory"), 0600); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(root, "kubepods.slice", "kubepods-burstable-pod"+strings.ReplaceAll(uid, "-", "_")+".slice", "cri-containerd-container.scope")
	if err := os.MkdirAll(path, 0700); err != nil {
		t.Fatal(err)
	}
	cgroups, err := scanCgroups(root, m.snapshot.Pods)
	if err != nil || len(cgroups) != 2 {
		t.Fatalf("cgroups=%v err=%v", cgroups, err)
	}
	for _, got := range cgroups {
		if got != uid {
			t.Fatalf("wrong Pod UID %q", got)
		}
	}
	monitor := NewMonitor(m)
	now := time.Now()
	event := Event{Cgroup: 100, Kind: Attempt, Remote: netip.MustParseAddrPort("10.96.0.20:5432"), When: now}
	monitor.Observe(event)
	newPod := m.snapshot.Pods[uid]
	newPod.PodUID = "new-uid"
	m.snapshot.Pods[newPod.PodUID] = newPod // Same name and IP, different Pod instance.
	m.snapshot.Cgroups[101] = newPod.PodUID
	event.Cgroup = 101
	monitor.Observe(event)
	if len(monitor.series) != 2 {
		t.Fatal("Pod recreation merged counters")
	}
}

func TestLifecycleCountersHistogramAndRates(t *testing.T) {
	m, _ := fixture(t)
	monitor := NewMonitor(m)
	now := time.Now()
	event := Event{Cgroup: 100, Kind: Attempt, Remote: netip.MustParseAddrPort("10.96.0.20:5432"), When: now}
	monitor.Observe(event)
	event.Kind = Established
	event.Duration = 2 * time.Millisecond
	monitor.Observe(event)
	event.Kind = Attempt
	monitor.Observe(event)
	event.Kind = ConnectError
	event.Error = 111
	monitor.Observe(event)
	for _, s := range monitor.series {
		if s.Attempts != 2 || s.Established != 1 || s.Errors != 1 || s.DurationCount != 1 || s.DurationSum != .002 {
			t.Fatalf("bad lifecycle accounting: %+v", s)
		}
		out, _, attempts := rates(s, now)
		if out != 1./60 || attempts != 2./60 {
			t.Fatal("bad rolling rate")
		}
		out, _, _ = rates(s, now.Add(61*time.Second))
		if out != 0 {
			t.Fatal("old arrivals leaked into rolling rate")
		}
	}
	response := httptest.NewRecorder()
	monitor.Prometheus(response, httptest.NewRequest("GET", "/metrics", nil))
	if !strings.Contains(response.Body.String(), `service_uid="svc-pg"`) || !strings.Contains(response.Body.String(), `reason="ECONNREFUSED"`) || !strings.Contains(response.Body.String(), `le="+Inf"} 1`) {
		t.Fatal(response.Body.String())
	}
	response = httptest.NewRecorder()
	monitor.PodsJSON(response, httptest.NewRequest("GET", "/pods", nil))
	var result struct {
		Pods []PodSummary `json:"pods"`
	}
	if err := json.Unmarshal(response.Body.Bytes(), &result); err != nil {
		t.Fatal(err)
	}
	if result.Pods[0].ConnectMeanMS == nil || *result.Pods[0].ConnectMeanMS != 2 {
		t.Fatal("missing measured duration")
	}
}

func TestDelayedMetadataAndZeroSampleDuration(t *testing.T) {
	m, _ := fixture(t)
	monitor := NewMonitor(m)
	now := time.Now()
	monitor.Observe(Event{Cgroup: 200, Kind: Accept, LocalPort: 8080, When: now})
	if len(monitor.pending) != 1 {
		t.Fatal("unknown cgroup must wait for metadata")
	}
	m.snapshot.Cgroups[200] = m.snapshot.Cgroups[100]
	monitor.retryPending(now.Add(time.Second))
	if len(monitor.pending) != 0 {
		t.Fatal("metadata retry did not consume event")
	}
	response := httptest.NewRecorder()
	monitor.PodsJSON(response, httptest.NewRequest("GET", "/pods", nil))
	if !strings.Contains(response.Body.String(), `"connect_mean_ms":null`) || !strings.Contains(response.Body.String(), `"accepted":1`) {
		t.Fatal(response.Body.String())
	}
}

func TestFullRateWindowAndExpiry(t *testing.T) {
	metadata, _ := fixture(t)
	monitor := NewMonitor(metadata)
	// Simulate a minute of runtime; events cannot precede process startup.
	now := time.Now().Add(time.Minute)
	for second := 0; second < 60; second++ {
		for i := 0; i < 20; i++ {
			monitor.Observe(Event{Cgroup: 100, Kind: Accept, LocalPort: 8080, When: now.Add(-time.Duration(second) * time.Second)})
		}
	}
	for _, series := range monitor.series {
		_, perSecond, _ := rates(series, now)
		if perSecond != 20 {
			t.Fatalf("full window: got %g/s, want 20/s", perSecond)
		}
		_, perSecond, _ = rates(series, now.Add(30*time.Second))
		if perSecond != 10 {
			t.Fatalf("half window: got %g/s, want 10/s", perSecond)
		}
		_, perSecond, _ = rates(series, now.Add(60*time.Second))
		if perSecond != 0 {
			t.Fatalf("expired window: got %g/s", perSecond)
		}
	}
}
