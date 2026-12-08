// Bounded diagnostics only. No predictive model and no fault injection.
package main
import (
 "context"
 "database/sql"
 "encoding/json"
 "flag"
 "fmt"
 "io"
 "net/http"
 "os"
 "os/signal"
 "path/filepath"
 "strconv"
 "strings"
 "sync"
 "time"
 "syscall"
 "unsafe"
 _ "github.com/jackc/pgx/v5/stdlib"
)
type Target struct {Name string `json:"name"`;URL string `json:"url"`;Match string `json:"match"`;Role string `json:"role"`}
type Config struct {DSN string `json:"dsn"`;Targets []Target `json:"targets"`}
var cgFiles=[]string{"cpu.stat","cpu.stat.local","cpu.max","cpu.weight","cpu.pressure","memory.current","memory.peak","memory.max","memory.events","memory.stat","memory.pressure","memory.swap.current","memory.swap.max","io.stat","io.pressure","pids.current","pids.max"}
func mono()float64{var t syscall.Timespec;_,_,e:=syscall.Syscall(syscall.SYS_CLOCK_GETTIME,1,uintptr(unsafe.Pointer(&t)),0);if e!=0{panic(e)};return float64(t.Sec)+float64(t.Nsec)/1e9}
func rawClock()float64{var t syscall.Timespec;_,_,e:=syscall.Syscall(syscall.SYS_CLOCK_GETTIME,4,uintptr(unsafe.Pointer(&t)),0);if e!=0{panic(e)};return float64(t.Sec)+float64(t.Nsec)/1e9}
func files(base string,names []string)map[string]string{out:=map[string]string{};for _,n:=range names{b,e:=os.ReadFile(filepath.Join(base,n));if e==nil{out[n]=string(b)}else{out[n]="ERROR: "+e.Error()}};return out}
func main(){
 config:=flag.String("config","","config file");output:=flag.String("output","-","JSONL output");duration:=flag.Duration("duration",time.Minute,"bounded duration");period:=flag.Duration("period",5*time.Second,"sampling period");flag.Parse()
 if *duration<=0||*duration>2*time.Hour||*period<time.Second{panic("invalid bounds")}
 var cfg Config;b,e:=os.ReadFile(*config);if e!=nil{panic(e)};if e=json.Unmarshal(b,&cfg);e!=nil{panic(e)}
 f:=os.Stdout;if *output!="-"{f,e=os.OpenFile(*output,os.O_CREATE|os.O_EXCL|os.O_WRONLY,0600);if e!=nil{panic(e)};defer f.Close()}
 db,e:=sql.Open("pgx",cfg.DSN);if e!=nil{panic(e)};defer db.Close();db.SetMaxOpenConns(1);db.SetMaxIdleConns(1)
 httpClient:=&http.Client{Timeout:2*time.Second,Transport:&http.Transport{MaxIdleConns:100,MaxIdleConnsPerHost:2}}
 ctx,stop:=signal.NotifyContext(context.Background(),syscall.SIGTERM,syscall.SIGINT);defer stop()
 enc:=json.NewEncoder(f);start:=time.Now();next:=start
 for time.Since(start)<*duration && ctx.Err()==nil {
  began:=time.Now();r:=map[string]any{"utc":began.UTC(),"monotonic":mono(),"monotonic_raw":rawClock(),"network_capture":"raw snmp/netstat/sockstat counters; full per-socket TIME_WAIT tables omitted in v3","elapsed":began.Sub(start).Seconds(),"host":files("/proc",[]string{"stat","meminfo","vmstat","loadavg","pressure/cpu","pressure/memory","pressure/io","diskstats","net/snmp","net/netstat"})}
  var mu sync.Mutex;var wg sync.WaitGroup;apps:=map[string]any{}
  for _,t:=range cfg.Targets {if t.URL==""{continue};wg.Add(1);go func(t Target){defer wg.Done();v:=map[string]any{}
   for _,path:=range []string{"/metrics","/stage12/diagnostics"}{a:=time.Now();resp,err:=httpClient.Get(strings.TrimSuffix(t.URL,"/")+path);x:=map[string]any{"started":a.UTC()};if err!=nil{x["error"]=err.Error()}else{data,err:=io.ReadAll(io.LimitReader(resp.Body,1<<20));resp.Body.Close();x["status"]=resp.StatusCode;x["body"]=string(data);if err!=nil{x["error"]=err.Error()}};x["seconds"]=time.Since(a).Seconds();v[path]=x}
   mu.Lock();apps[t.Name]=v;mu.Unlock()
  }(t)}
  wg.Add(1);go func(){defer wg.Done();a:=time.Now();ctx,cancel:=context.WithTimeout(context.Background(),2*time.Second);defer cancel();var s string
   err:=db.QueryRowContext(ctx,`SELECT json_build_object('server_time',clock_timestamp(),'postmaster_start',pg_postmaster_start_time(),
   'activity',(SELECT coalesce(json_agg(row_to_json(a)),'[]') FROM (SELECT pid,application_name,backend_start,xact_start,query_start,state_change,state,wait_event_type,wait_event,left(query,250) AS query,pg_blocking_pids(pid) AS blockers FROM pg_stat_activity WHERE pid<>pg_backend_pid()) a),
   'database',(SELECT row_to_json(d) FROM pg_stat_database d WHERE datname=current_database()),
   'locks',(SELECT coalesce(json_agg(row_to_json(l)),'[]') FROM (SELECT locktype,mode,granted,count(*) FROM pg_locks GROUP BY locktype,mode,granted) l),
   'settings',(SELECT json_object_agg(name,setting) FROM pg_settings WHERE name IN ('max_connections','shared_buffers','work_mem','jit','max_parallel_workers_per_gather','plan_cache_mode','track_io_timing','shared_preload_libraries')))` ).Scan(&s)
   v:=map[string]any{"seconds":time.Since(a).Seconds()};if err!=nil{v["error"]=err.Error()}else{v["body"]=json.RawMessage(s)};mu.Lock();r["postgres"]=v;mu.Unlock()
  }()
  processes:=[]any{};groups:=map[string]any{};networks:=map[string]any{}
  entries,_:=os.ReadDir("/proc")
  for _,entry:=range entries {pid,err:=strconv.Atoi(entry.Name());if err!=nil{continue};p:=filepath.Join("/proc",entry.Name());bb,err:=os.ReadFile(p+"/cgroup");if err!=nil{continue};cg:=strings.TrimSpace(strings.TrimPrefix(string(bb),"0::"))
   for _,t:=range cfg.Targets {if t.Match==""||!strings.Contains(cg,t.Match){continue}
    processes=append(processes,map[string]any{"pid":pid,"target":t.Name,"cgroup":cg,"files":files(p,[]string{"stat","status","schedstat","io","limits"})})
    if _,ok:=groups[cg];!ok{groups[cg]=files(filepath.Join("/sys/fs/cgroup",cg),cgFiles)}
    netns,_:=os.Readlink(p+"/ns/net");if _,ok:=networks[netns];!ok{networks[netns]=map[string]any{"pid":pid,"target":t.Name,"files":files(p+"/net",[]string{"snmp","netstat","sockstat"})}}
    break
   }
  }
  wg.Wait();r["apps"]=apps;r["processes"]=processes;r["cgroups"]=groups;r["networks"]=networks;r["collection_seconds"]=time.Since(began).Seconds()
  if err:=enc.Encode(r);err!=nil{panic(err)}
  next=next.Add(*period);if next.Before(time.Now()){next=time.Now()};timer:=time.NewTimer(time.Until(next));select{case <-timer.C:case <-ctx.Done():timer.Stop()}
 }
 if e=f.Sync();e!=nil{fmt.Fprintln(os.Stderr,e)}
}
