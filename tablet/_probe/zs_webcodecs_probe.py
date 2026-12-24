import http.server, socketserver, json, threading, sys

PAGE = b"""<!doctype html><meta charset=utf-8><title>probe</title><body><pre id=o>running</pre><script>
var R={};
R.ua=navigator.userAgent;
R.secure=window.isSecureContext;
R.origin=location.origin;
R.hasVD=(typeof VideoDecoder!=='undefined');
R.hasVE=(typeof VideoEncoder!=='undefined');
R.hasVideoFrame=(typeof VideoFrame!=='undefined');
R.hasRVFC=(typeof HTMLVideoElement!=='undefined' && 'requestVideoFrameCallback' in HTMLVideoElement.prototype);
R.ws=(typeof WebSocket!=='undefined');
R.writable=(typeof WritableStream!=='undefined');
R.caches=(typeof caches!=='undefined');
R.sab=(typeof SharedArrayBuffer!=='undefined');
R.dpr=window.devicePixelRatio;
R.vw=innerWidth; R.vh=innerHeight;
R.cfg={};
if(R.hasVD){
  var cfgs=[
   ['avc-high','avc1.640028',1920,1200],
   ['avc-main','avc1.4D4028',1920,1200],
   ['avc-baseline','avc1.42E028',1920,1200],
   ['hevc-main','hvc1.1.6.L120.90',1920,1200],
   ['hevc-main10','hvc1.2.4.L120.90',1920,1200],
   ['vp9','vp09.00.40.08',1920,1200],
   ['av1','av01.0.08M.08',1920,1200]
  ];
  var i=0;
  function next(){
    if(i>=cfgs.length){ R.cfg['_done']=true; document.title='DONE'; document.getElementById('o').textContent=JSON.stringify(R); return; }
    var c=cfgs[i++];
    var conf={codec:c[1],codedWidth:c[2],codedHeight:c[3],hardwareAcceleration:'prefer-hardware'};
    VideoDecoder.isConfigSupported(conf).then(function(s){
      R.cfg[c[0]]={ok:!!s.supported,hw:s.config&&s.config.hardwareAcceleration};
      return VideoDecoder.isConfigSupported({codec:c[1],codedWidth:c[2],codedHeight:c[3],hardwareAcceleration:'prefer-software'}).then(function(s2){
        R.cfg[c[0]].sw=!!s2.supported; next();
      }).catch(function(e){ R.cfg[c[0]].sw='err'; next(); });
    }).catch(function(e){ R.cfg[c[0]]={err:String(e)}; next(); });
  }
  next();
} else { R.cfg['_done']=true; document.title='DONE'; document.getElementById('o').textContent=JSON.stringify(R); }
function post(){ try{ fetch('/report',{method:'POST',body:JSON.stringify(R)}); }catch(e){} }
setInterval(function(){ if(R.cfg._done && !R._p){ R._p=1; post(); } },300);
</script></body>"""

REPORTS = []


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGE)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(PAGE)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        REPORTS.append(body.decode("utf-8", "replace"))
        print("REPORT:", body.decode("utf-8", "replace"), flush=True)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8799
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    print("probe server on", port, flush=True)
    srv.serve_forever()
