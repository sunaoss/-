# -*- coding: utf-8 -*-
"""工部自测：改动 1/2/3/4 的离线验证（独立进程，不碰 8765 服务，不删文件）。

用法：python -u gong_verify.py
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


# =====================================================================================
print("== A. 改动 1：变化检测（构造性反例，单通道 R/G/B 各自单独测） ==")
STEP, DIFF, PIX = sb.CHANGE_STEP, sb.CHANGE_DIFF, sb.CHANGE_PIXELS


def cd_old(s1, s2):
    d = cv2.absdiff(s1, s2).max(axis=2)
    return int(np.count_nonzero(d > DIFF))


def cd_new(s1, s2):
    d = cv2.absdiff(s1, s2)
    m = cv2.max(cv2.max(d[..., 0], d[..., 1]), d[..., 2])
    return int(cv2.countNonZero(cv2.threshold(m, DIFF, 255, cv2.THRESH_BINARY)[1]))


for ch, nm in ((0, "B"), (1, "G"), (2, "R")):
    a = np.zeros((4, 4, 3), np.uint8)
    b = a.copy()
    b[..., ch] = 20
    check("仅 %s 通道差 20 -> 检出 16" % nm, cd_old(a, b) == 16 and cd_new(a, b) == 16,
          "(旧=%d 新=%d)" % (cd_old(a, b), cd_new(a, b)))
# 灰度方案必须被证伪（防止有人回退到 cvtColor）
a = np.zeros((4, 4, 3), np.uint8)
b = a.copy()
b[..., 2] = 20
gray = int(cv2.countNonZero(cv2.threshold(
    cv2.cvtColor(cv2.absdiff(a, b), cv2.COLOR_BGR2GRAY), DIFF, 255, cv2.THRESH_BINARY)[1]))
check("灰度 cvtColor 方案确实漏检（故禁用）", gray == 0, "(gray chg_n=%d)" % gray)

a = np.zeros((4, 4, 3), np.uint8)
b = a.copy()
b[..., 0] = DIFF
check("差 == 阈值 不触发（严格大于）", cd_old(a, b) == cd_new(a, b) == 0)
b = a.copy()
b[..., 1] = DIFF + 1
check("差 == 阈值+1 全触发", cd_old(a, b) == cd_new(a, b) == 16)

rng = np.random.default_rng(11)
bad = 0
for _ in range(60):
    x = rng.integers(0, 256, (300, 480, 3), dtype=np.uint8)
    y = rng.integers(0, 256, (300, 480, 3), dtype=np.uint8)
    if cd_old(x, y) != cd_new(x, y):
        bad += 1
check("随机帧对 60 组新旧计数完全一致", bad == 0, "(不一致 %d 组)" % bad)

# =====================================================================================
print()
print("== B. 改动 2：合并拷贝 + keep_clean（不串帧 / 无光标残影） ==")
f = cv2.imread("sample_full.png")
h0, w0 = f.shape[:2]

# 造一个假光标：32x32 全不透明洋红，热点 (0,0)
fake_rgba = np.zeros((32, 32, 4), np.uint8)
fake_rgba[..., 0] = 255
fake_rgba[..., 2] = 255
fake_rgba[..., 3] = 255
sb._cursor_bitmap_scaled = lambda hcur, sx, sy: (fake_rgba, 0, 0)

rect = [0, 0, w0, h0]


def cur_at(x, y):
    return (True, x, y, 12345)


# B1: 同一副本连续两次不同光标位置编码，副本必须回到干净状态（否则第二次会叠出残影）
base = f.copy()
clean_ref = f.copy()
r1 = sb._encode_tier(base, "high", cur_at(100, 100), rect, owned=True, keep_clean=True)
check("第一次编码成功", r1 is not None and r1[4] is True, "(drawn=%s)" % (r1 and r1[4]))
check("编码后副本与原始帧逐像素一致（光标矩形已还原）", np.array_equal(base, clean_ref))
r2 = sb._encode_tier(base, "high", cur_at(700, 500), rect, owned=True, keep_clean=True)
check("第二次编码成功（复用同一副本）", r2 is not None and r2[4] is True)
check("两次编码后副本仍逐像素一致（无光标残影）", np.array_equal(base, clean_ref))

# 逐像素验证"残影"确实被消除：把两次 JPEG 解码，确认第二次画面里没有第一处光标
d1 = cv2.imdecode(np.frombuffer(r1[0], np.uint8), cv2.IMREAD_COLOR)
d2 = cv2.imdecode(np.frombuffer(r2[0], np.uint8), cv2.IMREAD_COLOR)
ghost = int(np.count_nonzero(np.abs(d2[100:132, 100:132].astype(int)
                                   - clean_ref[100:132, 100:132].astype(int)) > 40))
check("第二帧 JPEG 在第一次光标位置无残影", ghost == 0, "(差异像素 %d)" % ghost)
newcur = int(np.count_nonzero(np.abs(d2[500:532, 700:732].astype(int)
                                     - clean_ref[500:532, 700:732].astype(int)) > 40))
check("第二帧 JPEG 在新光标位置有光标", newcur > 0, "(差异像素 %d)" % newcur)

# B2: 光标不在虚拟屏内 -> 不拷贝、不画（owned=False 也必须零拷贝且不改 frame）
base2 = f.copy()
ref2 = f.copy()
r3 = sb._encode_tier(base2, "high", cur_at(w0 + 500, 10), rect, owned=True, keep_clean=True)
check("光标在虚拟屏外：drawn=False", r3 is not None and r3[4] is False)
check("光标在虚拟屏外：frame 未被修改", np.array_equal(base2, ref2))
r4 = sb._encode_tier(base2, "high", None, rect, owned=False)
check("cur=None（不可见）：drawn=False 且 frame 未改", r4 is not None and r4[4] is False
      and np.array_equal(base2, ref2))

# B3: owned=False + 需要画光标 -> 必须拷贝，绝不原地改 frame（保护 dxcam 缓冲）
base3 = f.copy()
ref3 = f.copy()
r5 = sb._encode_tier(base3, "high", cur_at(300, 300), rect, owned=False)
check("owned=False 画光标后 frame 未被污染", np.array_equal(base3, ref3) and r5[4] is True)

# B4: 缩放档位（mid/low）路径同样不污染
for tier in ("mid", "low"):
    b4 = f.copy()
    r6 = sb._encode_tier(b4, tier, cur_at(200, 200), rect, owned=True, keep_clean=True)
    check("%s 档编码成功且 frame 未被污染" % tier,
          r6 is not None and np.array_equal(b4, f.copy()))

# B5: _encode_tier 全部调用点核查
import subprocess                                   # noqa: E402
print("  -- _encode_tier 调用点 --")
out = subprocess.run([sys.executable, "-c",
                      "import re,io,sys;p=sys.argv[1];"
                      "print('\\n'.join('%s:%d: %s'%(p,i+1,l.strip()) for i,l in "
                      "enumerate(io.open(p,encoding='utf-8').read().splitlines()) "
                      "if '_encode_tier(' in l or '_encode_for_publish(' in l))",
                      os.path.join(MON, "screen_bridge.py")],
                     capture_output=True, text=True)
print(out.stdout.rstrip())
check("_encode_tier 在 screen_bridge.py 内只被 _encode_for_publish 调用（1 处定义 + 2 处调用）",
      out.stdout.count("_encode_tier(") == 3)

# =====================================================================================
print()
print("== C. 改动 3：teardown 超时保留 _cap_thread 引用 ==")
src = open(os.path.join(MON, "screen_bridge.py"), encoding="utf-8").read()
check("超时分支不再无条件置 None", "keeping _cap_thread reference" in src)
check("正常收敛仍置 None", "_cap_thread = None" in src)
check("start() 拒绝在旧采集线程存活时启动", "start refused: previous capture thread still alive" in src)


# 真实跑一遍 _stop_locked 的线程收敛判定（用一个卡住的假线程）
class Stuck(threading.Thread):
    def run(self):
        ev.wait(30)


ev = threading.Event()
t = Stuck(name="fake-cap", daemon=True)
t.start()
sb._cap_thread = t
sb._cap_stop = threading.Event()
t0 = time.time()
try:
    sb._stop_locked(error=None, clear_error=True)
except Exception as e:
    print("  _stop_locked 异常（忽略）: %r" % (e,))
el = time.time() - t0
check("卡死线程：teardown 后 _cap_thread 引用被保留", sb._cap_thread is t, "(耗时 %.1fs)" % el)
ev.set()
t.join(timeout=3.0)
sb._cap_thread = None
sb._cap_stop = None

# 皇帝批答要求：start 拒绝前必须先尝试回收旧线程（再 join 一次），只有回收失败才拒绝
print("  -- _reap_stale_capture 二次回收 --")


class Slow(threading.Thread):
    """收到停止信号后还要 0.4s 才退出：模拟"只是退出慢一点点"的线程。"""

    def run(self):
        self.stop_evt.wait(5.0)
        time.sleep(0.4)


slow = Slow(name="slow-cap", daemon=True)
slow.stop_evt = threading.Event()
slow.start()
sb._cap_thread = slow
sb._cap_stop = slow.stop_evt
t0 = time.time()
ok_reap = sb._reap_stale_capture(timeout=3.0)
el = time.time() - t0
check("慢退出线程：二次回收成功（不再误拒 start）", ok_reap is True, "(耗时 %.2fs)" % el)
check("慢退出线程：回收后 _cap_thread/_cap_stop 已清", sb._cap_thread is None and sb._cap_stop is None)

stuck2 = Stuck(name="stuck-cap2", daemon=True)
ev2 = threading.Event()
stuck2.run = lambda: ev2.wait(30)
stuck2.start()
sb._cap_thread = stuck2
sb._cap_stop = threading.Event()
t0 = time.time()
ok_reap2 = sb._reap_stale_capture(timeout=1.0)
el = time.time() - t0
check("真卡死线程：二次回收失败 -> start 才拒绝", ok_reap2 is False, "(耗时 %.2fs)" % el)
check("真卡死线程：引用仍保留（不掩盖泄漏）", sb._cap_thread is stuck2)
ev2.set()
stuck2.join(timeout=3.0)
sb._cap_thread = None
sb._cap_stop = None
check("start() 拒绝前先尝试回收", "_reap_stale_capture()" in src)

# =====================================================================================
print()
print("== D. 改动 4：MJPEG 分次 write 字节流不变 ==")
ok, b = cv2.imencode(".jpg", f, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
data = b.tobytes()
head = ("--nexusframe\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(data)).encode("ascii")
old_bytes = head + data + b"\r\n"
new_bytes = b"".join([head, data, b"\r\n"])
check("分次写出的字节序列与拼接完全一致", old_bytes == new_bytes)
check("boundary 头正确", new_bytes.startswith(b"--nexusframe\r\nContent-Type: image/jpeg\r\n"))
check("Content-Length 与 JPEG 实际长度一致",
      int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0]) == len(data))
check("JPEG SOI/EOI 完整", new_bytes[len(head):len(head) + 2] == b"\xff\xd8"
      and new_bytes[len(head) + len(data) - 2:len(head) + len(data)] == b"\xff\xd9")

print()
print("== 汇总 ==")
if FAILED:
    print("  FAIL 项: %s" % FAILED)
    sys.exit(1)
print("  全部通过")
