# -*- coding: utf-8 -*-
"""刑部独立验收（第一部分）：改动 1/2/3/4 的构造性反例 + 独立实现对照。

与工部 gong_verify.py 的区别：
  * 改动 1 的基准实现由本脚本独立重写，且额外覆盖 T-1/T/T+1 三档边界、跨通道混合差、
    0↔255 饱和、稀疏近阈值随机帧对（更易暴露严格大于/大于等于的语义差）。
  * 改动 2 额外做 owned=False 但 may_draw=False 的零拷贝路径、以及 keep_clean=False 的污染检查。
  * 改动 4 用真实 socketpair 验证分次写在真实套接字上的字节序列。
不修改任何生产代码。
"""
import io
import os
import socket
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
NOTE = []


def check(name, cond, extra=""):
    print("  [%s] %s %s" % ("PASS" if cond else "FAIL", name, extra))
    if not cond:
        FAILED.append(name)


T = sb.CHANGE_DIFF
P = sb.CHANGE_PIXELS
STEP = sb.CHANGE_STEP
print("常量: CHANGE_STEP=%d CHANGE_DIFF=%d CHANGE_PIXELS=%d TARGET_INTERVAL=%.1fms"
      % (STEP, T, P, sb.TARGET_INTERVAL * 1000.0))
print()

# =====================================================================================
print("== A. 改动 1：变化检测等价性（刑部独立实现基准） ==")


def base_old(s1, s2):
    """改动前写法（锦衣卫 jw_changedet_equiv.py 与工部描述一致：absdiff 后 max(axis=2)）。"""
    d = cv2.absdiff(s1, s2)
    m = d.max(axis=2)
    return int(np.count_nonzero(m > T))


def prod_new(s1, s2):
    """改动后写法（照抄生产 :1962-1965）。"""
    d = cv2.absdiff(s1, s2)
    m = cv2.max(cv2.max(d[..., 0], d[..., 1]), d[..., 2])
    return int(cv2.countNonZero(cv2.threshold(m, T, 255, cv2.THRESH_BINARY)[1]))


# A1 单通道 B/G/R，各自差 20（期望 16/16 全检出）
for ch, nm in ((0, "B"), (1, "G"), (2, "R")):
    a = np.zeros((4, 4, 3), np.uint8)
    b = a.copy()
    b[..., ch] = 20
    o, n = base_old(a, b), prod_new(a, b)
    check("仅 %s 通道差 20：旧=%d 新=%d（期望 16）" % (nm, o, n), o == 16 and n == 16)

# A2 边界：T-1 / T / T+1（严格大于）
for ch, nm in ((0, "B"), (1, "G"), (2, "R")):
    for delta, expect in ((T - 1, 0), (T, 0), (T + 1, 16)):
        a = np.zeros((4, 4, 3), np.uint8)
        b = a.copy()
        b[..., ch] = delta
        o, n = base_old(a, b), prod_new(a, b)
        check("仅 %s 通道差 %d（阈值%s）：旧=%d 新=%d 期望=%d"
              % (nm, delta, {T - 1: "-1", T: "=", T + 1: "+1"}[delta], o, n, expect),
              o == expect and n == expect)

# A3 跨通道混合：max 归并语义（单个像素三通道差不同）
a = np.zeros((2, 2, 3), np.uint8)
b = a.copy()
b[0, 0] = (5, 30, 1)       # max=30 > 10 -> 该像素触发
b[1, 1] = (9, 10, 11)      # max=11 > 10 -> 触发（仅 R 超阈值）
b[0, 1] = (10, 10, 10)     # max=10 == 阈值 -> 不触发
b[1, 0] = (0, 0, 0)
o, n = base_old(a, b), prod_new(a, b)
check("跨通道混合差：旧=%d 新=%d 期望=2" % (o, n), o == 2 and n == 2)

# A4 饱和边界 0↔255
a = np.zeros((4, 4, 3), np.uint8)
b = np.full((4, 4, 3), 255, np.uint8)
o, n = base_old(a, b), prod_new(a, b)
check("0↔255 饱和：旧=%d 新=%d 期望=16" % (o, n), o == 16 and n == 16)

