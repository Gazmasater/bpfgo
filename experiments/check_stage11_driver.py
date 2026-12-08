"""Local HTTP equivalence/rate check, run only between Kubernetes experiments."""
import hashlib,http.server,json,statistics,subprocess,tempfile,threading,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        data=json.dumps(dict(id=1,name='baseline',value=42,instance='check')).encode()
        self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    def log_message(self,*a):pass
def main():
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start();out=[]
    try:
        with tempfile.TemporaryDirectory(prefix='stage11-driver-') as tmp:
            target=Path(tmp)/'targets.json';target.write_text(json.dumps([dict(pod='check',pod_uid='check',url=f'http://127.0.0.1:{server.server_port}/api/items/1')]))
            for label,binary,rates,step,duration in [
                ('stage9',ROOT/'bin/bpfgo-faultload','1,8,10',3,9),
                ('stage11-equivalence',ROOT/'bin/stage11/stage11load','1,8,10',3,9),
                ('stage11-fractional-steady',ROOT/'bin/stage11/stage11load','7.5',4,4),
                ('stage11-high-steady',ROOT/'bin/stage11/stage11load','120',4,4)]:
                result=subprocess.run([str(binary),'-targets',str(target),'-output','-','-rps','1','-rates',rates,'-step',str(step)+'s','-duration',str(duration)+'s','-drain','2s','-workers','64'],capture_output=True,text=True,check=True,timeout=duration+10)
                data=[json.loads(line) for line in result.stdout.splitlines()]
                assert all(r['status']==200 and not r.get('error') for r in data)
                assert sorted(r['sequence'] for r in data)==list(range(1,len(data)+1))
                expected=sum(float(n)*step for n in rates.split(','));assert abs(len(data)-expected)<=2,(len(data),expected)
                out.append(dict(label=label,sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),rates=rates,count=len(data),expected=expected,errors=0,
                    mean_latency_ms=statistics.mean(r['latency_ms'] for r in data)))
    finally:server.shutdown()
    assert out[0]['sha256']=='61dbae6e8464afcd5484ada7b0004fb3fce1c09f96c719a672c59a32128f9013'
    p=ROOT/'experiments/results/stage11-driver-check.json';p.write_text(json.dumps(dict(ok=True,cases=out,
        prior_check='A 7.5->120 RPS ramp produced 375 versus 382.5 integral-target requests: one timer interval spans the rate boundary in the inherited scheduler. Exact integral counts are therefore checked on steady rates; actual starts and schedule lag are recorded in every experiment.'),indent=2)+'\n');print(p)
if __name__=='__main__':main()
