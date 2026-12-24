# -*- coding: utf-8 -*-
"""刑部独立性能复测（第三部分）：不引用工部任何数字，自己重测。

三条独立测法：
  1) 离线链路对比：自己实现"改动前链路"与"改动后链路"，同一批真实帧，high 档 q80，n=60。
  2) 分项：变化检测旧/新、单次 frame.copy()、JPEG 编码。
  3) 端到端：用假相机跑真实 _capture_loop（TARGET_INTERVAL=0，无等待），
     以相邻两次 grab 的间隔作为"真实单 tick 耗时"。
"""
import os
import statistics
import sys
import threading
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.join(os.path.dirname(HERE), "monitor")
sys.path.insert(0, MON)
os.chdir(os.path.join(MON, "vdd"))
cv2.setNumThreads(1)

import screen_bridge as sb          # noqa: E402

STEP, T = sb.CHANGE_STEP, sb.CHANGE_DIFF

f = cv2.imread("sample_full.png")
h0, w0 = f.shape[:2]
f2 = f.copy()
f2[100:400, 100:900] = 255
rect = [0, 0, w0, h0]
fake_rgba = np.zeros((32, 32, 4), np.uint8)
fake_rgba[..., 0] = 255
fake_rgba[..., 2] = 255
fake_rgba[..., 3] = 255
sb._cursor_bitmap_scaled = lambda hcur, sx, sy: (fake_rgba, 0, 0)
cur = (True, 800, 600, 12345)
s_prev = np.ascontiguousarray(f[::STEP, ::STEP])
s_new = np.ascontiguousarray(f2[::STEP, ::STEP])


def cd_old(s1, s2):
    d = cv2.absdiff(s1, s2).max(axis=2)
    return int(np.count_nonzero(d > T))


def cd_new(s1, s2):
    d = cv2.absdiff(s1, s2)
    m = cv2.max(cv2.max(d[..., 0], d[..., 1]), d[..., 2])
    return int(cv2.countNonZero(cv2.threshold(m, T, 255, cv2.THRESH_BINARY)[1]))


def tick_old():
    """改动前链路：采集循环拷 1 次 + _encode_tier 内再拷 1 次 + 旧变化检测。"""
    last_frame = f.copy()
    small = np.ascontiguousarray(f[::STEP, ::STEP])
    cd_old(small, s_prev)
    img = last_frame.copy()
    sb._draw_cursor(img, cur, rect, w0, h0)
    ok, b = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    return len(b)


def tick_new():
    """改动后链路：唯一一次全帧拷贝 + 新变化检测 + owned/keep_clean 编码。"""
    base = f.copy()
    small = np.ascontiguousarray(f[::STEP, ::STEP])
    cd_new(small, s_prev)
    r = sb._encode_for_publish(base, cur, rect, "high", owned=True, keep_clean=True)
    return len(r[0])


def bench(fn, n=60, warm=5):
    for _ in range(warm):
        fn()
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t) * 1000.0)
    ts.sort()
    return {"median": ts[len(ts) // 2], "mean": statistics.fmean(ts),
            "p90": ts[int(len(ts) * 0.9)], "min": ts[0], "max": ts[-1]}


def show(label, d):
    print("  %-26s median %6.2fms  mean %6.2fms  p90 %6.2fms  (min %.2f / max %.2f)"
          % (label, d["median"], d["mean"], d["p90"], d["min"], d["max"]))


print("== F1. 离线链路对比（真实帧 %dx%d，high 档 q80，n=60）==" % (w0, h0))
print("  JPEG 体积: 改动前 %dKB / 改动后 %dKB" % (tick_old() // 1024, tick_new() // 1024))
# 交替测量，避免热漂移偏向任一方
res = {"old": [], "new": []}
for _ in range(3):
    res["old"].append(bench(tick_old, n=20))
    res["new"].append(bench(tick_new, n=20))


def agg(key):
    return {k: statistics.fmean([r[k] for r in res[key]]) for k in ("median", "mean", "p90", "min", "max")}


o, n = agg("old"), agg("new")
show("改动前 tick（3x20 交替）", o)
show("改动后 tick（3x20 交替）", n)
print("  节省: median %.2fms  mean %.2fms  p90 %.2fms" % (o["median"] - n["median"],
                                                          o["mean"] - n["mean"], o["p90"] - n["p90"]))
print()

print("== F2. 分项（median，n=60）==")
show("变化检测 旧", bench(lambda: cd_old(s_prev, s_new), 60))
show("变化检测 新", bench(lambda: cd_new(s_prev, s_new), 60))
show("frame.copy() 一次", bench(lambda: f.copy(), 60))
show("ascontiguous 小图", bench(lambda: np.ascontiguousarray(f[::STEP, ::STEP]), 60))
base_tmp = f.copy()
show("_encode_for_publish(high)", bench(lambda: sb._encode_for_publish(
    base_tmp, cur, rect, "high", owned=True, keep_clean=True), 60))
print("  目标 tick 预算 TARGET_INTERVAL = %.1fms" % (sb.TARGET_INTERVAL * 1000.0))
print()


# ---------------- 端到端 ----------------
print("== F3. 端到端真实 _capture_loop（假相机，TARGET_INTERVAL=0，n=60）==")


class FakeCam(object):
    def __init__(self):
        self.buf = np.zeros((h0, w0, 3), np.uint8)
        self.buf[:] = f
        self.n = 0
        self.stamps = []
        self.lock = threading.Lock()

    def grab(self, copy=False, new_frame_only=True):
        with self.lock:
            self.stamps.append(time.perf_counter())
            self.n += 1
            # 每次都"有新帧"（内容交替微变，保证走 changed 路径 = 最坏情况）
            self.buf[0:8, 0:8] = (self.n * 7) % 255
            return self.buf


cam = FakeCam()
pub = []
sb._open_camera = lambda devname, attempts=4, gap=0.25: (cam, 0, 0, None)
sb._close_cam = lambda c: None
sb._release_factory = lambda: None
sb._sticky_check = lambda: None
sb._note_frame = lambda *a, **k: None
sb._note_bytes = lambda *a, **k: None
sb._fatal_capture = lambda msg: None
sb._quality_mode = lambda: "high"
sb._quality_tier = lambda: "high"
sb._cursor_info = lambda: cur
sb._publish = lambda jpeg, now: pub.append(jpeg)
sb.TARGET_INTERVAL = 0.0             # 不等待，纯 tick 开销
with sb._frame_cond:
    sb._frame["viewers"] = 1
    sb._frame_cond.notify_all()
stop = threading.Event()
th = threading.Thread(target=sb._capture_loop, args=(stop, "fake-dev", rect),
                      name="xing-bench-loop", daemon=True)
th.start()
t0 = time.time()
while len(cam.stamps) < 80 and time.time() - t0 < 30:
    time.sleep(0.05)
stop.set()
th.join(timeout=10.0)
st = cam.stamps
gaps = [(st[i + 1] - st[i]) * 1000.0 for i in range(len(st) - 1)]
gaps = gaps[10:]                      # 去掉启动/相机打开预热
gaps.sort()
if gaps:
    print("  真实 _capture_loop 单 tick（含 1 次全帧拷贝 + 变化检测 + 光标叠加 + high q80 编码 + 发布）")
    print("    n=%d  median %.2fms  mean %.2fms  p90 %.2fms  max %.2fms"
          % (len(gaps), gaps[len(gaps) // 2], statistics.fmean(gaps),
             gaps[int(len(gaps) * 0.9)], gaps[-1]))
    print("    出帧数 %d" % len(pub))
else:
    print("  未采到样本")
print("== done ==")
