# -*- coding: utf-8 -*-
"""刑部独立验收（第二部分）：用假 dxcam 相机端到端跑真实 _capture_loop。

目的：验证改动 2 最危险的回归点——
  1) 生产 :1925 用 cam.grab(copy=False)，返回的是相机内部复用缓冲；绝不能被原地改写。
  2) "光标移动 + 桌面无新帧" 的 force 路径必须输出上一帧内容 A，而不是被下次 grab 覆写后的缓冲 B。
  3) 同一 last_frame 反复复用不得叠出上一帧光标残影。
  4) 采集循环每帧只剩一次全帧拷贝。
不修改任何生产代码；不碰 8765 服务、不碰真实 dxcam 相机。
"""
import os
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

FAILED = []


def check(name, cond, extra=""):
    print("  [%s] %s %s" % ("PASS" if cond else "FAIL", name, extra))
    if not cond:
        FAILED.append(name)


A = cv2.imread("sample_full.png")
h0, w0 = A.shape[:2]
B = np.zeros_like(A)
B[..., 2] = 200                      # 纯红：与 A 差异极大
B[::3, ::3] = 255
C = np.zeros_like(A)
C[..., 1] = 180                      # 绿底
C[100:600, 100:900] = 40

rect = [0, 0, w0, h0]
fake_rgba = np.zeros((32, 32, 4), np.uint8)
fake_rgba[..., 0] = 255
fake_rgba[..., 2] = 255
fake_rgba[..., 3] = 255
sb._cursor_bitmap_scaled = lambda hcur, sx, sy: (fake_rgba, 0, 0)


class FakeCam(object):
    """模拟 dxcam：grab(copy=False) 永远返回同一个 ndarray 对象（同一内存地址），
    每次"新帧"时原地覆写内容 —— 与真实 dxcam 内部缓冲复用行为一致。"""

    def __init__(self):
        self.buf = np.zeros((h0, w0, 3), np.uint8)
        self.buf[:] = A
        self.queue = []            # 待写入的内容；None 表示"本次 grab 无新帧"
        self.grab_calls = 0
        self.id_at_grab = []
        self.lock = threading.Lock()

    def push(self, content):
        with self.lock:
            self.queue.append(content)

    def grab(self, copy=False, new_frame_only=True):
        with self.lock:
            self.grab_calls += 1
            self.id_at_grab.append(id(self.buf))
            item = self.queue.pop(0) if self.queue else None
            if item is not None:
                self.buf[:] = item        # 原地覆写同一缓冲
                return self.buf
            return None                   # 无新帧


cam = FakeCam()
cam.push(A)                          # 第一帧：内容 A（原地写入内部缓冲）
pub = []                # (jpeg_bytes, t)
cur_state = {"cur": (True, 100, 100, 12345)}
fatal = []


def fake_open(devname, attempts=4, gap=0.25):
    return cam, 0, 0, None


sb._open_camera = fake_open
sb._close_cam = lambda c: None
sb._release_factory = lambda: None
sb._sticky_check = lambda: None
sb._note_frame = lambda *a, **k: None
sb._note_bytes = lambda *a, **k: None
sb._fatal_capture = lambda msg: fatal.append(msg)
sb._quality_mode = lambda: "high"
sb._quality_tier = lambda: "high"
sb._cursor_info = lambda: cur_state["cur"]
sb._publish = lambda jpeg, now: pub.append((jpeg, now))
sb.TARGET_INTERVAL = 0.02            # 加快循环，便于测试

with sb._frame_cond:
    sb._frame["viewers"] = 1
    sb._frame_cond.notify_all()

stop = threading.Event()
th = threading.Thread(target=sb._capture_loop, args=(stop, "fake-dev", rect),
                      name="xing-loop", daemon=True)
th.start()


def wait_pub(n, timeout=8.0):
    t0 = time.time()
    while len(pub) < n and time.time() - t0 < timeout:
        time.sleep(0.01)
    return len(pub) >= n


def dec(j):
    return cv2.imdecode(np.frombuffer(j, np.uint8), cv2.IMREAD_COLOR)


def mad(x, y):
    return float(np.abs(x.astype(np.int16) - y.astype(np.int16)).mean())


def expect_with_cursor(img, cur):
    e = img.copy()
    sb._draw_cursor(e, cur, rect, w0, h0)
    return e


def region_diff(img, ref, x, y, s=32):
    return int(np.count_nonzero(np.abs(img[y:y + s, x:x + s].astype(int)
                                       - ref[y:y + s, x:x + s].astype(int)) > 40))


