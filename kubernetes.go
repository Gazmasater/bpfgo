package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log"
	"net/netip"
	"os"
	"time"
	"unsafe"

	"bpfgo/internal/groupdetector"
	"bpfgo/internal/kubemetrics"
	"github.com/cilium/ebpf/perf"
)

var (
	flgKubernetes    = flag.Bool("kubernetes", false, "collect TCP lifecycle metrics with Kubernetes identities")
	flgNodeName      = flag.String("nodeName", os.Getenv("NODE_NAME"), "Kubernetes node of this DaemonSet instance")
	flgKubeNamespace = flag.String("kubeNamespace", "", "namespace to observe (empty means all)")
	flgCgroupRoot    = flag.String("cgroupRoot", "/host-cgroup", "read-only node cgroup v2 mount")
	flgGroupsConfig  = flag.String("groupsConfig", "", "explicit replica permutations and detector settings (JSON)")
)

func startKubernetesMetrics(objects *bpfObjects) (*kubemetrics.Monitor, func(), error) {
	metadata, err := kubemetrics.NewMetadata(*flgKubeNamespace, *flgNodeName, *flgCgroupRoot)
	if err != nil {
		return nil, nil, err
	}
	ctx, cancel := context.WithCancel(context.Background())
	if err = metadata.Refresh(ctx); err != nil {
		cancel()
		return nil, nil, fmt.Errorf("initial metadata: %w", err)
	}
	reader, _, err := openPerfReaderTotalBudget(objects.TcpMetricEvents, 4)
	if err != nil {
		cancel()
		return nil, nil, err
	}
	if err = objects.TcpMetricsConfig.Put(uint32(0), uint8(1)); err != nil {
		reader.Close()
		cancel()
		return nil, nil, err
	}
	monitor := kubemetrics.NewMonitor(metadata)
	if *flgGroupsConfig != "" {
		config, err := groupdetector.LoadConfig(*flgGroupsConfig)
		if err == nil {
			err = monitor.ConfigureGroups(config)
		}
		if err != nil {
			reader.Close()
			cancel()
			return nil, nil, fmt.Errorf("group detector: %w", err)
		}
	}
	go monitor.Run(ctx)
	go func() {
		defer monitor.ReaderStopped()
		for {
			record, err := reader.Read()
			if err != nil {
				if !errors.Is(err, perf.ErrClosed) {
					log.Printf("TCP metrics reader stopped: %v", err)
				}
				return
			}
			if record.LostSamples > 0 {
				monitor.PerfLost(record.LostSamples)
				continue
			}
			if len(record.RawSample) < int(unsafe.Sizeof(bpfTcpMetricEvent{})) {
				monitor.PerfLost(1)
				continue
			}
			event := *(*bpfTcpMetricEvent)(unsafe.Pointer(&record.RawSample[0]))
			monitor.Observe(kubemetrics.Event{Cgroup: event.CgroupId, Kind: event.Kind, LocalPort: event.LocalPort,
				Remote: netip.AddrPortFrom(kubemetrics.ParseIP(event.Family, event.RemoteIp), event.RemotePort),
				Error:  event.Error, Duration: time.Duration(event.DurationNs), When: time.Now()})
		}
	}()
	go func() {
		ticker := time.NewTicker(2 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				var totals [2]uint64
				for key := uint32(0); key < 2; key++ {
					var values []uint64
					if err := objects.TcpMetricDrops.Lookup(key, &values); err == nil {
						for _, value := range values {
							totals[key] += value
						}
					}
				}
				monitor.KernelDrops(totals[0], totals[1])
			}
		}
	}()
	return monitor, func() { cancel(); reader.Close() }, nil
}
