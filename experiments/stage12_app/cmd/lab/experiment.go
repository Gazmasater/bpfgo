package main

// Optional, leased interventions for the local stage-10 experiment. No endpoint
// or query changes are enabled unless LAB_EXPERIMENT_STAGE10=1.
import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"sync"
	"sync/atomic"
	"time"

	"github.com/jackc/pgx/v5/stdlib"
)

type labExperiment struct {
	db                                    *sql.DB
	connections                           int
	mu                                    sync.Mutex
	cancel                                context.CancelFunc
	done                                  chan struct{}
	sqlMS                                 atomic.Int64
	until                                 atomic.Pointer[time.Time]
	api                                   stage10Timing
	server, rtt                           timing
	tcpErrors, serverErrors, holderErrors atomic.Int64
}

func newLabExperiment(db *sql.DB, n int) *labExperiment {
	return &labExperiment{db: db, connections: n}
}

func (e *labExperiment) stopLocked() {
	if e.cancel != nil {
		e.cancel()
		<-e.done
		e.cancel = nil
	}
	e.sqlMS.Store(0)
	e.until.Store(nil)
}

func (e *labExperiment) stop() { e.mu.Lock(); defer e.mu.Unlock(); e.stopLocked() }

type intervention struct {
	PoolMS       int `json:"pool_ms"`
	SQLMS        int `json:"sql_ms"`
	LeaseSeconds int `json:"lease_seconds"`
}

func (x intervention) valid() bool {
	return x.PoolMS >= 0 && x.PoolMS <= 400 && x.SQLMS >= 0 && x.SQLMS <= 300 &&
		(x.PoolMS == 0 || x.SQLMS == 0) && x.LeaseSeconds > 0 && x.LeaseSeconds <= 120
}

func (e *labExperiment) control(w http.ResponseWriter, r *http.Request) {
	var x intervention
	d := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1024))
	d.DisallowUnknownFields()
	if d.Decode(&x) != nil || !x.valid() {
		http.Error(w, "invalid bounded intervention", 400)
		return
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	e.stopLocked()
	e.sqlMS.Store(int64(x.SQLMS))
	until := time.Now().Add(time.Duration(x.LeaseSeconds) * time.Second)
	e.until.Store(&until)
	if x.PoolMS > 0 {
		ctx, cancel := context.WithTimeout(context.Background(), time.Duration(x.LeaseSeconds)*time.Second)
		e.cancel = cancel
		e.done = make(chan struct{})
		go func() { defer close(e.done); e.hold(ctx, time.Duration(x.PoolMS)*time.Millisecond) }()
	}
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(x)
}

func pause(ctx context.Context, d time.Duration) bool {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-t.C:
		return true
	}
}

func (e *labExperiment) hold(ctx context.Context, duration time.Duration) {
	// Lease every pool connection without issuing SQL; release on cancellation
	// even during acquisition or sleep. A 487ms cycle avoids exact resonance
	// with the load driver's 125ms request cadence; duty fraction is f/487.
	for ctx.Err() == nil {
		start := time.Now()
		var held []*sql.Conn
		for i := 0; i < e.connections; i++ {
			conn, err := e.db.Conn(ctx)
			if err != nil {
				if ctx.Err() == nil {
					e.holderErrors.Add(1)
				}
				break
			}
			held = append(held, conn)
		}
		if len(held) == e.connections {
			pause(ctx, duration)
		}
		for _, c := range held {
			c.Close()
		}
		if !pause(ctx, 487*time.Millisecond-time.Since(start)) {
			return
		}
	}
}

func (e *labExperiment) query(ctx context.Context, conn *sql.Conn, result *item) error {
	ms := e.sqlMS.Load()
	deadline := e.until.Load()
	if deadline == nil || !time.Now().Before(*deadline) {
		ms = 0
	}
	var seconds float64
	err := conn.QueryRowContext(ctx, "SELECT id, name, value, server_seconds FROM bpfgo_stage10_item($1, $2)", 1, float64(ms)/1000).Scan(&result.ID, &result.Name, &result.Value, &seconds)
	if err == nil {
		if seconds < 0 || math.IsNaN(seconds) || math.IsInf(seconds, 0) {
			e.serverErrors.Add(1)
		} else {
			e.server.Observe(time.Duration(seconds * 1e9))
		}
	}
	return err
}

func (e *labExperiment) observeTCP(conn *sql.Conn) {
	err := conn.Raw(func(raw any) error {
		pg, ok := raw.(*stdlib.Conn)
		if !ok {
			return errors.New("unexpected database driver")
		}
		d, err := tcpRTT(pg.Conn().PgConn().Conn())
		if err == nil {
			e.rtt.Observe(d)
		}
		return err
	})
	if err != nil {
		e.tcpErrors.Add(1)
	}
}

func (e *labExperiment) metrics(w http.ResponseWriter) {
	e.api.Write(w, "api_observed_seconds")
	e.server.Write(w, "api_db_server_seconds")
	e.rtt.Write(w, "api_db_tcp_rtt_seconds")
	fmt.Fprintf(w, "api_db_tcp_rtt_errors_total %d\napi_db_server_clock_errors_total %d\napi_experiment_holder_errors_total %d\n", e.tcpErrors.Load(), e.serverErrors.Load(), e.holderErrors.Load())
}
