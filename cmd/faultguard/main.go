// faultguard installs a leased qdisc only in a specified Pod network namespace.
// It pins that namespace, refuses existing custom qdiscs, and removes only its
// own handle on TTL expiry, SIGTERM, or setup failure. It never changes routes,
// firewall rules, the node namespace, or the Windows/VPN network.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"net"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type State struct {
	Phase          string          `json:"phase"`
	Error          string          `json:"error,omitempty"`
	PID            int             `json:"guard_pid"`
	PodUID         string          `json:"pod_uid"`
	PodIP          string          `json:"pod_ip"`
	Destination    string          `json:"destination"`
	Mode           string          `json:"mode"`
	TTLSeconds     float64         `json:"ttl_seconds"`
	AppliedAt      time.Time       `json:"applied_at"`
	ElapsedSeconds float64         `json:"elapsed_seconds"`
	Restored       bool            `json:"restored"`
	Before         json.RawMessage `json:"qdisc_before,omitempty"`
	FaultStats     json.RawMessage `json:"qdisc_fault_stats,omitempty"`
	After          json.RawMessage `json:"qdisc_after,omitempty"`
}

func save(path string, s State) error {
	b, err := json.MarshalIndent(s, "", "  ")
	if err != nil {
		return err
	}
	if err = os.WriteFile(path+".tmp", b, 0600); err != nil {
		return err
	}
	return os.Rename(path+".tmp", path)
}
func command(ns *os.File, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "nsenter", append([]string{"--net=/proc/self/fd/3", "--"}, args...)...)
	cmd.ExtraFiles = []*os.File{ns}
	b, err := cmd.CombinedOutput()
	if err != nil {
		return b, fmt.Errorf("%v: %w: %s", args, err, b)
	}
	return b, nil
}
func qdiscs(ns *os.File) ([]byte, error) {
	return command(ns, "tc", "-s", "-j", "qdisc", "show", "dev", "eth0")
}
func hasOwned(data []byte) bool {
	var q []struct {
		Handle string `json:"handle"`
		Root   bool   `json:"root"`
	}
	if json.Unmarshal(data, &q) != nil {
		return false
	}
	for _, v := range q {
		if v.Root && v.Handle == "4b00:" {
			return true
		}
	}
	return false
}
func stop(path string) error {
	b, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	var s State
	if err = json.Unmarshal(b, &s); err != nil {
		return err
	}
	if s.Phase == "restored" {
		return nil
	}
	cmdline, err := os.ReadFile(fmt.Sprintf("/proc/%d/cmdline", s.PID))
	if err != nil {
		return err
	}
	parts := strings.Split(string(cmdline), "\x00")
	found := false
	for _, part := range parts {
		if part == path {
			found = true
		}
	}
	if !found || len(parts) == 0 || filepath.Base(parts[0]) != "bpfgo-faultguard" {
		return errors.New("guard PID identity mismatch")
	}
	return syscall.Kill(s.PID, syscall.SIGTERM)
}
func run() (err error) {
	pid := flag.Int("sandbox-pid", 0, "Pod sandbox PID inside kind node")
	uid := flag.String("pod-uid", "", "expected Kubernetes Pod UID")
	ip := flag.String("pod-ip", "", "expected Pod IPv4 address")
	dst := flag.String("postgres-ip", "", "PostgreSQL ClusterIP")
	mode := flag.String("mode", "delay", "delay or loss")
	delay := flag.Duration("delay", 80*time.Millisecond, "egress delay of PostgreSQL TCP packets")
	ttl := flag.Duration("ttl", 100*time.Second, "automatic restoration lease, at most 180s")
	path := flag.String("state", "", "state file under /run/bpfgo-faults")
	stopPath := flag.String("stop", "", "stop an existing lease by state file")
	flag.Parse()
	if *stopPath != "" {
		return stop(*stopPath)
	}
	if *pid <= 1 || *uid == "" || net.ParseIP(*ip).To4() == nil || net.ParseIP(*dst).To4() == nil || (*mode != "delay" && *mode != "loss") || *ttl <= 0 || *ttl > 180*time.Second || *delay < 0 || *delay > 300*time.Millisecond || !strings.HasPrefix(filepath.Clean(*path), "/run/bpfgo-faults/") {
		return errors.New("invalid scoped lease arguments")
	}
	if err = os.MkdirAll(filepath.Dir(*path), 0700); err != nil {
		return err
	}
	s := State{Phase: "starting", PID: os.Getpid(), PodUID: *uid, PodIP: *ip, Destination: *dst + ":5432", Mode: *mode, TTLSeconds: ttl.Seconds()}
	if _, statErr := os.Stat(*path); !errors.Is(statErr, os.ErrNotExist) {
		return errors.New("lease state already exists")
	}
	if err = save(*path, s); err != nil {
		return err
	}
	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer cancel()
	ns, err := os.Open(fmt.Sprintf("/proc/%d/ns/net", *pid))
	if err != nil {
		return err
	}
	defer ns.Close()
	self, err := os.Stat("/proc/self/ns/net")
	if err != nil {
		return err
	}
	target, err := ns.Stat()
	if err != nil {
		return err
	}
	if os.SameFile(self, target) {
		return errors.New("refusing to alter node network namespace")
	}
	owned := false
	start := time.Now()
	defer func() {
		if owned {
			stats, inspectErr := qdiscs(ns)
			s.FaultStats = stats
			if inspectErr == nil && hasOwned(stats) {
				_, cleanupErr := command(ns, "tc", "qdisc", "del", "dev", "eth0", "root", "handle", "4b00:")
				if cleanupErr != nil {
					err = errors.Join(err, cleanupErr)
				}
			}
			after, afterErr := qdiscs(ns)
			s.After = after
			s.Restored = afterErr == nil && !hasOwned(after)
			if !s.Restored {
				err = errors.Join(err, errors.New("qdisc restoration not verified"))
			}
		}
		s.ElapsedSeconds = time.Since(start).Seconds()
		s.Phase = "restored"
		if err != nil {
			s.Phase = "error"
			s.Error = err.Error()
		}
		if saveErr := save(*path, s); saveErr != nil {
			err = errors.Join(err, saveErr)
		}
	}()
	addresses, err := command(ns, "ip", "-j", "-4", "addr", "show", "dev", "eth0")
	if err != nil {
		return err
	}
	var interfaces []struct {
		Addresses []struct {
			Local string `json:"local"`
		} `json:"addr_info"`
	}
	if err = json.Unmarshal(addresses, &interfaces); err != nil {
		return err
	}
	matched := false
	for _, iface := range interfaces {
		for _, addr := range iface.Addresses {
			if addr.Local == *ip {
				matched = true
			}
		}
	}
	if !matched {
		return errors.New("sandbox namespace does not have expected Pod IP")
	}
	s.Before, err = qdiscs(ns)
	if err != nil {
		return err
	}
	var prior []struct {
		Kind string `json:"kind"`
	}
	if err = json.Unmarshal(s.Before, &prior); err != nil {
		return err
	}
	for _, q := range prior {
		if q.Kind != "noqueue" {
			return fmt.Errorf("refusing existing qdisc %s", q.Kind)
		}
	}
	root := []string{"tc", "qdisc", "add", "dev", "eth0", "root", "handle", "4b00:", "prio", "bands", "3", "priomap"}
	for i := 0; i < 16; i++ {
		root = append(root, "0")
	}
	if _, err = command(ns, root...); err != nil {
		return err
	}
	owned = true
	child := []string{"tc", "qdisc", "add", "dev", "eth0", "parent", "4b00:3", "handle", "4b10:", "netem"}
	if *mode == "delay" {
		child = append(child, "delay", strconv.FormatInt(delay.Microseconds(), 10)+"us")
	} else {
		child = append(child, "loss", "100%")
	}
	if _, err = command(ns, child...); err != nil {
		return err
	}
	_, err = command(ns, "tc", "filter", "add", "dev", "eth0", "parent", "4b00:", "protocol", "ip", "prio", "1", "u32", "match", "ip", "protocol", "6", "0xff", "match", "ip", "dst", *dst+"/32", "match", "ip", "dport", "5432", "0xffff", "flowid", "4b00:3")
	if err != nil {
		return err
	}
	s.Phase = "applied"
	s.AppliedAt = time.Now().UTC()
	if err = save(*path, s); err != nil {
		return err
	}
	timer := time.NewTimer(*ttl)
	defer timer.Stop()
	select {
	case <-ctx.Done():
	case <-timer.C:
	}
	return nil
}
func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
