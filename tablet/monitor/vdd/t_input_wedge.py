# -*- coding: utf-8 -*-
"""输入注入看门狗/防 wedge 验证（独立进程 8795，不碰 8765；用假的 _send_inputs 模拟 SendInput 被系统卡死）。
覆盖：
  A) 正常路径：tap/down/up 事件序列、flags 带 ABSOLUTE|VIRTUALDESK、坐标、_pressed 状态、返回 ok:true
  B) 卡死路径：_send_inputs 阻塞时 /api/input 在 ~INJECT_TIMEOUT 内返回 200 {"ok":false,"error":"input busy"}；
     紧随其后的请求 <50ms 直接 busy；_release_all_pressed 不阻塞；stop 不被卡死、REMOVE 正常、monitors 回 1
  C) 恢复路径：解除阻塞后 worker 自动复位（补发 up）、busy 清除、输入恢复可用、可再次 start
"""
import ctypes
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
FAKE = {"block": threading.Event(), "reset_seen": 0, "lock": threading.Lock()}


def fake_send(events):
    """替代 user32.SendInput：记录事件；FAKE['block'] 置位时模拟系统级阻塞。"""
    with FAKE["lock"]:
        CALLS.append([(int(e.mi.dwFlags), int(e.mi.dx), int(e.mi.dy), int(e.mi.mouseData)) for e in events])
    if FAKE["block"].is_set():
        # 模拟 SendInput 被输入钩子卡住，直到测试解除
        while FAKE["block"].is_set():
            time.sleep(0.02)
        # 被卡期间错过的一批释放（worker 的复位 up 对）会紧随其后到达
        return True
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


def timed_post(body, timeout=10):
    t0 = time.time()
    try:
        code, d, txt = api("POST", "/api/input", body, timeout=timeout)
    except Exception as e:
        return None, None, "EXC %r" % (e,), time.time() - t0
    return code, d, txt, time.time() - t0


def screen_threads():
    return sorted(t.name for t in threading.enumerate() if t.name.startswith("screen-"))


print("== A) 正常路径（假 SendInput 立即返回）")
code, d, _ = api("POST", "/api/screen/start")
print("start -> active=%s mode=%s" % (d.get("active"), d.get("mode")))
with FAKE["lock"]:
    CALLS.clear()
code, d, txt, dt = timed_post({"t": "tap", "x": 0.2760416666666667, "y": 0.3958333333333333})
print("tap -> %s %s in %.1f ms" % (code, txt, dt * 1000))
with FAKE["lock"]:
    calls = list(CALLS)
for c in calls:
    print("   batch:", [(hex(f), dx, dy) for f, dx, dy, _ in c])
code, d, txt, dt = timed_post({"t": "down", "x": 0.5, "y": 0.5, "button": "right"})
print("down right -> %s %s in %.1f ms | _pressed=%s" % (code, txt, dt * 1000, dict(sb._pressed)))
code, d, txt, dt = timed_post({"t": "up", "x": 0.5, "y": 0.5, "button": "right"})
print("up right   -> %s %s in %.1f ms | _pressed=%s" % (code, txt, dt * 1000, dict(sb._pressed)))

print("== B) SendInput 卡死（模拟系统级阻塞）")
FAKE["block"].set()
t0 = time.time()
code, d, txt, dt1 = timed_post({"t": "move", "x": 0.5, "y": 0.5})
print("卡死中 move #1 -> %s %s in %.1f ms (预期 ~%.0f ms 超时)" % (code, txt, dt1 * 1000, sb.INJECT_TIMEOUT * 1000))
code, d, txt, dt2 = timed_post({"t": "move", "x": 0.6, "y": 0.5})
print("卡死中 move #2 -> %s %s in %.1f ms (预期 <50ms 立即 busy)" % (code, txt, dt2 * 1000))
code, d, txt, dt3 = timed_post({"t": "down", "x": 0.6, "y": 0.5})
print("卡死中 down    -> %s %s in %.1f ms" % (code, txt, dt3 * 1000))
t0 = time.time(); sb._release_all_pressed("teardown"); dt4 = (time.time() - t0) * 1000
print("_release_all_pressed (worker 卡死中) 耗时 %.1f ms (预期 <20ms)" % dt4)
t0 = time.time(); code, d, txt = api("POST", "/api/screen/start")
print("卡死中 start(幂等) -> %s ok=%s active=%s in %.1f ms" % (code, d.get("ok"), d.get("active"), (time.time() - t0) * 1000))
t0 = time.time(); code, d, txt = api("POST", "/api/screen/stop")
print("卡死中 stop -> %s ok=%s active=%s in %.2f s" % (code, d.get("ok"), d.get("active"), time.time() - t0))
time.sleep(0.3)
mons = sb._monitors()
print("stop 后 monitors=%d %s | screen threads=%s | _pressed=%s" % (len(mons), [m["rect"] for m in mons], screen_threads(), dict(sb._pressed)))
t_wait = time.time()
while time.time() - t_wait < 3.0:
    code, d2, _ = api("GET", "/api/screen/status")
    if not d2.get("active"):
        break
    time.sleep(0.05)
print("status: active=%s viewers=%s capturing=%s error=%s" % (d2.get("active"), d2.get("viewers"), d2.get("capturing"), d2.get("error")))

print("== C) 解除阻塞后自动复位并恢复可用")
with FAKE["lock"]:
    n_before = len(CALLS)
FAKE["block"].clear()
t_wait = time.time()
while time.time() - t_wait < 3.0 and sb._inj_busy:
    time.sleep(0.02)
print("解除后 %.2f s worker 空闲, _inj_busy=%s" % (time.time() - t_wait, sb._inj_busy))
with FAKE["lock"]:
    after = CALLS[n_before:]
print("卡死批次返回后补发的事件:", [[(hex(f), dx, dy) for f, dx, dy, _ in c] for c in after][:3])
code, d, txt = api("POST", "/api/screen/start")
print("再 start -> active=%s (%.2fs)" % (d.get("active"), 0))
code, d, txt, dt = timed_post({"t": "move", "x": 0.6, "y": 0.5})
print("恢复后 move -> %s %s in %.1f ms" % (code, txt, dt * 1000))
code, d, txt = api("POST", "/api/screen/stop")
print("再 stop -> active=%s; final monitors=%d; screen threads=%s" % (d.get("active"), len(sb._monitors()), screen_threads()))
sys.stdout.flush()
os._exit(0)
