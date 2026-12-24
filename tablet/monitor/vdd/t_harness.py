# -*- coding: utf-8 -*-
"""on_device(False) 非阻塞拆除 / 重复 start-stop 无泄漏 测试（独立进程 + 8795 端口，不碰 8765）。
流程：start → 1 viewer 拉流 → on_device(False) 计时（调用耗时 + 收敛耗时 + viewer 收到 EOF）
     → 单输出恢复 → 再 start 证明可恢复 → stop ×2
     → start/stop ×3 循环后检查线程泄漏与句柄数。
"""
import ctypes
import http.client
import json
import os
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.dirname(HERE)
sys.path.insert(0, MON)
os.chdir(MON)
import pc_agent  # noqa: E402
import screen_bridge as sb  # noqa: E402

PORT = 8795
srv = ThreadingHTTPServer(("127.0.0.1", PORT), pc_agent.Handler)
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, name="t-http", daemon=True).start()


def api(method, path, timeout=30):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        c.request(method, path)
        r = c.getresponse()
        return r.status, json.loads(r.read().decode("utf-8"))
    finally:
        c.close()


def screen_threads():
    return sorted(t.name for t in threading.enumerate() if t.name.startswith("screen-"))


def handle_count():
    # 当前进程句柄数（Windows）
    try:
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        return int(k.GetProcessHandleCount(k.GetCurrentProcess(), ctypes.byref(ctypes.c_ulong())))
    except Exception:
        return -1


def hcount():
    n = ctypes.c_ulong(0)
    ctypes.windll.kernel32.GetProcessHandleCount(ctypes.c_void_p(-1), ctypes.byref(n))
    return int(n.value)


class Viewer(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="t-viewer")
        self.frames = 0
        self.eof = None
        self.s = socket.create_connection(("127.0.0.1", PORT), timeout=10)
        self.s.sendall(b"GET /screen.mjpg HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        self.s.settimeout(0.2)

    def run(self):
        buf = b""
        try:
            while True:
                try:
                    ch = self.s.recv(262144)
                except socket.timeout:
                    continue
                if not ch:
                    self.eof = time.time()
                    break
                n = ch.count(b"--nexusframe")
                self.frames += n
                buf = (buf + ch)[-4096:]
        except Exception as e:
            self.eof = time.time()


print("== A) start + viewer + on_device(False)")
code, d = api("POST", "/api/screen/start")
print("start -> active=%s mode=%s" % (d.get("active"), d.get("mode")))
v = Viewer()
v.start()
time.sleep(3.0)
st = sb._status_view()
print("before on_device: viewers=%s capturing=%s fps_actual=%s active=%s frames=%d" % (
    st["viewers"], st["capturing"], st["fps_actual"], st["active"], v.frames))
h0 = hcount()
t0 = time.time()
r = sb.on_device(False)
call_ms = (time.time() - t0) * 1000.0
print("on_device(False) 调用耗时: %.1f ms (非阻塞), 返回=%r" % (call_ms, r))
# 轮询收敛：active=False 且 viewers=0 且 无 screen-* 线程
t_end = time.time() + 8.0
conv = None
while time.time() < t_end:
    st = sb._status_view()
    if (not st["active"]) and st["viewers"] == 0 and not screen_threads():
        conv = time.time() - t0
        break
    time.sleep(0.02)
print("收敛耗时(active=false & viewers=0 & 无 screen-* 线程): %s s" % (("%.3f" % conv) if conv is not None else "TIMEOUT"))
if v.eof is not None:
    print("viewer 收到 EOF 距 on_device: %.3f s (frames before=%d)" % (v.eof - t0, v.frames))
else:
    print("viewer 未收到 EOF !! frames=%d" % v.frames)
try:
    v.s.close()
except Exception:
    pass
print("status: active=%s viewers=%s capturing=%s fps_actual=%s error=%s" % (
    st["active"], st["viewers"], st["capturing"], st["fps_actual"], st["error"]))
mons = sb._monitors()
print("monitors=%d %s" % (len(mons), [m["rect"] for m in mons]))
print("screen threads:", screen_threads(), "handles: %d -> %d" % (h0, hcount()))

print("== B) on_device(False) 幂等（空闲时再调）")
t0 = time.time(); sb.on_device(False)
print("idle on_device(False) 耗时 %.1f ms, active=%s" % ((time.time() - t0) * 1000.0, sb._status_view()["active"]))

print("== C) 断开后可恢复：再 start")
t0 = time.time(); code, d = api("POST", "/api/screen/start")
print("re-start -> active=%s mode=%s in %.2fs" % (d.get("active"), d.get("mode"), time.time() - t0))
code, d = api("POST", "/api/screen/stop")
print("stop -> active=%s viewers=%s" % (d.get("active"), d.get("viewers")))

print("== D) start/stop ×3 泄漏检查")
hc0 = hcount(); th0 = len(threading.enumerate())
for i in range(3):
    t0 = time.time(); code, d = api("POST", "/api/screen/start")
    a = d.get("active"); mode = d.get("mode")
    t1 = time.time(); code, d2 = api("POST", "/api/screen/stop")
    print("  round %d: start active=%s mode=%s (%.2fs) -> stop active=%s (%.2fs) | monitors=%d threads=%s" % (
        i + 1, a, mode, t1 - t0, d2.get("active"), time.time() - t1, len(sb._monitors()), screen_threads()))
time.sleep(0.5)
hc1 = hcount(); th1 = len(threading.enumerate())
print("循环后: screen threads=%s  handles %d -> %d  total threads %d -> %d" % (
    screen_threads(), hc0, hc1, th0, th1))
print("final status:", json.dumps(sb._status_view(), ensure_ascii=False))
srv.shutdown()
os._exit(0)
