package groupdetector

import (
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
)

type Dependency struct {
	Service   string `json:"service"`
	Direction string `json:"direction"`
}
type ReplicaGroup struct {
	Name         string            `json:"name"`
	Namespace    string            `json:"namespace"`
	Selector     map[string]string `json:"selector"`
	Replicas     int               `json:"replicas"`
	Generators   []Permutation     `json:"generators"`
	Dependencies []Dependency      `json:"dependencies"`
}
type Config struct {
	CommonLimits      map[string]float64 `json:"common_limits,omitempty"`
	WindowSeconds     int                `json:"window_seconds"`
	ConfirmWindows    int                `json:"confirm_windows"`
	MinSamples        uint64             `json:"min_samples"`
	MinOrbitEvents    uint64             `json:"min_orbit_events"`
	RelativeThreshold float64            `json:"relative_threshold"`
	MADMultiplier     float64            `json:"mad_multiplier"`
	RateFloor         float64            `json:"rate_floor_per_second"`
	LatencyFloorMS    float64            `json:"latency_floor_ms"`
	ErrorRatioFloor   float64            `json:"error_ratio_floor"`
	Groups            []ReplicaGroup     `json:"groups"`
}

func LoadConfig(path string) (Config, error) {
	f, err := os.Open(path)
	if err != nil {
		return Config{}, err
	}
	defer f.Close()
	var c Config
	d := json.NewDecoder(f)
	d.DisallowUnknownFields()
	if err := d.Decode(&c); err != nil {
		return c, err
	}
	if err := d.Decode(new(any)); err != io.EOF {
		return c, fmt.Errorf("unexpected trailing config data")
	}
	return c, c.Validate()
}
func (c Config) Validate() error {
	for metric, limit := range c.CommonLimits {
		if (metric != "connect_mean_ms" && metric != "error_ratio") || math.IsNaN(limit) || math.IsInf(limit, 0) || limit <= 0 || (metric == "error_ratio" && limit > 1) {
			return fmt.Errorf("invalid common-mode absolute limit %q", metric)
		}
	}
	for _, value := range []float64{c.RelativeThreshold, c.MADMultiplier, c.RateFloor, c.LatencyFloorMS, c.ErrorRatioFloor} {
		if math.IsNaN(value) || math.IsInf(value, 0) {
			return fmt.Errorf("thresholds must be finite")
		}
	}
	if c.WindowSeconds < 10 || c.WindowSeconds > 300 || c.ConfirmWindows < 1 || c.ConfirmWindows > 10 {
		return fmt.Errorf("invalid window/confirmation count")
	}
	if c.MinSamples < 5 || c.MinOrbitEvents < 10 || c.RelativeThreshold <= 0 || c.MADMultiplier <= 0 || c.RateFloor <= 0 || c.LatencyFloorMS <= 0 || c.ErrorRatioFloor <= 0 || c.ErrorRatioFloor > 1 {
		return fmt.Errorf("positive sample/threshold settings required")
	}
	if len(c.Groups) < 1 || len(c.Groups) > 8 {
		return fmt.Errorf("configure 1..8 replica groups")
	}
	names := map[string]bool{}
	for _, r := range c.Groups {
		if r.Name == "" || names[r.Name] || r.Namespace == "" || len(r.Selector) == 0 || r.Replicas < 3 || r.Replicas > 5 || len(r.Generators) == 0 || len(r.Dependencies) == 0 {
			return fmt.Errorf("invalid replica group %q", r.Name)
		}
		names[r.Name] = true
		if _, err := Generate(r.Replicas, r.Generators); err != nil {
			return err
		}
		deps := map[Dependency]bool{}
		for _, d := range r.Dependencies {
			if d.Service == "" || (d.Direction != "inbound" && d.Direction != "outbound") || deps[d] {
				return fmt.Errorf("invalid/duplicate dependency in %s", r.Name)
			}
			deps[d] = true
		}
	}
	return nil
}
