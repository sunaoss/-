# -*- coding: utf-8 -*-
"""真实 8765 上验证：SendInput 被系统卡死时 /api/input 迅速返回 input busy，且不拖死 mjpg/stop/start。
仅标准库。用法: python t_live_wedge.py [port]
"""
import http.client
import json
import socket
import sys
import threading
import time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765


def api(method, path, body=None, timeout=20):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        if isinstance(body, bytes):
            data = body
        elif body is not None:
            data = json.dumps(body).encode()
        else:
            data = None
        c.request(method, path, body=data, headers={"Content-Type": "application/json"} if data else {})
        r = c.getresponse()
        txt = r.read().decode("utf-8", "replace")
        try:
            return r.status, json.loads(txt), txt
        except Exception:
            return r.status, None, txt
    finally:
        c.close()


def timed(method, path, body=None, timeout=10):
    t0 = time.time()
    try:
        code, d, txt = api(method, path, body, timeout=timeout)
    except Exception as e:
        return None, None, "EXC %r" % (e,), time.time() - t0
    return code, d, txt, time.time() - t0


frames = []
stop_view = threading.Event()


def viewer():
    try:
        s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
        s.sendall(b"GET /screen.mjpg HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        s.settimeout(0.2)
        buf = b""
        while not stop_view.is_set():
            try:
                ch = s.recv(262144)
            except socket.timeout:
                continue
            if not ch:
                break
            buf += ch
            n = buf.count(b"--nexusframe")
            if n:
                frames.append((time.time(), n))
                buf = buf[-8:]
    except Exception as e:
        print("viewer exc:", e)


t_all = time.time()
code, d, txt = api("GET", "/api/screen/status")
print("0) 初始 status: ok=%s active=%s viewers=%s" % (d.get("ok"), d.get("active"), d.get("viewers")))
code, d, txt, dt = timed("POST", "/api/screen/start")
print("1) start -> %s active=%s mode=%s in %.2fs" % (code, d.get("active"), d.get("mode"), dt))
tv = threading.Thread(target=viewer, daemon=True)
tv.start()
time.sleep(2.5)
print("2) 实时 /api/input（当前系统 SendInput 阻塞）")
code, d, txt, dt1 = timed("POST", "/api/input", {"t": "move", "x": 0.5, "y": 0.5})
print("   move #1 -> %s %s in %.0f ms" % (code, txt, dt1 * 1000))
codep, dp, txtp, dtp = timed("GET", "/api/ping", timeout=5)
print("   ping(卡死中) -> %s in %.0f ms %s" % (codep, dtp * 1000, txtp[:60]))
code, d, txt, dt2 = timed("POST", "/api/input", {"t": "move", "x": 0.6, "y": 0.5})
print("   move #2 -> %s %s in %.0f ms" % (code, txt, dt2 * 1000))
code, d, txt, dt3 = timed("POST", "/api/input", {"t": "down", "x": 0.6, "y": 0.5})
print("   down    -> %s %s in %.0f ms" % (code, txt, dt3 * 1000))
code, d, txt, dt4 = timed("POST", "/api/input", {"t": "tap", "x": 0.6, "y": 0.5})
print("   tap     -> %s %s in %.0f ms" % (code, txt, dt4 * 1000))
code, d, txt, dt5 = timed("POST", "/api/input", b"{bad", timeout=5)
print("   bad-json(卡死中) -> %s %s in %.0f ms" % (code, txt, dt5 * 1000))
codes, ds, txts, dts = timed("GET", "/api/screen/status", timeout=5)
print("   status(卡死中) -> %s active=%s viewers=%s capturing=%s in %.0f ms" % (
    codes, ds.get("active"), ds.get("viewers"), ds.get("capturing"), dts * 1000))
time.sleep(3.5)
stop_view.set()
code, d, txt = api("GET", "/api/screen/status")
print("3) 输入超时期间/之后 status: active=%s viewers=%s capturing=%s fps_actual=%s error=%s" % (
    d.get("active"), d.get("viewers"), d.get("capturing"), d.get("fps_actual"), d.get("error")))
ts = [t for t, _ in frames]
print("   mjpeg 收帧: %d 帧, 跨度 %.2fs, %.2f fps（流未被输入卡死影响）" % (
    len(ts), (ts[-1] - ts[0]) if len(ts) > 1 else 0, ((len(ts) - 1) / (ts[-1] - ts[0])) if len(ts) > 1 else 0))
time.sleep(0.5)
code, d, txt, dt = timed("POST", "/api/screen/stop")
print("4) stop -> %s ok=%s active=%s viewers=%s in %.2fs" % (code, d.get("ok"), d.get("active"), d.get("viewers"), dt))
code, d, txt, dt = timed("POST", "/api/screen/start")
print("5) 再次 start -> active=%s in %.2fs" % (d.get("active"), dt))
code, d, txt, dt = timed("POST", "/api/screen/stop")
print("   再次 stop  -> active=%s in %.2fs" % (d.get("active"), dt))
code, d, txt = api("GET", "/api/screen/status")
print("6) 最终 status:", json.dumps(d, ensure_ascii=False))
