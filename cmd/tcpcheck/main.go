// tcpcheck produces a known number of successful/refused connections inside a
// test Pod. It never authenticates to or changes the database.
package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"net"
	"os"
	"syscall"
	"time"
)

func main() {
	success := flag.String("success", "postgres:5432", "reachable TCP endpoint")
	refused := flag.String("refused", "tcp-refused:5433", "endpoint expected to reject connections")
	count := flag.Int("count", 10, "connections of each kind")
	warmup := flag.Duration("warmup", 5*time.Second, "allow metadata discovery before traffic")
	flag.Parse()
	if *count < 1 {
		fmt.Fprintln(os.Stderr, "count must be positive")
		os.Exit(1)
	}
	time.Sleep(*warmup)
	var okCount, refusedCount int
	for i := 0; i < *count; i++ {
		conn, err := net.DialTimeout("tcp", *success, 2*time.Second)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		conn.Close()
		okCount++
		conn, err = net.DialTimeout("tcp", *refused, 2*time.Second)
		if err == nil {
			conn.Close()
			fmt.Fprintln(os.Stderr, "expected ECONNREFUSED")
			os.Exit(1)
		}
		if !errors.Is(err, syscall.ECONNREFUSED) {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		refusedCount++
		time.Sleep(100 * time.Millisecond)
	}
	json.NewEncoder(os.Stdout).Encode(map[string]any{"success": okCount, "refused": refusedCount, "attempts": okCount + refusedCount, "pod": os.Getenv("HOSTNAME")})
	time.Sleep(3 * time.Second)
}
