package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"math"
	"net/http"
	"os"
	"sort"
	"sync"
	"time"
)

type sample struct {
	Latency  float64
	Status   int
	Instance string
	Error    string
}

type summary struct {
	StartedAt         string             `json:"started_at"`
	URL               string             `json:"url"`
	DurationSeconds   float64            `json:"duration_seconds"`
	ElapsedSeconds    float64            `json:"elapsed_seconds"`
	TargetRPS         int                `json:"target_rps"`
	Planned           int                `json:"planned"`
	Completed         int                `json:"completed"`
	Successful        int                `json:"successful"`
	Errors            int                `json:"errors"`
	Dropped           int                `json:"dropped"`
	AchievedRPS       float64            `json:"achieved_rps"`
	ErrorRate         float64            `json:"error_rate"`
	SchedulerMaxLagMS float64            `json:"scheduler_max_lag_ms"`
	LatencyMS         map[string]float64 `json:"latency_ms"`
	StatusCodes       map[int]int        `json:"status_codes"`
	Instances         map[string]int     `json:"instances"`
	ErrorTypes        map[string]int     `json:"error_types"`
}

func runLoad(args []string) error {
	flags := flag.NewFlagSet("load", flag.ContinueOnError)
	url := flags.String("url", "http://api:8080/api/items/1", "exact URL requested every time")
	duration := flags.Duration("duration", 60*time.Second, "measurement duration")
	warmup := flags.Duration("warmup", 15*time.Second, "excluded warm-up duration")
	rps := flags.Int("rps", 20, "fixed request arrival rate")
	workers := flags.Int("workers", 16, "maximum in-flight requests")
	expectedInstances := flags.Int("expected-instances", 0, "fail unless this many replicas respond (0 disables)")
	if err := flags.Parse(args); err != nil {
		return err
	}
	if *rps < 1 || *rps > 1000 || *workers < 1 || *workers > 256 || *duration <= 0 || *duration > 10*time.Minute || *warmup < 0 || *warmup > time.Minute || *duration < time.Second/time.Duration(*rps) {
		return errors.New("use rps=1..1000, workers=1..256, duration=one request interval..10m, warmup=0..1m")
	}
	// Each request opens a connection so kube-proxy can choose a replica.
	// This experiment includes TCP setup; it does not model persistent connections.
	transport := &http.Transport{DisableKeepAlives: true, MaxConnsPerHost: *workers, Proxy: http.ProxyFromEnvironment}
	defer transport.CloseIdleConnections()
	client := &http.Client{Transport: transport, Timeout: 3 * time.Second}
	if *warmup > 0 {
		warm := measure(client, *url, *warmup, *rps, *workers)
		if warm.Errors > 0 || warm.Dropped > 0 {
			return fmt.Errorf("warmup failed: %d errors, %d dropped requests", warm.Errors, warm.Dropped)
		}
	}
	result := measure(client, *url, *duration, *rps, *workers)
	encoder := json.NewEncoder(os.Stdout)
	encoder.SetIndent("", "  ")
	if err := encoder.Encode(result); err != nil {
		return err
	}
	if result.Errors > 0 || result.Dropped > 0 {
		return errors.New("measurement contains errors or dropped arrivals")
	}
	if *expectedInstances > 0 && len(result.Instances) != *expectedInstances {
		return fmt.Errorf("expected %d responding replicas, observed %d", *expectedInstances, len(result.Instances))
	}
	return nil
}

func measure(client *http.Client, url string, duration time.Duration, rps, workers int) summary {
	planned := int(duration.Seconds() * float64(rps))
	jobs := make(chan struct{})
	samples := make(chan sample, planned)
	var wg sync.WaitGroup
	for i := 0; i < workers; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for range jobs {
				samples <- requestOnce(client, url)
			}
		}()
	}
	start := time.Now()
	result := summary{StartedAt: start.UTC().Format(time.RFC3339), URL: url, DurationSeconds: duration.Seconds(), TargetRPS: rps, Planned: planned, StatusCodes: map[int]int{}, Instances: map[string]int{}, ErrorTypes: map[string]int{}}
	// First arrival is one interval after start, allowing workers to become ready.
	for i := 1; i <= planned; i++ {
		due := start.Add(time.Duration(i) * time.Second / time.Duration(rps))
		if wait := time.Until(due); wait > 0 {
			time.Sleep(wait)
		}
		lag := float64(time.Since(due).Nanoseconds()) / 1e6
		if lag > result.SchedulerMaxLagMS {
			result.SchedulerMaxLagMS = lag
		}
		select {
		case jobs <- struct{}{}:
		default:
			result.Dropped++
		}
	}
	close(jobs)
	wg.Wait()
	close(samples)
	result.ElapsedSeconds = time.Since(start).Seconds()
	latencies := make([]float64, 0, planned)
	var sum float64
	for s := range samples {
		result.Completed++
		latencies = append(latencies, s.Latency)
		sum += s.Latency
		if s.Status > 0 {
			result.StatusCodes[s.Status]++
		}
		if s.Error != "" {
			result.Errors++
			result.ErrorTypes[s.Error]++
		} else {
			result.Successful++
			result.Instances[s.Instance]++
		}
	}
	sort.Float64s(latencies)
	result.LatencyMS = map[string]float64{"p50": percentile(latencies, .50), "p95": percentile(latencies, .95), "p99": percentile(latencies, .99), "max": percentile(latencies, 1)}
	if result.Completed > 0 {
		result.LatencyMS["mean"] = sum / float64(result.Completed)
	}
	result.AchievedRPS = float64(result.Completed) / result.ElapsedSeconds
	if result.Planned > 0 {
		result.ErrorRate = float64(result.Errors+result.Dropped) / float64(result.Planned)
	}
	return result
}

func requestOnce(client *http.Client, url string) (s sample) {
	start := time.Now()
	defer func() { s.Latency = float64(time.Since(start).Nanoseconds()) / 1e6 }()
	response, err := client.Get(url)
	if err != nil {
		s.Error = "transport"
		return
	}
	defer response.Body.Close()
	s.Status = response.StatusCode
	if response.StatusCode != http.StatusOK {
		io.Copy(io.Discard, io.LimitReader(response.Body, 4096))
		s.Error = "http_status"
		return
	}
	var body item
	if err := json.NewDecoder(io.LimitReader(response.Body, 4096)).Decode(&body); err != nil {
		s.Error = "invalid_json"
		return
	}
	if body.ID != 1 || body.Name != "baseline" || body.Value != 42 || body.Instance == "" {
		s.Error = "unexpected_body"
		return
	}
	s.Instance = body.Instance
	return
}

// Nearest-rank percentile. Input must be sorted.
func percentile(sorted []float64, p float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	i := int(math.Ceil(float64(len(sorted))*p)) - 1
	if i < 0 {
		i = 0
	}
	if i >= len(sorted) {
		i = len(sorted) - 1
	}
	return sorted[i]
}
