# -*- coding: utf-8 -*-
"""轻量集成自测（不碰 8765 生命周期）：在本进程用主屏输出跑 _capture_loop（1 个假 viewer），
验证 ①静态保活 ~10fps ②光标移动强制出帧 ~25fps ③刚注入强制出帧 ④status/quality 统计字段。
用法: python vdd/t_loop_smoke.py"""
import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.dirname(HERE)
sys.path.insert(0, MON)
os.chdir(MON)
import screen_bridge as sb  # noqa: E402

sb._ensure_dpi_aware()
u = sb._user32
u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
u.SetCursorPos.restype = wintypes.BOOL

snap = sb._snapshot()
dev = snap["primary_dev"]
pl, pt, pr_, pb = snap["primary_rect"]
rect = [int(pl), int(pt), int(pr_ - pl), int(pb - pt)]
orig = sb._cursor_info()
print("dev=%s rect=%s cursor=%s" % (dev, rect, orig))

with sb._frame_cond:
    sb._frame["viewers"] = 1
    sb._frame["stream_gen"] += 1

stop = threading.Event()
t = threading.Thread(target=sb._capture_loop, args=(stop, dev, rect), name="t-cap", daemon=True)
t.start()
time.sleep(1.2)          # 等相机打开


def seq_rate(dur):
    with sb._frame_cond:
        s0 = int(sb._frame["seq"])
    t0 = time.time()
    time.sleep(dur)
    with sb._frame_cond:
        s1 = int(sb._frame["seq"])
    dt = time.time() - t0
    return (s1 - s0), dt


print("== A) 静态内容（无光标移动、无注入）")
n, dt = seq_rate(2.0)
print("   发布 %d 帧 / %.2fs -> %.1f fps（预期 ~10fps 保活）" % (n, dt, n / dt))
print("   quality:", sb._quality_view().get("frame_w"), sb._quality_view().get("frame_h"),
      sb._quality_view().get("jpeg_q"), "cursor_drawn=%s" % sb._quality_view().get("cursor_drawn"),
      "kbps=%s" % sb._quality_view().get("kbps"))

print("== B) 光标在 rect 内连续移动（强制出帧）")
n_tick = 0
t0 = time.time()
next_t = time.time()
with sb._frame_cond:
    s0 = int(sb._frame["seq"])
while time.time() - t0 < 2.0:
    fx = 0.2 + 0.6 * ((n_tick * 0.02) % 1.0)
    u.SetCursorPos(int(rect[0] + fx * rect[2]), int(rect[1] + 0.4 * rect[3]))
    n_tick += 1
    next_t += sb.TARGET_INTERVAL
    d = next_t - time.time()
    if d > 0:
        time.sleep(d)
with sb._frame_cond:
    s1 = int(sb._frame["seq"])
dt = time.time() - t0
print("   发布 %d 帧 / %.2fs -> %.1f fps（预期 ~25fps）" % (s1 - s0, dt, (s1 - s0) / dt))

print("== C) 不动光标但持续注入（_input_state['ts'] 刷新 -> 强制出帧）")
t0 = time.time()
next_t = time.time()
with sb._frame_cond:
    s0 = int(sb._frame["seq"])
while time.time() - t0 < 1.5:
    sb._input_state["ts"] = time.time()
    next_t += sb.TARGET_INTERVAL
    d = next_t - time.time()
    if d > 0:
        time.sleep(d)
with sb._frame_cond:
    s1 = int(sb._frame["seq"])
dt = time.time() - t0
print("   发布 %d 帧 / %.2fs -> %.1f fps（预期 ~25fps）" % (s1 - s0, dt, (s1 - s0) / dt))

q = sb._quality_view()
print("== D) 统计: mode=%s tier=%s frame=%sx%s q=%s cursor_drawn=%s kbps=%s" % (
    q.get("mode"), q.get("tier"), q.get("frame_w"), q.get("frame_h"), q.get("jpeg_q"),
    q.get("cursor_drawn"), q.get("kbps")))

print("== E) auto 档自适应（合成数据）")
sb._set_quality_mode("auto")
now = time.time()
for i in range(3):
    sb._auto_adapt(now + i * 0.05, 600 * 1024, 12.0, "high")     # 连续 3 帧超预算
print("   连续 3 帧超预算后 tier=%s（预期 mid）" % sb._quality_view().get("tier"))
for i in range(25):
    sb._auto_adapt(now + 10 + i * 0.4, 80 * 1024, 5.0, sb._quality_view().get("tier"))
print("   余量充足 ~8s/20 帧后 tier=%s（预期回到 high）" % sb._quality_view().get("tier"))
sb._set_quality_mode("high")

stop.set()
t.join(timeout=6.0)
print("== F) 循环退出: thread_alive=%s capturing=%s" % (t.is_alive(), sb._frame["capturing"]))
if orig:
    u.SetCursorPos(int(orig[1]), int(orig[2]))
print("== done, cursor restored -> %s" % (sb._cursor_info(),))
sys.stdout.flush()
os._exit(0)