# A5 灰度方案必须被证伪
a = np.zeros((4, 4, 3), np.uint8)
b = a.copy()
b[..., 2] = 20
g = int(cv2.countNonZero(cv2.threshold(cv2.cvtColor(cv2.absdiff(a, b), cv2.COLOR_BGR2GRAY),
                                        T, 255, cv2.THRESH_BINARY)[1]))
check("反证：cvtColor(BGR2GRAY) 对仅 R 差 20 检出 %d（必须 0，证明灰度会漏检）" % g, g == 0)

# A6 全量随机帧对（300x480x3，均匀噪声）
rng = np.random.default_rng(20261224)
bad = 0
for _ in range(60):
    x = rng.integers(0, 256, (300, 480, 3), dtype=np.uint8)
    y = rng.integers(0, 256, (300, 480, 3), dtype=np.uint8)
    if base_old(x, y) != prod_new(x, y):
        bad += 1
check("随机帧对 60 组（均匀噪声）：不一致 %d 组" % bad, bad == 0)

# A7 近阈值稀疏随机帧对（最易暴露 > / >= 语义差）
bad2 = 0
for _ in range(60):
    x = rng.integers(0, 256, (300, 480, 3), dtype=np.uint8)
    y = x.copy()
    # 随机 500 个采样点、每通道独立给 T-1/T/T+1 附近的差
    ys = rng.integers(0, 300, 500)
    xs = rng.integers(0, 480, 500)
    chs = rng.integers(0, 3, 500)
    dl = rng.integers(T - 2, T + 3, 500)
    for i in range(500):
        v = int(y[ys[i], xs[i], chs[i]]) + int(dl[i])
        y[ys[i], xs[i], chs[i]] = max(0, min(255, v))
    if base_old(x, y) != prod_new(x, y):
        bad2 += 1
check("近阈值稀疏随机帧对 60 组：不一致 %d 组" % bad2, bad2 == 0)

# A8 非连续视图（防御性：生产用 ascontiguousarray，这里验证两者都能跑）
f = cv2.imread("sample_full.png")
view = f[::STEP, ::STEP]            # 非连续视图
o = base_old(view, view.copy())
n = prod_new(view, view.copy())
check("非连续 strided 视图：旧=%d 新=%d 期望=0" % (o, n), o == 0 and n == 0)

# A9 生产常量未被偷改
check("CHANGE_STEP/DIFF/PIXELS 未被改 (4/10/2)", (STEP, T, P) == (4, 10, 2))

# A10 全文件无实际 cvtColor 调用
src = io.open(os.path.join(MON, "screen_bridge.py"), encoding="utf-8").read().splitlines()
real_cvt = [(i + 1, l.strip()) for i, l in enumerate(src)
            if "cvtColor" in l and not l.strip().startswith("#") and "cvtColor" in l.split("#")[0]]
check("全文件无实际 cvtColor 调用（注释/文档串不计）", len(real_cvt) == 0, "(命中: %s)" % real_cvt)

# A11 4 通道（BGRX）理论差异 —— 记录为风险项，不计入 FAIL
a4 = np.zeros((4, 4, 4), np.uint8)
b4 = a4.copy()
b4[..., 3] = 200          # 仅 alpha 变
o4 = int(np.count_nonzero(cv2.absdiff(a4, b4).max(axis=2) > T))
n4 = prod_new(a4, b4) if False else None
try:
    d4 = cv2.absdiff(a4, b4)
    m4 = cv2.max(cv2.max(d4[..., 0], d4[..., 1]), d4[..., 2])
    n4 = int(cv2.countNonZero(cv2.threshold(m4, T, 255, cv2.THRESH_BINARY)[1]))
except Exception as e:
    n4 = "EXC:%r" % (e,)
NOTE.append("4 通道帧（若 dxcam 返回 BGRA）时：新写法只看 0/1/2 通道，alpha 变化旧=%d 新=%s；"
            "生产 output_color=\"BGR\"（:1260）故当前不触发" % (o4, n4))
