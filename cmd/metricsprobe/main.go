// metricsprobe scrapes API metrics concurrently from inside the kind node.
package main

import (
	"encoding/json"
	"io"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"
)

type Target struct {
	UID string `json:"pod_uid"`
	URL string `json:"url"`
}
type Sample struct {
	UID     string `json:"uid"`
	Metrics string `json:"metrics"`
	Error   string `json:"error,omitempty"`
}

func main() {
	b, e := os.ReadFile(os.Args[1])
	if e != nil {
		panic(e)
	}
	var targets []Target
	if e = json.Unmarshal(b, &targets); e != nil {
		panic(e)
	}
	samples := make([]Sample, len(targets))
	var wg sync.WaitGroup
	client := http.Client{Timeout: 2 * time.Second}
	for i, t := range targets {
		wg.Add(1)
		go func(i int, t Target) {
			defer wg.Done()
			s := &samples[i]
			s.UID = t.UID
			u := strings.TrimSuffix(t.URL, "/api/items/1") + "/metrics"
			r, err := client.Get(u)
			if err != nil {
				s.Error = err.Error()
				return
			}
			defer r.Body.Close()
			if r.StatusCode != 200 {
				s.Error = r.Status
				return
			}
			b, err := io.ReadAll(io.LimitReader(r.Body, 128*1024))
			if err != nil {
				s.Error = err.Error()
				return
			}
			s.Metrics = string(b)
		}(i, t)
	}
	wg.Wait()
	if e = json.NewEncoder(os.Stdout).Encode(samples); e != nil {
		panic(e)
	}
}
