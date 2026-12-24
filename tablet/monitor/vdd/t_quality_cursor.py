# -*- coding: utf-8 -*-
"""轻量自测（不碰 8765 生命周期：不 start/stop、不 ADD/REMOVE 虚拟屏、不压测）：
   在本进程用 dxcam 抓【主屏】输出，验证
   1) 光标叠加：GetCursorInfo/GetIconInfo/GetDIBits 取位图 + alpha 合成、热点对齐、
      光标不在 rect 内不画（用虚拟屏 rect 作为"另一块屏"验证主屏位置不画）、隐藏光标不画；
   2) 三档清晰度编码（high/mid/low）的帧字节、编码耗时、CPU 占用；
   3) 光标连续移动时按 TARGET_FPS 出帧的实际帧率。
   光标会被临时移动/隐藏，结束时恢复原位置与可见性。
   用法: python vdd/t_quality_cursor.py
"""
import ctypes
import os
import sys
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
u.ShowCursor.argtypes = [ctypes.c_int]
u.ShowCursor.restype = ctypes.c_int
import cv2  # noqa: E402
import numpy as np  # noqa: E402

# 与服务一致：screen_bridge 采集线程在首次导入 cv2 后调用 cv2.setNumThreads(1)
try:
    cv2.setNumThreads(1)
    print("cv2 threads -> 1 (与服务一致)")
except Exception as e:
    print("cv2.setNumThreads failed: %r" % (e,))

snap = sb._snapshot()
prim_dev = snap["primary_dev"]
pl, pt, pr_, pb = snap["primary_rect"]
rect = [int(pl), int(pt), int(pr_ - pl), int(pb - pt)]
print("primary dev=%s rect=%s" % (prim_dev, rect))

cam, di, oi, err = sb._open_camera(prim_dev, attempts=3)
if cam is None:
    print("camera open failed: %s" % err)
    sys.exit(1)
print("camera opened: device_idx=%d output_idx=%d" % (di, oi))


def grab():
    for _ in range(6):
        f = cam.grab(copy=False, new_frame_only=False)
        if f is not None:
            return f
        time.sleep(0.05)
    return None


frame0 = grab()
if frame0 is None:
    print("no frame from camera")
    sys.exit(1)
h0, w0 = frame0.shape[:2]
print("frame shape=%s dtype=%s (dxcam output_color=BGR)" % (frame0.shape, frame0.dtype))

orig = sb._cursor_info()
print("original cursor: %s" % (orig,))


def move(x, y):
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.08)
    return sb._cursor_info()


def try_draw(cur, rc):
    img = frame0.copy()
    drawn = sb._draw_cursor(img, cur, rc, w0, h0)
    d = np.abs(img.astype(np.int16) - frame0.astype(np.int16)).max(axis=2) > 0
    n = int(d.sum())
    bbox = None
    if n:
        ys, xs = np.nonzero(d)
        bbox = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
    return drawn, n, bbox, img


print("== 1) 光标叠加（rect=主屏）")
ok_all = True
for (fx, fy) in ((0.5, 0.5), (0.08, 0.10), (0.95, 0.92)):
    px = rect[0] + int(round(fx * rect[2]))
    py = rect[1] + int(round(fy * rect[3]))
    cur = move(px, py)
    bm = sb._cursor_bitmap(int(cur[3])) if cur else None
    drawn, n, bbox, img = try_draw(cur, rect)
    exp = None
    if bm is not None:
        rgba, hx, hy = bm
        x0 = (cur[1] - rect[0]) - hx
        y0 = (cur[2] - rect[1]) - hy
        exp = (x0, y0, x0 + rgba.shape[1], y0 + rgba.shape[0], rgba.shape[1], rgba.shape[0])
    print("  cursor->(%d,%d) info=%s | drawn=%s changed_px=%d bbox=%s expected(w,h)=%s alpha_nonzero=%s" % (
        px, py, cur, drawn, n, bbox,
        (exp[4], exp[5]) if exp else None,
        (int((bm[0][..., 3] > 0).sum()) if bm is not None else None)))
    if exp is not None and bbox is not None:
        inside = (bbox[0] >= max(0, exp[0]) and bbox[1] >= max(0, exp[1])
                  and bbox[2] <= exp[2] and bbox[3] <= exp[3])
        print("     hotspot 对齐: 期望位图框=%s 实际变化框在位图框内=%s" % ((exp[0], exp[1], exp[2], exp[3]), inside))
        ok_all = ok_all and inside
    if not drawn or n <= 0:
        ok_all = False
    if (fx, fy) == (0.5, 0.5) and cur is not None:
        cx, cy = cur[1] - rect[0], cur[2] - rect[1]
        x0 = max(0, min(w0 - 200, cx - 100))
        y0 = max(0, min(h0 - 200, cy - 100))
        cv2.imwrite(os.path.join(HERE, "cursor_crop_with.png"), img[y0:y0 + 200, x0:x0 + 200])
        cv2.imwrite(os.path.join(HERE, "cursor_crop_raw.png"), frame0[y0:y0 + 200, x0:x0 + 200])
        print("     saved vdd/cursor_crop_with.png / vdd/cursor_crop_raw.png (200x200 @ %d,%d)" % (x0, y0))

