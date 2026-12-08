package groupdetector

// CommonComparison is independent of the peer median. A simultaneous rise
// cannot be detected by subtracting a baseline that rises with every member.
type CommonComparison struct {
	Metric      string      `json:"metric"`
	Limit       float64     `json:"absolute_limit"`
	State       string      `json:"state"`
	Eligible    int         `json:"eligible_members"`
	Breaching   int         `json:"breaching_members"`
	Required    int         `json:"required_members"`
	Consecutive int         `json:"consecutive_windows"`
	Values      []Deviation `json:"values"`
}

func (e *Engine) compareCommon(orbit OrbitResult, metric string, limit float64, valid bool) CommonComparison {
	c := CommonComparison{Metric: metric, Limit: limit, State: "insufficient_data", Required: len(orbit.Members), Values: []Deviation{}}
	key := orbit.ID + "/common/" + metric
	for _, p := range orbit.Members {
		d := Deviation{Pod: p.Pod, UID: p.UID, State: "insufficient_data", Value: p.MeanMS, Samples: p.Established}
		if metric == "error_ratio" {
			d.Value, d.Samples = p.ErrorRatio, p.Established+p.Errors
		}
		if valid && d.Value != nil && d.Samples >= e.config.MinSamples {
			c.Eligible++
			d.State = "normal"
			d.Delta = ptr(*d.Value - limit)
			d.Score = ptr(*d.Value / limit)
			if *d.Value > limit {
				c.Breaching++
				d.State = "breach"
			}
		}
		c.Values = append(c.Values, d)
	}
	if c.Eligible != c.Required || c.Required < 3 {
		delete(e.streak, key)
		return c
	}
	c.State = "normal"
	if c.Breaching == c.Required {
		e.streak[key]++
		c.Consecutive = e.streak[key]
		c.State = "suspect"
		if c.Consecutive >= e.config.ConfirmWindows {
			c.State = "anomalous"
		}
	} else {
		delete(e.streak, key)
	}
	return c
}
