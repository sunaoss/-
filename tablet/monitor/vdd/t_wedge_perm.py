# -*- coding: utf-8 -*-
"""回归（隔离进程 8795，不碰 8765）：注入 worker 被「永久」卡死（fake _send_inputs 等到测试放行）后
   stop → start → tap 仍能正常返回（200 JSON，不挂起），且放行后 worker 自我回收、输入恢复可用。

覆盖刑部口径：
  B1) 永久阻塞中 /api/input 合法请求 ≤1.5s 返回 200 JSON（ok:false / error:"input busy"）
  B2) 期间 ping / status 正常；stop 成功（active:false、viewers=0、monitors=1、无残留 pressed）
  B3) 阻塞未解除的情况下再次 start（active:true）→ tap 仍 ≤1.5s 返回 200 JSON（busy，不挂起）
  B4) 再次 stop 正常（active:false、monitors=1）
  C ) 放行后：旧 worker 退出（screen-input 线程消失、_inj_busy=False）→ start → tap 200 ok:true → stop
"""
import http.client
import json
import os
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

CALLS = []
FAKE = {"hang": False, "gate": threading.Event(), "entered": threading.Event(), "lock": threading.Lock()}


def fake_send(events):
    """替代 user32.SendInput：hang=True 时无视超时地等到放行（模拟永久卡死，不自动解除）。"""
    with FAKE["lock"]:
        CALLS.append([int(e.mi.dwFlags) for e in events])
    if FAKE["hang"]:
        FAKE["entered"].set()
        FAKE["gate"].wait()          # 无 timeout：永久阻塞直到测试显式放行
    return True


sb._send_inputs = fake_send


def api(method, path, body=None, timeout=15):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers={"Content-Type": "application/json"} if data else {})
        r = c.getresponse()
        txt = r.read().decode("utf-8", "replace")
        try:
            return r.status, json.loads(txt), txt
        except Exception:
            return r.status, None, txt
    finally:
        c.close()


def call(method, path, body=None, timeout=20):
    t0 = time.time()
    try:
        code, d, txt = api(method, path, body, timeout=timeout)
    except Exception as e:
        return None, None, "EXC %r" % (e,), time.time() - t0
    return code, d, txt, time.time() - t0


def names():
    return sorted(t.name for t in threading.enumerate() if t.name.startswith("screen-"))


def status_line(tag, dt=None):
    code, d, txt, dt2 = call("GET", "/api/screen/status", timeout=5)
    print("   [%s] status -> %s in %.1f ms | active=%s viewers=%s capturing=%s error=%s" % (
        tag, code, (dt if dt is not None else dt2) * 1000, d.get("active"), d.get("viewers"),
        d.get("capturing"), d.get("error")))
    return d


print("== 0) 基线：start")
code, d, txt, dt = call("POST", "/api/screen/start")
print("start -> %s active=%s mode=%s in %.2fs" % (code, d.get("active"), d.get("mode"), dt))
status_line("baseline")
code, d, txt, dt = call("GET", "/api/ping", timeout=5)
print("   [baseline] ping -> %s in %.1f ms" % (code, dt * 1000))

print("== B) worker 永久阻塞（无超时，等测试放行）")
FAKE["hang"] = True
code, d, txt, dt1 = call("POST", "/api/input", {"t": "move", "x": 0.5, "y": 0.5})
print("B1 move#1(入队并卡死) -> %s %s in %.0f ms | worker_entered=%s" % (
    code, txt, dt1 * 1000, FAKE["entered"].wait(1.0)))
code, d, txt, dt2 = call("POST", "/api/input", {"t": "move", "x": 0.6, "y": 0.5})
print("B1 move#2 -> %s %s in %.1f ms" % (code, txt, dt2 * 1000))
t0 = time.time(); code, d, txt, dtp = call("GET", "/api/ping", timeout=5)
print("B2 ping -> %s in %.1f ms" % (code, dtp * 1000))
status_line("hang-1")
print("   阻塞中: screen threads=%s _inj_busy=%s _inj_thread_alive=%s" % (
    names(), sb._inj_busy, bool(sb._inj_thread and sb._inj_thread.is_alive())))

tt0 = time.time()
code, d, txt, dts = call("POST", "/api/screen/stop")
print("B2 stop -> %s ok=%s active=%s in %.2fs" % (code, d.get("ok"), d.get("active"), dts))
time.sleep(0.3)
st = status_line("after-stop-1")
print("   stop 后: monitors=%d %s | _pressed=%s | _inj_busy=%s | _inj_thread_alive=%s | viewers=%s" % (
    len(sb._monitors()), [m["rect"] for m in sb._monitors()], dict(sb._pressed), sb._inj_busy,
    bool(sb._inj_thread and sb._inj_thread.is_alive()), st.get("viewers")))

print("== B3) 阻塞未解除 → 再 start → tap")
code, d, txt, dt = call("POST", "/api/screen/start")
print("start -> %s active=%s in %.2fs | _inj_busy=%s | screen threads=%s" % (
    code, d.get("active"), dt, sb._inj_busy, names()))
code, d, txt, dtt = call("POST", "/api/input", {"t": "tap", "x": 0.6, "y": 0.5})
print("B3 tap(阻塞中) -> %s %s in %.1f ms" % (code, txt, dtt * 1000))
code, d, txt, dtd = call("POST", "/api/input", {"t": "down", "x": 0.6, "y": 0.5})
print("B3 down(阻塞中) -> %s %s in %.1f ms | _pressed=%s" % (code, txt, dtd * 1000, dict(sb._pressed)))
status_line("hang-2")

print("== B4) 再次 stop（仍阻塞）")
code, d, txt, dt = call("POST", "/api/screen/stop")
print("B4 stop -> %s ok=%s active=%s in %.2fs" % (code, d.get("ok"), d.get("active"), dt))
time.sleep(0.3)
print("   stop 后: monitors=%d | _pressed=%s | _inj_busy=%s" % (
    len(sb._monitors()), dict(sb._pressed), sb._inj_busy))

print("== C) 放行：旧 worker 自我回收，输入恢复")
with FAKE["lock"]:
    n_before = len(CALLS)
FAKE["hang"] = False
FAKE["gate"].set()
t_wait = time.time()
while time.time() - t_wait < 5.0 and (sb._inj_busy or "screen-input" in names()):
    time.sleep(0.02)
print("放行后 %.2fs: _inj_busy=%s | screen threads=%s | _inj_retire=%s" % (
    time.time() - t_wait, sb._inj_busy, names(), sb._inj_retire))
with FAKE["lock"]:
    after = CALLS[n_before:]
print("补发批次:", [[hex(f) for f in c] for c in after][:4])
code, d, txt, dt = call("POST", "/api/screen/start")
print("start -> %s active=%s in %.2fs" % (code, d.get("active"), dt))
code, d, txt, dtt = call("POST", "/api/input", {"t": "tap", "x": 0.6, "y": 0.5})
print("C tap(恢复后) -> %s %s in %.1f ms | _pressed=%s" % (code, txt, dtt * 1000, dict(sb._pressed)))
code, d, txt, dtm = call("POST", "/api/input", {"t": "move", "x": 0.5, "y": 0.5})
print("C move(恢复后) -> %s %s in %.1f ms" % (code, txt, dtm * 1000))
code, d, txt, dt = call("POST", "/api/screen/stop")
time.sleep(0.4)
print("C stop -> ok=%s active=%s in %.2fs | final monitors=%d | _pressed=%s | screen threads=%s" % (
    d.get("ok"), d.get("active"), dt, len(sb._monitors()), dict(sb._pressed), names()))
sys.stdout.flush()
os._exit(0)
