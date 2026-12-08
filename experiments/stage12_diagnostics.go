package main

import (
 "context"
 "database/sql"
 "encoding/json"
 "fmt"
 "math"
 "net/http"
 "os"
 "runtime"
 "runtime/metrics"
 "time"
)

func stage12Lifetime() time.Duration {
 if s:=os.Getenv("LAB_STAGE12_LIFETIME");s!="" {d,err:=time.ParseDuration(s);if err!=nil||d<0 {panic("invalid Stage12 lifetime")};return d}
 return 5*time.Minute
}
func stage12Address() string {if s:=os.Getenv("LAB_LISTEN_ADDR");s!="" {return s};return ":8080"}
func stage12Diagnostics(mux *http.ServeMux,db *sql.DB) {
 if os.Getenv("LAB_STAGE12_DIAGNOSTICS")!="1" {return}
 mux.HandleFunc("GET /stage12/diagnostics",func(w http.ResponseWriter,r *http.Request){
  samples:=[]metrics.Sample{}
  for _,d:=range metrics.All(){samples=append(samples,metrics.Sample{Name:d.Name})}
  metrics.Read(samples);values:=map[string]any{}
  for _,s:=range samples {switch s.Value.Kind(){case metrics.KindUint64:values[s.Name]=s.Value.Uint64();case metrics.KindFloat64:values[s.Name]=s.Value.Float64();case metrics.KindFloat64Histogram:
    h:=s.Value.Float64Histogram();bounds:=[]any{};for _,v:=range h.Buckets{if math.IsInf(v,0){bounds=append(bounds,fmt.Sprint(v))}else{bounds=append(bounds,v)}};values[s.Name]=map[string]any{"buckets":bounds,"counts":h.Counts}
  }}
  w.Header().Set("Content-Type","application/json")
  json.NewEncoder(w).Encode(map[string]any{"utc":time.Now().UTC(),"runtime":values,"db":db.Stats(),"version":runtime.Version()})
 })
 // A controlled treatment: prepare the same SQL on every connection, retaining
 // all leases until every connection has been exercised. Never called implicitly.
 mux.HandleFunc("POST /stage12/warm",func(w http.ResponseWriter,r *http.Request){
  ctx,cancel:=context.WithTimeout(r.Context(),60*time.Second);defer cancel()
  held:=[]*sql.Conn{};defer func(){for _,c:=range held{c.Close()}}()
  n:=db.Stats().MaxOpenConnections
  for i:=0;i<n;i++ {c,err:=db.Conn(ctx);if err!=nil{http.Error(w,err.Error(),503);return};held=append(held,c)}
  for _,c:=range held {for j:=0;j<6;j++ {var id,value int;var name string;var seconds float64
   err:=c.QueryRowContext(ctx,"SELECT id, name, value, server_seconds FROM bpfgo_stage10_item($1, $2)",1,0.).Scan(&id,&name,&value,&seconds)
   if err!=nil{http.Error(w,err.Error(),503);return}
  }}
  json.NewEncoder(w).Encode(map[string]any{"warmed":len(held),"queries_per_connection":6})
 })
}
