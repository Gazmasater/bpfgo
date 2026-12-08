//go:build linux

// stage11clock archives output without kubelet log rotation and adds CLOCK_MONOTONIC receipt bounds around the unchanged stage9
// load generator. Every original JSON line is preserved verbatim in "line".
package main

import (
	"bufio"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
 "path/filepath"
	"os/signal"
	"syscall"
	"time"
	"unsafe"
)

func mono() (int64, error) {
	var ts syscall.Timespec
	_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&ts)), 0)
	if errno != 0 {
		return 0, errno
	}
	return ts.Sec*1e9 + ts.Nsec, nil
}

func run() error {
	args := os.Args[1:]
	var delay time.Duration
	stdout := false
	for i := 0; i+1 < len(args); i++ {
		if args[i] == "-start-delay" {
			var err error
			delay, err = time.ParseDuration(args[i+1])
			if err != nil {
				return err
			}
		}
		if args[i] == "-output" {
			stdout = args[i+1] == "-"
		}
	}
	if !stdout || delay < 0 || delay > time.Minute {
		return errors.New("requires stdout and bounded start-delay")
	}
	exe, err := os.Executable()
 if err != nil { return err }; driverPath := filepath.Join(filepath.Dir(exe), "load")
 binary, err := os.ReadFile(driverPath)
	if err != nil {
		return err
	}
	digest := sha256.Sum256(binary)
	cmd := exec.Command(driverPath, args...)
	cmd.Stderr = os.Stderr
	pipe, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	before, err := mono()
	if err != nil {
		return err
	}
	if err = cmd.Start(); err != nil {
		return err
	}
	defer cmd.Process.Kill()
	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGTERM, syscall.SIGINT)
	defer signal.Stop(signals)
	done := make(chan struct{})
	defer close(done)
	go func() {
		select {
		case s := <-signals:
			cmd.Process.Signal(s)
		case <-done:
		}
	}()
	output := os.Stdout
	if path := os.Getenv("STAGE11_ARCHIVE"); path != "" {
		output, err = os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return err
		}
		defer output.Close()
	}
	encoder := json.NewEncoder(output)
	if err = encoder.Encode(map[string]any{"kind": "clock_start", "clock": "CLOCK_MONOTONIC", "earliest_start_ns": before + int64(delay), "driver_sha256": hex.EncodeToString(digest[:])}); err != nil {
		return err
	}
	scanner := bufio.NewScanner(pipe)
	scanner.Buffer(make([]byte, 4096), 1<<20)
	for scanner.Scan() {
		received, e := mono()
		if e != nil {
			return e
		}
		line := scanner.Text()
		if !json.Valid([]byte(line)) {
			return errors.New("invalid driver JSON")
		}
		if err = encoder.Encode(map[string]any{"kind": "request", "received_monotonic_ns": received, "line": line}); err != nil {
			return err
		}
	}
	if err = scanner.Err(); err != nil {
		return err
	}
	if err := cmd.Wait(); err != nil {
		return err
	}
	if output != os.Stdout {
		return output.Sync()
	}
	return nil
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
