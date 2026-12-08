package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"sync/atomic"
	"syscall"
	"time"

	_ "github.com/jackc/pgx/v5/stdlib"
)

type item struct {
	ID       int    `json:"id"`
	Name     string `json:"name"`
	Value    int    `json:"value"`
	Instance string `json:"instance"`
}

func main() {
	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stderr, nil)))
	var err error
	if len(os.Args) > 1 && os.Args[1] == "load" {
		err = runLoad(os.Args[2:])
	} else {
		err = serve()
	}
	if err != nil {
		slog.Error("exit", "error", err)
		os.Exit(1)
	}
}

func serve() error {
	dsn := os.Getenv("DATABASE_URL")
	if dsn == "" {
		return errors.New("DATABASE_URL is required")
	}
	db, err := sql.Open("pgx", dsn)
	if err != nil {
		return err
	}
	defer db.Close()
	maxOpen, err := envConnections("DB_MAX_OPEN_CONNS", 4, 1, 32)
	if err != nil {
		return err
	}
	maxIdle, err := envConnections("DB_MAX_IDLE_CONNS", 4, 0, maxOpen)
	if err != nil {
		return err
	}
	db.SetMaxOpenConns(maxOpen)
	db.SetMaxIdleConns(maxIdle)
	db.SetConnMaxLifetime(stage12Lifetime())
	instance := os.Getenv("POD_NAME")
	if instance == "" {
		instance, _ = os.Hostname()
	}
	var requests, failures, durationNS atomic.Int64
	var acquire, query timing
	var acquireErrors, queryErrors, active atomic.Int64
	mux := http.NewServeMux()
	stage12Diagnostics(mux, db)
	var experiment *labExperiment
	if os.Getenv("LAB_EXPERIMENT_STAGE10") == "1" {
		experiment = newLabExperiment(db, maxOpen)
		defer experiment.stop()
		mux.HandleFunc("POST /experiment", experiment.control)
	}
	mux.HandleFunc("GET /livez", func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
		fmt.Fprintln(w, "ok")
	})
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		ctx, cancel := context.WithTimeout(r.Context(), time.Second)
		defer cancel()
		if err := db.PingContext(ctx); err != nil {
			http.Error(w, "database unavailable", http.StatusServiceUnavailable)
			return
		}
		fmt.Fprintln(w, "ready")
	})
	mux.HandleFunc("GET /api/items/1", func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		active.Add(1)
		defer active.Add(-1)
		defer func() {
			d := time.Since(start)
			durationNS.Add(d.Nanoseconds())
			requests.Add(1)
			if experiment != nil {
				experiment.api.Observe(d)
			}
		}()
		ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
		defer cancel()
		result := item{Instance: instance}
		acquireStart := time.Now()
		conn, err := db.Conn(ctx)
		acquire.Observe(time.Since(acquireStart))
		if err != nil {
			acquireErrors.Add(1)
			failures.Add(1)
			slog.Error("database acquisition failed", "instance", instance, "stage", "acquire", "error", err)
			http.Error(w, "database connection acquisition failed", http.StatusServiceUnavailable)
			return
		}
		defer conn.Close()
		queryStart := time.Now()
		if experiment == nil {
			err = conn.QueryRowContext(ctx, "SELECT id, name, value FROM items WHERE id = $1", 1).Scan(&result.ID, &result.Name, &result.Value)
		} else {
			err = experiment.query(ctx, conn, &result)
		}
		query.Observe(time.Since(queryStart))
		if experiment != nil {
			experiment.observeTCP(conn)
		}
		if err != nil {
			queryErrors.Add(1)
			failures.Add(1)
			slog.Error("query failed", "instance", instance, "error", err)
			http.Error(w, "database query failed", http.StatusServiceUnavailable)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("X-Pod-Name", instance)
		w.Header().Set("Cache-Control", "no-store")
		json.NewEncoder(w).Encode(result)
	})
	mux.HandleFunc("GET /metrics", func(w http.ResponseWriter, r *http.Request) {
		stats := db.Stats()
		w.Header().Set("Content-Type", "text/plain; version=0.0.4")
		fmt.Fprintf(w, "# TYPE api_requests_total counter\napi_requests_total %d\n# TYPE api_errors_total counter\napi_errors_total %d\n# TYPE api_request_duration_seconds_sum counter\napi_request_duration_seconds_sum %.9f\n# TYPE api_db_open_connections gauge\napi_db_open_connections %d\n# TYPE api_db_wait_total counter\napi_db_wait_total %d\n", requests.Load(), failures.Load(), float64(durationNS.Load())/1e9, stats.OpenConnections, stats.WaitCount)
		fmt.Fprintf(w, "api_db_in_use %d\napi_db_idle %d\napi_db_max_open %d\napi_db_wait_seconds_total %.9f\napi_db_acquire_errors_total %d\napi_db_query_errors_total %d\napi_active_requests %d\n", stats.InUse, stats.Idle, stats.MaxOpenConnections, stats.WaitDuration.Seconds(), acquireErrors.Load(), queryErrors.Load(), active.Load())
		acquire.Write(w, "api_db_acquire_seconds")
		query.Write(w, "api_db_query_roundtrip_seconds")
		if experiment != nil {
			experiment.metrics(w)
		}
	})
	server := &http.Server{Addr: stage12Address(), Handler: mux, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second, WriteTimeout: 10 * time.Second, IdleTimeout: 30 * time.Second}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	finished := make(chan error, 1)
	go func() { finished <- server.ListenAndServe() }()
	slog.Info("listening", "address", server.Addr, "instance", instance)
	select {
	case err := <-finished:
		return err
	case <-ctx.Done():
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		return server.Shutdown(shutdownCtx)
	}
}

// The fault experiment temporarily sets maxIdle=0 to avoid retaining idle
// connections. Waiting requests may still receive a connection directly.
// Defaults preserve the normal pooled workload.
func envConnections(name string, fallback, min, max int) (int, error) {
	value := os.Getenv(name)
	if value == "" {
		return fallback, nil
	}
	n, err := strconv.Atoi(value)
	if err != nil || n < min || n > max {
		return 0, fmt.Errorf("%s must be %d..%d", name, min, max)
	}
	return n, nil
}
