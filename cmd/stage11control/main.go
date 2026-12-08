// Stage 11 scoped actuator transport. Measurements remain in the frozen collectors.
package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

type Target struct { IP string `json:"ip"`; UID string `json:"pod_uid"` }
type Input struct { Mode, Prefix, Destination string; Targets []Target; Leases []string; Pool, SQL, Delay, TTL int }
type State struct { Phase, Mode, Destination string; PID int `json:"guard_pid"`; UID string `json:"pod_uid"` }
func mono() float64 { var t syscall.Timespec; _,_,e:=syscall.Syscall(syscall.SYS_CLOCK_GETTIME,1,uintptr(unsafe.Pointer(&t)),0); if e!=0 { panic(e) };return float64(t.Sec)+float64(t.Nsec)/1e9 }
func change(in Input, lease string) (map[string]any,error) {
	start:=mono()
	if !strings.HasPrefix(lease,in.Prefix+"/") || filepath.Clean(lease)!=lease { return nil,fmt.Errorf("lease outside run") }
	b,e:=os.ReadFile(lease);if e!=nil{return nil,e};var s State;if e=json.Unmarshal(b,&s);e!=nil{return nil,e}
	if s.Phase!="applied" || s.Mode!="delay" || s.Destination!=in.Destination || s.PID<=0{return nil,fmt.Errorf("inactive or foreign lease")}
	b,e=os.ReadFile(fmt.Sprintf("/proc/%d/cmdline",s.PID));if e!=nil{return nil,e};args:=strings.Split(string(b),"\x00");valid:=false
	for i:=0;i+1<len(args);i++{if args[i]=="-state" && args[i+1]==lease {valid=true}}
	if !valid{return nil,fmt.Errorf("guard identity mismatch")}
	paths,e:=filepath.Glob(fmt.Sprintf("/proc/%d/fd/*",s.PID));if e!=nil{return nil,e};namespace:=""
	for _,p:=range paths {v,e:=os.Readlink(p);if e==nil && strings.HasPrefix(v,"net:["){if namespace!=""{return nil,fmt.Errorf("multiple namespace handles")};namespace=p}}
	if namespace==""{return nil,fmt.Errorf("missing pinned namespace")}
	b,e=exec.Command("nsenter","--net="+namespace,"--","tc","qdisc","change","dev","eth0","parent","4b00:3","handle","4b10:","netem","delay",strconv.Itoa(in.Delay)+"ms").CombinedOutput()
	if e!=nil{return nil,fmt.Errorf("tc: %w: %s",e,b)}
	return map[string]any{"uid":s.UID,"started":start,"completed":mono(),"tcp_ms":in.Delay,"lease":lease},nil
}
func control(in Input,t Target)(map[string]any,error){
	if net.ParseIP(t.IP)==nil{return nil,fmt.Errorf("invalid target IP")};start:=mono()
	b,_:=json.Marshal(map[string]int{"pool_ms":in.Pool,"sql_ms":in.SQL,"lease_seconds":in.TTL})
	client:=http.Client{Timeout:5*time.Second};response,e:=client.Post("http://"+net.JoinHostPort(t.IP,"8080")+"/experiment","application/json",bytes.NewReader(b));if e!=nil{return nil,e};defer response.Body.Close()
	b,e=io.ReadAll(io.LimitReader(response.Body,65536));if e!=nil{return nil,e};if response.StatusCode!=200{return nil,fmt.Errorf("control HTTP %d: %s",response.StatusCode,b)}
	var result any;if e=json.Unmarshal(b,&result);e!=nil{return nil,e}
	return map[string]any{"uid":t.UID,"started":start,"completed":mono(),"result":result},nil
}
func main(){
	var in Input;if e:=json.NewDecoder(os.Stdin).Decode(&in);e!=nil{panic(e)}
	if in.Pool<0 || in.Pool>300 || in.SQL<0 || in.SQL>300 || in.Delay<0 || in.Delay>300 || in.TTL!=120 || !strings.HasPrefix(in.Prefix,"/run/bpfgo-faults/live-"){panic("invalid scope or bounds")}
	n:=len(in.Targets);if in.Mode=="tcp"{n=len(in.Leases)}else if in.Mode!="control"{panic("invalid mode")};if n!=30{panic("expected 30 owned targets")}
	results:=make([]map[string]any,n);errors:=make([]error,n);sem:=make(chan struct{},8);var wg sync.WaitGroup
	for i:=0;i<n;i++{wg.Add(1);go func(i int){defer wg.Done();sem<-struct{}{};defer func(){<-sem}();if in.Mode=="tcp"{results[i],errors[i]=change(in,in.Leases[i])}else{results[i],errors[i]=control(in,in.Targets[i])}}(i)};wg.Wait()
	for _,e:=range errors{if e!=nil{fmt.Fprintln(os.Stderr,e);os.Exit(1)}}
	if e:=json.NewEncoder(os.Stdout).Encode(results);e!=nil{panic(e)}
}