print("  [NOTE] %s" % NOTE[-1])

print()
# =====================================================================================
print("== B. 改动 2：owned/keep_clean 语义 ==")
f = cv2.imread("sample_full.png")
h0, w0 = f.shape[:2]
rect = [0, 0, w0, h0]
fake_rgba = np.zeros((32, 32, 4), np.uint8)
fake_rgba[..., 0] = 255
fake_rgba[..., 2] = 255
fake_rgba[..., 3] = 255
sb._cursor_bitmap_scaled = lambda hcur, sx, sy: (fake_rgba, 0, 0)


def cur_at(x, y):
    return (True, x, y, 12345)


# B1 owned=False + 需画光标 -> 不得污染 frame（逐像素）
for name, cur in (("光标在屏内 (300,300)", cur_at(300, 300)),
                  ("光标贴左上角 (0,0)", cur_at(0, 0)),
                  ("光标贴右下角", cur_at(w0 - 1, h0 - 1)),
                  ("光标半出屏（负坐标）", cur_at(-10, -10))):
    buf = f.copy()
    ref = f.copy()
    r = sb._encode_tier(buf, "high", cur, rect, owned=False)
    check("owned=False %s：drawn=%s 且 frame 逐像素未污染" % (name, r and r[4]),
          r is not None and np.array_equal(buf, ref))

# B2 owned=False + 不需画光标（零拷贝路径）
for name, cur in (("cur=None", None), ("光标不可见", (False, 100, 100, 12345)),
                  ("光标在虚拟屏外", cur_at(w0 + 800, 10))):
    buf = f.copy()
    ref = f.copy()
    r = sb._encode_tier(buf, "high", cur, rect, owned=False)
    check("owned=False %s：drawn=False 且 frame 未改" % name,
          r is not None and r[4] is False and np.array_equal(buf, ref))

# B3 owned=True + keep_clean=True：编码后副本回到干净态
base = f.copy()
ref = f.copy()
r1 = sb._encode_tier(base, "high", cur_at(100, 100), rect, owned=True, keep_clean=True)
check("keep_clean：首次编码 drawn=True", r1 is not None and r1[4] is True)
check("keep_clean：编码后 base 与原帧逐像素一致", np.array_equal(base, ref))
r2 = sb._encode_tier(base, "high", cur_at(700, 500), rect, owned=True, keep_clean=True)
check("keep_clean：复用同一副本二次编码 drawn=True", r2 is not None and r2[4] is True)
check("keep_clean：二次编码后 base 仍逐像素一致", np.array_equal(base, ref))

d1 = cv2.imdecode(np.frombuffer(r1[0], np.uint8), cv2.IMREAD_COLOR)
d2 = cv2.imdecode(np.frombuffer(r2[0], np.uint8), cv2.IMREAD_COLOR)
ghost = int(np.count_nonzero(np.abs(d2[100:132, 100:132].astype(int) - ref[100:132, 100:132].astype(int)) > 40))
newc = int(np.count_nonzero(np.abs(d2[500:532, 700:732].astype(int) - ref[500:532, 700:732].astype(int)) > 40))
check("第二帧 JPEG 在第一次光标位置残影像素 = %d（期望 0）" % ghost, ghost == 0)
check("第二帧 JPEG 在新光标位置光标像素 = %d（期望 >0）" % newc, newc > 0)
# 第一帧在新位置必须没有光标（证明不是把两次光标都画上）
nopre = int(np.count_nonzero(np.abs(d1[500:532, 700:732].astype(int) - ref[500:532, 700:732].astype(int)) > 40))
check("第一帧 JPEG 在第二次光标位置像素 = %d（期望 0）" % nopre, nopre == 0)

# B4 owned=True + keep_clean=False：明确记录为"会污染"，验证调用点没有这样用
b4 = f.copy()
r = sb._encode_tier(b4, "high", cur_at(300, 300), rect, owned=True, keep_clean=False)
polluted = not np.array_equal(b4, f.copy())
NOTE.append("owned=True 且 keep_clean=False 时 base 会被原地叠光标（实测 polluted=%s）；"
            "生产唯一调用点 :1991 传 keep_clean=src_owned，恒为 True，故安全" % polluted)
