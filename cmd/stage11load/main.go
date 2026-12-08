// stage11load is an isolated rate-range extension of frozen stage9 faultload.
// faultload keeps equal, bounded traffic flowing to each Pod even when database
// failures make its readiness probe fail. Expected HTTP errors are recorded.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

type Target struct {
	Pod string `json:"pod"`
	UID string `json:"pod_uid"`
	URL string `json:"url"`
}
type Sample struct {
	StartedElapsed   float64 `json:"started_elapsed_seconds"`
	ScheduledElapsed float64 `json:"scheduled_elapsed_seconds"`
	StartedUTC       string  `json:"started_utc"`
	CompletedUTC     string  `json:"completed_utc"`
	ResponseBody     string  `json:"response_body,omitempty"`
	Pod              string  `json:"pod"`
	UID              string  `json:"pod_uid"`
	Sequence         int     `json:"sequence"`
	Elapsed          float64 `json:"elapsed_seconds"`
	LatencyMS        float64 `json:"latency_ms"`
	Status           int     `json:"status"`
	Error            string  `json:"error,omitempty"`
	Rate             float64 `json:"offered_rps_per_pod,omitempty"`
}

func run() error {
	stopPath := flag.String("stop", "", "stop the driver whose output path is given")
	input := flag.String("targets", "", "JSON target list")
	out := flag.String("output", "", "JSONL output file")
	startDelay := flag.Duration("start-delay", 0, "wait before load so Pod metadata can settle, 0..1m")
	rps := flag.Float64("rps", 5, "requests per second per Pod")
	duration := flag.Duration("duration", 20*time.Minute, "bounded duration")
	ratesFlag := flag.String("rates", "", "optional comma-separated per-Pod RPS ramp (each 0.1..1000)")
	step := flag.Duration("step", 20*time.Second, "duration of each ramp level")
	drain := flag.Duration("drain", 0, "allow in-flight requests to finish after scheduling stops (0 preserves immediate cancellation)")
	workerCount := flag.Int("workers", 16, "bounded concurrent requests per Pod, 1..64")
	flag.Parse()
	if *stopPath != "" {
		b, err := os.ReadFile(*stopPath + ".pid")
		if err != nil {
			return err
		}
		pid, err := strconv.Atoi(strings.TrimSpace(string(b)))
		if err != nil || pid <= 1 {
			return fmt.Errorf("invalid driver PID")
		}
		b, err = os.ReadFile(fmt.Sprintf("/proc/%d/cmdline", pid))
		if err != nil {
			return err
		}
		args := strings.Split(string(b), "\x00")
		matched := false
		for i := 1; i < len(args); i++ {
			if args[i-1] == "-output" && args[i] == *stopPath {
				matched = true
			}
		}
		if !matched || filepath.Base(args[0]) != "bpfgo-faultload" {
			return fmt.Errorf("driver PID identity mismatch")
		}
		return syscall.Kill(pid, syscall.SIGTERM)
	}
	if *rps < 0.1 || *rps > 1000 || *duration <= 0 || *duration > 30*time.Minute || *step < time.Second {
		return fmt.Errorf("invalid rate/duration")
	}
	if *drain < 0 || *drain > 10*time.Second || *workerCount < 1 || *workerCount > 64 || *startDelay < 0 || *startDelay > time.Minute {
		return fmt.Errorf("invalid drain/workers")
	}
	rates := []float64{*rps}
	if *ratesFlag != "" {
		rates = nil
		for _, v := range strings.Split(*ratesFlag, ",") {
			n, e := strconv.ParseFloat(v, 64)
			if e != nil || n < 0.1 || n > 1000 {
				return fmt.Errorf("invalid ramp rate")
			}
			rates = append(rates, n)
		}
		if *step < time.Second {
			return fmt.Errorf("step must be at least one second")
		}
	}
	b, err := os.ReadFile(*input)
	if err != nil {
		return err
	}
	var targets []Target
	if err = json.Unmarshal(b, &targets); err != nil {
		return err
	}
	if len(targets) < 1 || len(targets) > 100 {
		return fmt.Errorf("one to 100 targets required")
	}
	f := os.Stdout
	if *out != "-" {
		f, err = os.OpenFile(*out, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return err
		}
		defer f.Close()
		if err = os.WriteFile(*out+".pid", []byte(strconv.Itoa(os.Getpid())), 0600); err != nil {
			return err
		}
		defer os.Remove(*out + ".pid")
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	if *startDelay > 0 {
		timer := time.NewTimer(*startDelay)
		defer timer.Stop()
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-timer.C:
		}
	}
	requestCtx, cancelRequests := context.WithTimeout(ctx, *duration+*drain)
	defer cancelRequests()
	ctx, cancel := context.WithTimeout(ctx, *duration)
	defer cancel()
	start := time.Now()
	rateAt := func() float64 { return rates[min(int(time.Since(start) / *step), len(rates)-1)] }
	var mu sync.Mutex
	encoder := json.NewEncoder(f)
	var writeErr error
	write := func(s Sample) {
		mu.Lock()
		defer mu.Unlock()
		if writeErr == nil {
			writeErr = encoder.Encode(s)
			if writeErr != nil {
				cancel()
				cancelRequests()
			}
		}
	}
	var all sync.WaitGroup
	for _, target := range targets {
		all.Add(1)
		go func(target Target) {
			defer all.Done()
			transport := &http.Transport{DisableKeepAlives: true, MaxConnsPerHost: *workerCount}
			defer transport.CloseIdleConnections()
			client := &http.Client{Transport: transport, Timeout: 3 * time.Second}
			type job struct {
				sequence int
				due      time.Time
			}
			jobs := make(chan job)
			var workers sync.WaitGroup
			for i := 0; i < *workerCount; i++ {
				workers.Add(1)
				go func() {
					defer workers.Done()
					for task := range jobs {
						sequence := task.sequence
						s := Sample{Pod: target.Pod, UID: target.UID, Sequence: sequence}
						s.Rate = rateAt()
						requestStart := time.Now()
						s.StartedElapsed = requestStart.Sub(start).Seconds()
						s.ScheduledElapsed = task.due.Sub(start).Seconds()
						s.StartedUTC = requestStart.UTC().Format(time.RFC3339Nano)
						request, _ := http.NewRequestWithContext(requestCtx, http.MethodGet, target.URL, nil)
						response, err := client.Do(request)
						if err != nil {
							s.Error = err.Error()
						} else {
							s.Status = response.StatusCode
							body, readErr := io.ReadAll(io.LimitReader(response.Body, 65536))
							response.Body.Close()
							if s.Status != http.StatusOK {
								s.ResponseBody = string(body[:min(len(body), 1024)])
							}
							if readErr != nil {
								s.Error = readErr.Error()
							} else if s.Status == 200 {
								var item struct {
									ID       int    `json:"id"`
									Name     string `json:"name"`
									Value    int    `json:"value"`
									Instance string `json:"instance"`
								}
								if json.Unmarshal(body, &item) != nil || item.ID != 1 || item.Name != "baseline" || item.Value != 42 || item.Instance != target.Pod {
									s.Error = "unexpected_body"
								}
							}
						}
						completed := time.Now()
						s.LatencyMS = float64(completed.Sub(requestStart)) / float64(time.Millisecond)
						s.CompletedUTC = completed.UTC().Format(time.RFC3339Nano)
						s.Elapsed = completed.Sub(start).Seconds()
						write(s)
					}
				}()
			}
			defer func() { close(jobs); workers.Wait() }()
			due := start
			for sequence := 1; ; sequence++ {
				due = due.Add(time.Duration(float64(time.Second) / rateAt()))
				timer := time.NewTimer(max(0, time.Until(due)))
				select {
				case <-ctx.Done():
					timer.Stop()
					return
				case <-timer.C:
				}
				if ctx.Err() != nil {
					return
				}
				select {
				case jobs <- job{sequence, due}:
				default:
					completed := time.Now()
					write(Sample{Pod: target.Pod, UID: target.UID, Sequence: sequence, ScheduledElapsed: due.Sub(start).Seconds(), Elapsed: completed.Sub(start).Seconds(), Rate: rateAt(), CompletedUTC: completed.UTC().Format(time.RFC3339Nano), Error: "scheduler_dropped"})
				}
			}
		}(target)
	}
	all.Wait()
	if writeErr != nil {
		return writeErr
	}
	if *out == "-" {
		return nil
	}
	return f.Sync()
}
func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
