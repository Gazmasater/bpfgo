//go:build linux

package main

import (
	"net"
	"os"
	"testing"
	"time"
	"unsafe"
)

var integrationTGID int // integration tests run sequentially in this process

// bpf_get_current_pid_tgid reports an initial-namespace TGID. os.Getpid reports
// the calling namespace's PID, including in WSL and Docker --pid=host. Discover
// our TGID from an existing connect event for a uniquely allocated loopback
// listener, without weakening the PID filtering assertions in the tests.
func integrationKernelPID(t *testing.T) int {
	t.Helper()
	if integrationTGID != 0 {
		return integrationTGID
	}
	requireIntegration(t)
	var objects bpfObjects
	if err := loadBpfObjects(&objects, nil); err != nil {
		t.Fatal(err)
	}
	defer objects.Close()
	reader, _, err := openPerfReaderTotalBudget(objects.TraceEvents, 1)
	if err != nil {
		t.Fatal(err)
	}
	defer reader.Close()
	links, err := attachProbeGroups(buildProbeGroups(&objects, false, false, false))
	if err != nil {
		t.Fatal(err)
	}
	defer closeLinks(links)
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	port := uint16(listener.Addr().(*net.TCPAddr).Port)
	conn, err := net.DialTimeout("tcp4", listener.Addr().String(), time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	reader.SetDeadline(time.Now().Add(2 * time.Second))
	for {
		record, err := reader.Read()
		if err != nil {
			t.Fatalf("discover kernel TGID: %v", err)
		}
		if record.LostSamples > 0 {
			t.Fatalf("lost %d PID discovery events", record.LostSamples)
		}
		if len(record.RawSample) < int(unsafe.Sizeof(bpfTraceInfo{})) {
			continue
		}
		event := *(*bpfTraceInfo)(unsafe.Pointer(&record.RawSample[0]))
		if event.Event == EV_CONNECT && event.Dport == port && event.Tgid != 0 {
			integrationTGID = int(event.Tgid)
			t.Logf("integration PID: local=%d kernel=%d", os.Getpid(), integrationTGID)
			return integrationTGID
		}
	}
}
