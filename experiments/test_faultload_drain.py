"""Black-box check: ending scheduling must not cancel a valid final response."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BIN=Path(os.environ.get('BPFGO_FAULTLOAD_BIN',Path(__file__).resolve().parents[1]/'bin/bpfgo-faultload'))

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(.3)
        try:
            self.send_response(200); self.end_headers()
            self.wfile.write(b'{"id":1,"name":"baseline","value":42,"instance":"pod"}')
        except (BrokenPipeError,ConnectionResetError): pass
    def log_message(self,*args): pass

@unittest.skipUnless(os.name=='posix' and BIN.exists(),'requires built Linux faultload')
class DrainTests(unittest.TestCase):
    def test_pod_stdout_and_start_delay_preserve_full_load_duration(self):
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d=Path(tmp); target=d/'targets.json'
                target.write_text(json.dumps([dict(pod='pod',pod_uid='uid',url=f'http://127.0.0.1:{server.server_port}/api/items/1')]))
                started=time.monotonic()
                process=subprocess.run([str(BIN),'-targets',str(target),'-output','-', '-start-delay','400ms',
                    '-rps','5','-duration','1200ms','-drain','1s'],cwd=d,capture_output=True,text=True,timeout=5,check=True)
                samples=[json.loads(line) for line in process.stdout.splitlines()]
                self.assertGreaterEqual(time.monotonic()-started,1.6)
                self.assertGreaterEqual(len(samples),5)
                self.assertTrue(all(r['status']==200 and not r.get('error') for r in samples))
                self.assertTrue(any(r['elapsed_seconds']>1.2 for r in samples))
                self.assertFalse((d/'-').exists())
                self.assertFalse((d/'-.pid').exists())
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def test_inflight_request_finishes_only_with_grace(self):
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d=Path(tmp); target=d/'targets.json'
                target.write_text(json.dumps([dict(pod='pod',pod_uid='uid',url=f'http://127.0.0.1:{server.server_port}/api/items/1')]))
                results=[]
                for grace in ('0s','1s'):
                    output=d/(grace+'.jsonl')
                    subprocess.run([str(BIN),'-targets',str(target),'-output',str(output),'-rps','5','-duration','1200ms','-drain',grace],check=True,timeout=5)
                    results.append([json.loads(l) for l in output.read_text().splitlines()])
                self.assertTrue(any(r.get('error') for r in results[0]))
                self.assertGreaterEqual(len(results[1]),5)
                self.assertTrue(all(r['status']==200 and not r.get('error') for r in results[1]))
                self.assertTrue(any(r['elapsed_seconds']>1.2 for r in results[1]))
        finally:
            server.shutdown(); server.server_close(); thread.join()