print("== 2) 光标在主屏、rect 取虚拟屏 -> 不画")
virt_rect = [1920, 0, 1920, 1200]
cur = move(rect[0] + rect[2] // 2, rect[1] + rect[3] // 2)
drawn, n, bbox, _ = try_draw(cur, virt_rect)
print("  cursor=%s virt_rect=%s | drawn=%s changed_px=%d (预期 drawn=False, changed_px=0)" % (cur, virt_rect, drawn, n))
ok_all = ok_all and (not drawn) and n == 0

print("== 3) 不可见光标 -> 不画（合成路径直接判定；系统级隐藏用 ShowCursor 在非前台线程不生效，故用 flags=0 的真实位图句柄验证）")
cur0 = sb._cursor_info()
if cur0:
    curh = (False, cur0[1], cur0[2], cur0[3])
    drawn, n, bbox, _ = try_draw(curh, rect)
    print("  visible=False: info=%s | drawn=%s changed_px=%d (预期 False/0)" % (curh, drawn, n))
    ok_all = ok_all and (not drawn) and n == 0
    u.ShowCursor(False)
    time.sleep(0.05)
    cur_sys = sb._cursor_info()
    u.ShowCursor(True)
    time.sleep(0.05)
    print("  ShowCursor(False) 后系统 flags: %s（未变则说明计数器为非前台线程/窗口所有，逻辑已由 visible=False 路径覆盖）" % (cur_sys,))
else:
    print("  GetCursorInfo 不可用，跳过")

print("== 4) 三档清晰度编码（同一帧，光标在主屏中心）")
cur = move(rect[0] + rect[2] // 2, rect[1] + rect[3] // 2)
frame = grab()
h0, w0 = frame.shape[:2]
res_tbl = {}
for tier in ("high", "mid", "low"):
    sb._set_quality_mode(tier)
    jpeg, fw, fh, fq, drawn = sb._encode_tier(frame, tier, cur, rect)
    sizes = []
    t_wall = time.time()
    t_cpu = time.process_time()
    n_run = 20
    for _ in range(n_run):
        r = sb._encode_tier(frame, tier, cur, rect)
        sizes.append(len(r[0]))
    wall = time.time() - t_wall
    cpu = time.process_time() - t_cpu
    avg = sum(sizes) / float(len(sizes))
    enc_ms = wall * 1000.0 / n_run
    cpu_ms = cpu * 1000.0 / n_run
    res_tbl[tier] = (fw, fh, fq, len(jpeg), avg, enc_ms, cpu_ms)
    print("  %-4s -> %dx%d q%d | first=%dKB avg=%.0fKB min=%dKB max=%dKB | enc_wall=%.1fms/帧 cpu=%.1fms/帧 (%.0f%% 单核, 20 次) | cursor_drawn=%s" % (
        tier, fw, fh, fq, len(jpeg) // 1024, avg / 1024.0, min(sizes) // 1024, max(sizes) // 1024,
        enc_ms, cpu_ms, cpu / wall * 100.0, drawn))
sb._set_quality_mode("high")

print("== 5) 光标连续移动时的出帧节奏（目标 %dfps）" % sb.TARGET_FPS)
t_wall = time.time()
t_cpu = time.process_time()
n_pub = 0
n_tick = 0
next_t = time.time()
while time.time() - t_wall < 2.0:
    fx = 0.2 + 0.6 * ((n_tick * 0.03) % 1.0)
    u.SetCursorPos(int(rect[0] + fx * rect[2]), int(rect[1] + 0.5 * rect[3]))
    cur = sb._cursor_info()
    f = cam.grab(copy=False, new_frame_only=False)
    if f is None:
        continue
    r = sb._encode_tier(f, "high", cur, rect)
    if r is not None:
        n_pub += 1
    n_tick += 1
    next_t += sb.TARGET_INTERVAL
    d = next_t - time.time()
    if d > 0:
        time.sleep(d)
wall = time.time() - t_wall
cpu = time.process_time() - t_cpu
print("  ticks=%d frames_encoded=%d in %.2fs -> %.1f fps | cpu=%.0f%% of one core (含抓帧+编码+光标)" % (
    n_tick, n_pub, wall, n_pub / wall, cpu / wall * 100.0))

# 恢复光标与相机
if orig:
    u.SetCursorPos(int(orig[1]), int(orig[2]))
sb._close_cam(cam)
try:
    sb._release_factory()
except Exception:
    pass
print("== 结果: %s | cursor restored -> %s" % ("PASS" if ok_all else "CHECK", sb._cursor_info()))
sys.stdout.flush()
os._exit(0)
