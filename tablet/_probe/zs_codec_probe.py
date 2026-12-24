import http.server, socketserver, json, sys

PAGE = b"""<!doctype html><meta charset=utf-8><body><pre id=o>running</pre><script>
var R={};
R.ua=navigator.userAgent; R.secure=window.isSecureContext; R.origin=location.origin;
R.hasVD=(typeof VideoDecoder!=='undefined');
var cfgs=[
 ['avc-high-L40','avc1.640028',1920,1200],
 ['avc-high-L42','avc1.64002A',1920,1200],
 ['avc-high-L50','avc1.640032',1920,1200],
 ['avc-high-L51','avc1.640033',1920,1200],
 ['avc-main-L50','avc1.4D0032',1920,1200],
 ['avc-base-L50','avc1.42E032',1920,1200],
 ['hevc-L120','hvc1.1.6.L120.90',1920,1200],
 ['hevc-L150','hvc1.1.6.L150.90',1920,1200],
 ['hevc-L153','hvc1.1.6.L153.90',1920,1200],
 ['hevc-L156','hvc1.1.6.L156.90',1920,1200],
 ['avc-1080p60-L42','avc1.64002A',1920,1080],
 ['avc-1600x1000-L42','avc1.64002A',1600,1000],
 ['avc-1280x800-L40','avc1.640028',1280,800]
];
var modes=[['prefer-hardware','prefer-hardware'],['no-preference','no-preference'],['prefer-software','prefer-software']];
R.cfg={}; var i=0, m=0;
function step(){
  if(i>=cfgs.length){ R.cfg._done=true; document.title='DONE';
    document.getElementById('o').textContent=JSON.stringify(R);
    try{ fetch('/report',{method:'POST',body:JSON.stringify(R)}); }catch(e){}
    return; }
  var c=cfgs[i]; var md=modes[m];
  var conf={codec:c[1],codedWidth:c[2],codedHeight:c[3],hardwareAcceleration:md[1]};
  VideoDecoder.isConfigSupported(conf).then(function(s){
    R.cfg[c[0]]=R.cfg[c[0]]||{};
    R.cfg[c[0]][md[0]]=!!s.supported;
    m++;
    if(m>=modes.length){ m=0; i++; }
    step();
  }).catch(function(e){
    R.cfg[c[0]]=R.cfg[c[0]]||{}; R.cfg[c[0]][md[0]]='ERR:'+e;
    m++; if(m>=modes.length){ m=0; i++; } step();
  });
}
if(R.hasVD) step(); else { R.cfg._done=true; fetch('/report',{method:'POST',body:JSON.stringify(R)}); }
</script></body>"""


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
        body = self.rfile.read(n).decode("utf-8", "replace")
        print("REPORT:", body, flush=True)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8798
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    print("probe2 on", port, flush=True)
    srv.serve_forever()