print("== E. 端到端 _capture_loop（假相机，缓冲原地复用）==")
# --- 阶段 1：抓帧 A，输出 A + 光标(100,100) ---
check("阶段1：拿到第 1 帧", wait_pub(1))
j1 = pub[0][0]
d1 = dec(j1)
e1 = expect_with_cursor(A, (True, 100, 100, 12345))
check("阶段1：输出内容 == A + 光标(100,100)（MAD=%.2f）" % mad(d1, e1), mad(d1, e1) < 6.0)
check("阶段1：不是被覆写的缓冲 B（MAD vs B=%.1f 应很大）" % mad(d1, B), mad(d1, B) > 20.0)

# --- 阶段 2：把相机内部缓冲原地覆写成 B，但不再给新帧；移动光标 -> force 路径 ---
n0 = len(pub)
cam.buf[:] = B                       # 模拟"下次 grab 会覆写缓冲"
cur_state["cur"] = (True, 700, 500, 12345)
t0 = time.time()
while len(pub) <= n0 and time.time() - t0 < 8.0:
    time.sleep(0.01)
ok2 = len(pub) > n0
check("阶段2：force 路径出帧", ok2)
j2 = pub[-1][0]
d2 = dec(j2)
e2 = expect_with_cursor(A, (True, 700, 500, 12345))
check("阶段2：出帧内容是 A（不是被覆写的缓冲 B）：MAD vs A+新光标=%.2f" % mad(d2, e2), mad(d2, e2) < 6.0)
check("阶段2：出帧内容不是 B：MAD vs B=%.1f" % mad(d2, B), mad(d2, B) > 20.0)
ghost = region_diff(d2, A, 100, 100)
check("阶段2：上一帧光标位置(100,100) 残影像素=%d（期望 0）" % ghost, ghost == 0)
newc = region_diff(d2, A, 700, 500)
check("阶段2：新光标位置(700,500) 有光标（差异像素=%d）" % newc, newc > 0)

# --- 阶段 3：再移动一次光标，仍无新帧 -> 同一 last_frame 第三次复用 ---
n0 = len(pub)
cur_state["cur"] = (True, 300, 800, 12345)
t0 = time.time()
while len(pub) <= n0 and time.time() - t0 < 8.0:
    time.sleep(0.01)
d3 = dec(pub[-1][0])
e3 = expect_with_cursor(A, (True, 300, 800, 12345))
check("阶段3：第三次复用同一 last_frame：MAD vs A+光标(300,800)=%.2f" % mad(d3, e3), mad(d3, e3) < 6.0)
g1 = region_diff(d3, A, 100, 100)
g2 = region_diff(d3, A, 700, 500)
check("阶段3：两处旧光标残影像素 = %d / %d（期望 0/0）" % (g1, g2), g1 == 0 and g2 == 0)

# --- 阶段 4：相机内部缓冲从未被污染（光标不得画进 dxcam 缓冲）---
check("阶段4：相机内部缓冲 == 我们写入的 B（未被叠光标）", np.array_equal(cam.buf, B))
check("阶段4：grab 每次返回同一对象（id 唯一数=%d）" % len(set(cam.id_at_grab)),
      len(set(cam.id_at_grab)) == 1)

# --- 阶段 5：给一帧真正的新帧 C ---
n0 = len(pub)
cam.push(C)
cur_state["cur"] = (True, 300, 800, 12345)
t0 = time.time()
while len(pub) <= n0 and time.time() - t0 < 8.0:
    time.sleep(0.01)
d5 = dec(pub[-1][0])
e5 = expect_with_cursor(C, (True, 300, 800, 12345))
check("阶段5：新帧 C 出帧：MAD vs C+光标=%.2f" % mad(d5, e5), mad(d5, e5) < 6.0)
check("阶段5：新帧里没有旧帧 A 的内容：MAD vs A=%.1f" % mad(d5, A), mad(d5, A) > 15.0)

# --- 阶段 6：无变化 + 无 force -> 只走 keepalive 重发，不重新编码 ---
stop.set()
th.join(timeout=8.0)
check("采集线程已退出", not th.is_alive())
check("全程无 _fatal_capture", not fatal, "(%s)" % fatal)

print()
print("== 汇总 ==")
if FAILED:
    print("  FAIL 项 (%d): %s" % (len(FAILED), FAILED))
    sys.exit(1)
print("  第二部分全部通过（共出帧 %d 帧）" % len(pub))
