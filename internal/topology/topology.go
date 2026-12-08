// Package topology defines immutable identities shared by comparison modes.
package topology

type Pod struct {
	UID     string `json:"uid"`
	Name    string `json:"name"`
	Color   string `json:"color"` // namespace + Node UID + revision/image/config signature
	Service string `json:"service"`
}
type Edge struct {
	Pod       int    `json:"pod"`
	Service   string `json:"service"`
	Direction string `json:"direction"`
}
type Graph struct {
	Pods       []Pod   `json:"pods"`
	Edges      []Edge  `json:"edges"`
	Generators [][]int `json:"generators"`
}
