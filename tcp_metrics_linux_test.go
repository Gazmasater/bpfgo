//go:build linux

package main

import (
	"errors"
	"net"
	"os"
	"syscall"
	"testing"
	"time"
	"unsafe"

	"bpfgo/internal/kubemetrics"
)

// Go's network poller uses nonblocking connect: EINPROGRESS must remain pending
// until inet_sock_set_state reports ESTABLISHED or an error. Read the entire
// collection window to detect duplicate terminal events, not just missing ones.
func TestIntegrationTCPMetricsLifecycle(t *testing.T) {
	requireIntegration(t)
	var objects bpfObjects
	if err := loadBpfObjects(&objects, nil); err != nil {
		t.Fatalf("load BPF objects: %+v", err)
	}
	t.Cleanup(func() { _ = objects.Close() })
	reader, _, err := openPerfReaderTotalBudget(objects.TcpMetricEvents, 2)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = reader.Close() })
	legacy, _, err := openPerfReaderTotalBudget(objects.TraceEvents, 2)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = legacy.Close() })
	if err := objects.TcpMetricsConfig.Put(uint32(0), uint8(1)); err != nil {
		t.Fatal(err)
	}
	groups := buildProbeGroups(&objects, false, false, false)
	groups = append(groups, probeGroup{name: "TCP lifecycle", required: true, probes: []tracepointProbe{
		tracepoint("sock", "inet_sock_set_state", objects.TraceTcpMetricState),
	}})
	links, err := attachProbeGroups(groups)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { closeLinks(links) })
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	port := uint16(listener.Addr().(*net.TCPAddr).Port)
	done := make(chan error, 1)
	go func() {
		conn, err := listener.Accept()
		if err == nil {
			err = conn.Close()
		}
		done <- err
	}()
	client, err := net.DialTimeout("tcp4", listener.Addr().String(), time.Second)
	if err != nil {
		t.Fatal(err)
	}
	client.Close()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	listener.Close()
	if client, err = net.DialTimeout("tcp4", address, time.Second); err == nil {
		client.Close()
		t.Fatal("expected connection refused")
	} else if !errors.Is(err, syscall.ECONNREFUSED) {
		t.Fatalf("unexpected dial error: %v", err)
	}

	counts := map[uint8]int{}
	reader.SetDeadline(time.Now().Add(500 * time.Millisecond))
	for {
		record, err := reader.Read()
		if errors.Is(err, os.ErrDeadlineExceeded) {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		if record.LostSamples != 0 {
			t.Fatalf("lost %d events", record.LostSamples)
		}
		if len(record.RawSample) < int(unsafe.Sizeof(bpfTcpMetricEvent{})) {
			continue
		}
		event := *(*bpfTcpMetricEvent)(unsafe.Pointer(&record.RawSample[0]))
		if event.RemotePort != port && !(event.Kind == kubemetrics.Accept && event.LocalPort == port) {
			continue
		}
		if event.CgroupId == 0 {
			t.Fatal("missing owning cgroup")
		}
		counts[event.Kind]++
		if event.Kind == kubemetrics.Attempt {
			t.Logf("local PID=%d, kernel TGID=%d", os.Getpid(), event.Tgid)
		}
		if event.Kind == kubemetrics.Established && (event.DurationNs == 0 || event.TsNs <= event.StartNs) {
			t.Fatalf("invalid handshake timing: %+v", event)
		}
		if event.Kind == kubemetrics.ConnectError && event.Error != int32(syscall.ECONNREFUSED) {
			t.Fatalf("expected ECONNREFUSED, got %d", event.Error)
		}
	}
	for kind, want := range map[uint8]int{kubemetrics.Attempt: 2, kubemetrics.Established: 1, kubemetrics.ConnectError: 1, kubemetrics.Accept: 1} {
		if counts[kind] != want {
			t.Errorf("kind %d: got %d, want %d (all: %v)", kind, counts[kind], want, counts)
		}
	}
	legacy.SetDeadline(time.Now().Add(100 * time.Millisecond))
	seen := map[uint8]bool{}
	for {
		record, err := legacy.Read()
		if errors.Is(err, os.ErrDeadlineExceeded) {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		if len(record.RawSample) < int(unsafe.Sizeof(bpfTraceInfo{})) {
			continue
		}
		event := *(*bpfTraceInfo)(unsafe.Pointer(&record.RawSample[0]))
		if event.Sport == port || event.Dport == port {
			t.Logf("legacy event=%d TGID=%d", event.Event, event.Tgid)
			seen[event.Event] = true
		}
	}
	if !seen[EV_CONNECT] || !seen[EV_ACCEPT] {
		t.Fatalf("missing legacy TCP events: %v", seen)
	}
}
