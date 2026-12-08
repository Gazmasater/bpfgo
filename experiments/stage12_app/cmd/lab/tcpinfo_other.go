//go:build !linux

package main

import (
	"errors"
	"net"
	"time"
)

func tcpRTT(net.Conn) (time.Duration, error) { return 0, errors.New("TCP_INFO requires Linux") }

func monotonicNS() int64 { return 0 }
