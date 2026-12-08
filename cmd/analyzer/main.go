//go:build linux

// analyzer runs one comparison implementation against an immutable window log.
package main

import (
	"bpfgo/internal/anomaly"
	"bpfgo/internal/metrics"
	"bufio"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"
)

func cpu() float64 {
	var r syscall.Rusage
	if err := syscall.Getrusage(syscall.RUSAGE_SELF, &r); err != nil {
		panic(err)
	}
	return float64(r.Utime.Sec+r.Stime.Sec) + float64(r.Utime.Usec+r.Stime.Usec)/1e6
}
func rss() uint64 {
	b, err := os.ReadFile("/proc/self/statm")
	if err != nil {
		panic(err)
	}
	parts := strings.Fields(string(b))
	pages, err := strconv.ParseUint(parts[1], 10, 64)
	if err != nil {
		panic(err)
	}
	return pages * uint64(os.Getpagesize())
}
func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
func run() error {
	input := flag.String("input", "", "immutable input dataset JSON")
	mode := flag.String("mode", "orbits", "individual, service, service-residual, orbits")
	out := flag.String("output", "", "optional prediction JSONL")
	bench := flag.Duration("benchmark", 0, "minimum benchmark wall duration, zero disables")
	flag.Parse()
	runtime.GOMAXPROCS(1)
	b, err := os.ReadFile(*input)
	if err != nil {
		return err
	}
	var d metrics.Dataset
	if err = json.Unmarshal(b, &d); err != nil {
		return err
	}
	if len(d.Frames) == 0 || d.MinSamples < 1 {
		return fmt.Errorf("empty/invalid dataset")
	}
	setupStart, setupWall := cpu(), time.Now()
	a, err := anomaly.New(*mode, d.Graph, d.MinSamples)
	if err != nil {
		return err
	}
	setupCPU := cpu() - setupStart
	setupWallSeconds := time.Since(setupWall).Seconds()
	var output *os.File
	var writer *bufio.Writer
	if *out != "" {
		output, err = os.Create(*out)
		if err != nil {
			return err
		}
		defer output.Close()
		writer = bufio.NewWriter(output)
	}
	outputBytes := 0
	pipelineStart := cpu()
	for _, f := range d.Frames {
		r := a.Step(f.Window)
		data, e := json.Marshal(r)
		if e != nil {
			return e
		}
		outputBytes += len(data) + 1
		if writer != nil {
			if _, err = writer.Write(append(data, '\n')); err != nil {
				return err
			}
		}
	}
	if writer != nil {
		if err = writer.Flush(); err != nil {
			return err
		}
	}
	pipelineCPU := cpu() - pipelineStart
	result := map[string]any{"mode": *mode, "pods": len(d.Graph.Pods), "source": d.Source, "frames": len(d.Frames), "input_file_bytes": len(b), "output_bytes": outputBytes, "evaluation_cpu_seconds": pipelineCPU, "model_payload_bytes": a.ModelBytes(), "state_payload_bytes": a.StateBytes(), "gomaxprocs": 1, "go_version": runtime.Version()}
	result["setup_cpu_seconds"] = setupCPU
	result["setup_wall_seconds"] = setupWallSeconds
	if *bench > 0 {
		// Warm caches/JIT-free Go paths; do not time JSON parsing or topology setup.
		for i := 0; i < 50; i++ {
			a.Reset()
			for _, f := range d.Frames {
				a.Step(f.Window)
			}
		}
		runtime.GC()
		var before, after runtime.MemStats
		runtime.ReadMemStats(&before)
		startCPU, start := cpu(), time.Now()
		passes := 0
		checksum := 0
		for time.Since(start) < *bench {
			for k := 0; k < 32; k++ {
				a.Reset()
				for _, f := range d.Frames {
					r := a.Step(f.Window)
					checksum += len(r.Affected)
					if r.ServiceAlert {
						checksum++
					}
				}
				passes++
			}
		}
		elapsedCPU, wall := cpu()-startCPU, time.Since(start).Seconds()
		runtime.ReadMemStats(&after)
		windows := passes * len(d.Frames)
		result["core_cpu_ns_per_window"] = elapsedCPU * 1e9 / float64(windows)
		result["core_wall_ns_per_window"] = wall * 1e9 / float64(windows)
		result["benchmark_cpu_seconds"] = elapsedCPU
		result["benchmark_passes"] = passes
		result["checksum"] = checksum
		result["allocated_bytes_per_window"] = float64(after.TotalAlloc-before.TotalAlloc) / float64(windows)
		result["allocations_per_window"] = float64(after.Mallocs-before.Mallocs) / float64(windows)
		// A separate hot-loop serialization benchmark records mode-native export cost.
		runtime.GC()
		runtime.ReadMemStats(&before)
		startCPU, start = cpu(), time.Now()
		passes = 0
		bytes := 0
		for time.Since(start) < *bench {
			a.Reset()
			for _, f := range d.Frames {
				data, e := json.Marshal(a.Step(f.Window))
				if e != nil {
					return e
				}
				bytes += len(data) + 1
			}
			passes++
		}
		result["export_cpu_ns_per_window"] = (cpu() - startCPU) * 1e9 / float64(passes*len(d.Frames))
		result["export_wall_ns_per_window"] = time.Since(start).Seconds() * 1e9 / float64(passes*len(d.Frames))
		runtime.ReadMemStats(&after)
		result["export_allocated_bytes_per_window"] = float64(after.TotalAlloc-before.TotalAlloc) / float64(passes*len(d.Frames))
		result["export_allocations_per_window"] = float64(after.Mallocs-before.Mallocs) / float64(passes*len(d.Frames))
		result["export_checksum_bytes"] = bytes
		runtime.GC()
		result["rss_bytes"] = rss()
		var usage syscall.Rusage
		syscall.Getrusage(syscall.RUSAGE_SELF, &usage)
		// RUSAGE maxrss may retain the launcher's pre-exec high-water mark;
		// it is diagnostic only, never the analyzer's RSS/peak comparison.
		result["launcher_inclusive_maxrss_bytes"] = uint64(usage.Maxrss) * 1024
		// Amplify retained analyzer state so tiny models exceed heap measurement noise.
		copies := min(4096, max(32, 4*1024*1024/a.StateBytes()))
		held := make([]*anomaly.Analyzer, copies)
		runtime.GC()
		runtime.ReadMemStats(&before)
		for i := range held {
			held[i], err = anomaly.New(*mode, d.Graph, d.MinSamples)
			if err != nil {
				return err
			}
		}
		runtime.GC()
		runtime.ReadMemStats(&after)
		runtime.KeepAlive(held)
		runtime.KeepAlive(d)
		runtime.KeepAlive(a)
		result["memory_probe_copies"] = copies
		result["retained_heap_bytes_per_analyzer"] = float64(int64(after.HeapAlloc)-int64(before.HeapAlloc)) / float64(copies)
	}
	return json.NewEncoder(os.Stdout).Encode(result)
}