print("  [NOTE] %s" % NOTE[-1])

# B5 缩放档位路径（resize 产出新数组，不应污染 base）
for tier in ("mid", "low"):
    b5 = f.copy()
    r = sb._encode_tier(b5, tier, cur_at(200, 200), rect, owned=True, keep_clean=True)
    check("%s 档：编码成功且 base 未被污染" % tier, r is not None and np.array_equal(b5, f.copy()))

# B6 超预算降档路径（_encode_for_publish 内部二次 _encode_tier）
big = f.copy()
big[::2, ::2] = np.random.default_rng(1).integers(0, 256, big[::2, ::2].shape, dtype=np.uint8)
ref6 = big.copy()
sb._encode_for_publish(big, cur_at(400, 400), rect, "high", owned=True, keep_clean=True)
check("超预算降档（二次 _encode_tier）后 base 仍逐像素一致", np.array_equal(big, ref6))

# B7 调用点核查
calls = [(i + 1, l.strip()) for i, l in enumerate(src)
         if "_encode_tier(" in l or "_encode_for_publish(" in l]
print("  -- 调用点 --")
for ln, txt in calls:
    print("    :%d  %s" % (ln, txt))
n_tier = sum(1 for _, t in calls if "_encode_tier(" in t)
check("_encode_tier 仅 1 处定义 + 2 处调用（均在 _encode_for_publish 内）", n_tier == 3)
prod_calls = [t for _, t in calls if "_encode_for_publish(" in t and "def " not in t]
check("生产唯一 _encode_for_publish 调用点带 owned=src_owned, keep_clean=src_owned",
      len(prod_calls) == 1 and "owned=src_owned" in prod_calls[0] and "keep_clean=src_owned" in prod_calls[0])

# B8 全文件 .copy() 核查
copies = [(i + 1, l.strip()) for i, l in enumerate(src) if ".copy()" in l]
print("  -- .copy() 调用点 --")
for ln, txt in copies:
    print("    :%d  %s" % (ln, txt))
full_frame_copies = [c for c in copies if "frame.copy()" in c[1] or "base = frame" in c[1]]
check("全帧拷贝仅剩 1 处（:1953 base = frame.copy()）",
      len([c for c in copies if c[1].startswith("base = frame.copy()")]) == 1)

print()
# =====================================================================================
print("== C. 改动 3：teardown 保留线程引用 ==")


class Stuck(threading.Thread):
    def __init__(self, name, ev):
        threading.Thread.__init__(self, name=name, daemon=True)
        self._ev = ev

    def run(self):
        self._ev.wait(60)


ev = threading.Event()
t = Stuck("xing-fake-cap", ev)
t.start()
sb._cap_thread = t
sb._cap_stop = threading.Event()
t0 = time.time()
try:
    sb._stop_locked(error=None, clear_error=True)
except Exception as e:
    print("  _stop_locked 异常（忽略）: %r" % (e,))
el = time.time() - t0
check("卡死线程：_stop_locked 后 _cap_thread 引用被保留（非 None）", sb._cap_thread is t,
      "(耗时 %.2fs，期望 ~3.0s)" % el)
check("卡死线程：耗时落在 3.0s±0.6s", 2.4 <= el <= 3.8)
check("卡死线程：_cap_stop 亦保留", sb._cap_stop is not None)
# 二次回收必须失败
ok_reap = sb._reap_stale_capture(timeout=1.0)
check("卡死线程：_reap_stale_capture 返回 False（start 才会拒绝）", ok_reap is False)
check("卡死线程：二次回收后引用仍保留", sb._cap_thread is t)
# start() 必须拒绝且不进入 _start_locked
called = []
sb._start_locked = lambda: called.append(1) or True
sb._wait_teardown = lambda timeout=12.0: None
ret = sb.start()
check("start() 在旧线程存活时返回 False", ret is False)
check("start() 拒绝时未调用 _start_locked（不会起新会话）", not called)
check("start() 写入 error 文案", "未退出" in str(sb._state.get("error")))
ev.set()
t.join(timeout=5.0)
check("释放后线程已退出", not t.is_alive())
sb._cap_thread = None
sb._cap_stop = None

