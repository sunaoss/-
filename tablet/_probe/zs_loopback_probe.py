import http.server, socketserver, sys

PAGE = b"""<!doctype html><meta charset=utf-8><body><canvas id=c width=1920 height=1200 style="width:100%"></canvas><pre id=o>running</pre><script>
var R={};
R.ua=navigator.userAgent; R.secure=window.isSecureContext; R.hasVD=(typeof VideoDecoder!=='undefined'); R.hasVE=(typeof VideoEncoder!=='undefined');
var W=1920,H=1200,FPS=60,N=180;
var cv=document.getElementById('c'); var ctx=cv.getContext('2d',{alpha:false,desynchronized:true});
function mkframe(i){
  var f=new VideoFrame(cv,{timestamp:i*1000000/FPS});
  return f;
}
async function run(codec,label){
  var o={codec:codec,width:W,height:H,bitrate:12000000,framerate:FPS,hardwareAcceleration:'prefer-hardware',latencyMode:'realtime',avc:{format:'annexb'}};
  var chunks=[]; var encErr=null;
  var enc=new VideoEncoder({output:function(c){ var b=new Uint8Array(c.byteLength); c.copyTo(b); chunks.push({data:b,key:c.type==='key',ts:c.timestamp}); },
                           error:function(e){ encErr=String(e); }});
  enc.configure(o);
  var t0=performance.now();
  for(var i=0;i<N;i++){
    ctx.fillStyle='hsl('+((i*7)%360)+',60%,40%)'; ctx.fillRect(0,0,W,H);
    ctx.fillStyle='#fff'; ctx.font='80px sans-serif'; ctx.fillText('frame '+i+' '+label,100,300);
    for(var k=0;k<40;k++){ ctx.fillRect((i*13+k*47)%W,(k*29)%H,60,40); }
    var f=new VideoFrame(cv,{timestamp:Math.round(i*1e6/FPS),duration:Math.round(1e6/FPS)});
    enc.encode(f,{keyFrame:(i%60===0)}); f.close();
    while(enc.encodeQueueSize>2){ await new Promise(function(r){setTimeout(r,0);}); }
  }
  await enc.flush(); enc.close();
  var encMs=performance.now()-t0;
  var bytes=0; for(var j=0;j<chunks.length;j++) bytes+=chunks[j].data.length;
  // decode
  var decErr=null, drawn=0, maxQ=0, tFirst=null, tLast=null, leaked=0;
  var dec=new VideoDecoder({output:function(f){
      if(tFirst===null) tFirst=performance.now(); tLast=performance.now();
      try{ ctx.drawImage(f,0,0,W,H); drawn++; }catch(e){ decErr=String(e); }
      maxQ=Math.max(maxQ,dec.decodeQueueSize);
      f.close();
    }, error:function(e){ decErr=String(e); }});
  dec.configure({codec:codec,codedWidth:W,codedHeight:H,hardwareAcceleration:'prefer-hardware'});
  var d0=performance.now();
  for(var m=0;m<chunks.length;m++){
    var c=chunks[m];
    dec.decode(new EncodedVideoChunk({type:c.key?'key':'delta',timestamp:c.ts,data:c.data}));
    while(dec.decodeQueueSize>4){ await new Promise(function(r){setTimeout(r,0);}); }
  }
  await dec.flush();
  var decMs=performance.now()-d0;
  try{ dec.close(); }catch(e){}
  return {codec:codec,label:label,encFrames:chunks.length,encFps:+(chunks.length/(encMs/1000)).toFixed(1),
          encKBperFrame:+(bytes/1024/chunks.length).toFixed(1),decFrames:drawn,
          decFps:+(drawn/(decMs/1000)).toFixed(1),decodeSpanMs:+(tLast-tFirst).toFixed(1),
          drawFps:+(drawn/((tLast-tFirst)/1000)).toFixed(1),maxDecodeQueue:maxQ,encErr:encErr,decErr:decErr};
}
(async function(){
  var res=[];
  try{ res.push(await run('avc1.640032','avc-high-L50')); }catch(e){ res.push({codec:'avc1.640032',fatal:String(e)}); }
  try{ res.push(await run('hvc1.1.6.L150.90','hevc-L150')); }catch(e){ res.push({codec:'hvc1.1.6.L150.90',fatal:String(e)}); }
  R.results=res; R.done=true;
  document.getElementById('o').textContent=JSON.stringify(R,null,1);
  try{ await fetch('/report',{method:'POST',body:JSON.stringify(R)}); }catch(e){}
  document.title='DONE';
})();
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
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8797
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    print("probe3 loopback on", port, flush=True)
    srv.serve_forever()
