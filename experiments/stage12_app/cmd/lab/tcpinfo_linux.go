package main

import (
	"fmt"
	"net"
	"syscall"
	"time"
	"unsafe"
)

func tcpRTT(conn net.Conn) (time.Duration, error) {
	c, ok := conn.(syscall.Conn)
	if !ok {
		return 0, fmt.Errorf("TCP_INFO requires a plain TCP socket")
	}
	raw, err := c.SyscallConn()
	if err != nil {
		return 0, err
	}
	var info syscall.TCPInfo
	size := uint32(unsafe.Sizeof(info))
	var sockErr syscall.Errno
	err = raw.Control(func(fd uintptr) {
		_, _, sockErr = syscall.Syscall6(syscall.SYS_GETSOCKOPT, fd, syscall.IPPROTO_TCP, syscall.TCP_INFO, uintptr(unsafe.Pointer(&info)), uintptr(unsafe.Pointer(&size)), 0)
	})
	if err != nil {
		return 0, err
	}
	if sockErr != 0 {
		return 0, sockErr
	}
	if size < uint32(unsafe.Offsetof(info.Rtt)+unsafe.Sizeof(info.Rtt)) {
		return 0, fmt.Errorf("short TCP_INFO")
	}
	return time.Duration(info.Rtt) * time.Microsecond, nil
}

func monotonicNS() int64 {
	var ts syscall.Timespec
	_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&ts)), 0)
	if errno != 0 {
		return 0
	}
	return ts.Sec*1e9 + ts.Nsec
}