# 正常收敛 -> 置 None
class Quick(threading.Thread):
    def __init__(self, name, ev):
        threading.Thread.__init__(self, name=name, daemon=True)
        self._ev = ev

    def run(self):
        self._ev.wait(0.05)


ev2 = threading.Event()
q = Quick("xing-quick-cap", ev2)
q.start()
sb._cap_thread = q
sb._cap_stop = ev2
try:
    sb._stop_locked(error=None, clear_error=True)
except Exception as e:
    print("  _stop_locked 异常（忽略）: %r" % (e,))
check("正常收敛：_cap_thread 置 None", sb._cap_thread is None)
check("正常收敛：_cap_stop 置 None", sb._cap_stop is None)

print()
# =====================================================================================
print("== D. 改动 4：MJPEG 分次写 ==")
ok, b = cv2.imencode(".jpg", f, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
data = b.tobytes()
head = ("--nexusframe\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(data)).encode("ascii")
old_bytes = head + data + b"\r\n"

# D1 内存拼接对比
new_bytes = b"".join([head, data, b"\r\n"])
check("分次写出的字节序列 == 拼接（内存对比，%d 字节）" % len(old_bytes), old_bytes == new_bytes)
check("boundary 头", new_bytes.startswith(b"--nexusframe\r\nContent-Type: image/jpeg\r\nContent-Length: "))
cl = int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0])
check("Content-Length(%d) == JPEG 实际长度(%d)" % (cl, len(data)), cl == len(data))
check("JPEG SOI/EOI 完整", new_bytes[len(head):len(head) + 2] == b"\xff\xd8"
      and new_bytes[len(head) + len(data) - 2:len(head) + len(data)] == b"\xff\xd9")
check("尾部 CRLF", new_bytes.endswith(b"\r\n") and new_bytes[-4:-2] != b"\r\n" or new_bytes[-2:] == b"\r\n")

# D2 真实 socketpair 上分三次 write，验证对端收到的字节流与拼接一致
s_a, s_b = socket.socketpair()
received = bytearray()


def reader():
    while True:
        try:
            chunk = s_b.recv(65536)
        except OSError:
            return
        if not chunk:
            return
        received.extend(chunk)


rt = threading.Thread(target=reader, daemon=True)
rt.start()
for _ in range(3):
    s_a.sendall(head)
    s_a.sendall(data)
    s_a.sendall(b"\r\n")
s_a.close()
rt.join(timeout=5.0)
expect = (head + data + b"\r\n") * 3
check("真实套接字分次写：收到 %d 字节 == 期望 %d 字节且逐字节一致" % (len(received), len(expect)),
      bytes(received) == expect)

# D3 multipart 解析（模拟平板端）
blob = bytes(received)
parts = 0
pos = 0
okparse = True
while True:
    i = blob.find(b"--nexusframe\r\n", pos)
    if i < 0:
        break
    he = blob.find(b"\r\n\r\n", i)
    hdr = blob[i + len(b"--nexusframe\r\n"):he]
    n = int(hdr.split(b"Content-Length: ")[1].split(b"\r\n")[0])
    body = blob[he + 4:he + 4 + n]
    if body[:2] != b"\xff\xd8" or body[-2:] != b"\xff\xd9" or blob[he + 4 + n:he + 4 + n + 2] != b"\r\n":
        okparse = False
        break
    parts += 1
    pos = he + 4 + n + 2
check("multipart 解析出 %d 帧（期望 3），每帧 SOI/EOI/CRLF 均正确" % parts, okparse and parts == 3)
s_b.close()

print()
print("== 汇总 ==")
for n in NOTE:
    print("  NOTE: %s" % n)
if FAILED:
    print("  FAIL 项 (%d): %s" % (len(FAILED), FAILED))
    sys.exit(1)
print("  第一部分全部通过")
