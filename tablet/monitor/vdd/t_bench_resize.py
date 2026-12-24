# -*- coding: utf-8 -*-
"""轻量基准：同一帧上比较不同缩放插值 / cv2 线程数 对 编码耗时与 CPU 的影响（不碰 8765 生命周期）。
用法: python vdd/t_bench_resize.py"""
import ctypes
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.dirname(HERE)
sys.path.insert(0, MON)
os.chdir(MON)
import screen_bridge as sb  # noqa: E402

sb._ensure_dpi_aware()
import cv2  # noqa: E402
import numpy as np  # noqa: E402

snap = sb._snapshot()
cam, di, oi, err = sb._open_camera(snap["primary_dev"], attempts=3)
if cam is None:
    print("camera open failed: %s" % err)
    sys.exit(1)
frame = None
for _ in range(8):
    frame = cam.grab(copy=False, new_frame_only=False)
    if frame is not None:
        break
    time.sleep(0.05)
if frame is None:
    print("no frame")
    sys.exit(1)
frame = frame.copy()
h0, w0 = frame.shape[:2]
print("frame %dx%d" % (w0, h0))


def bench(label, interp, threads, tw, th, q, n=15):
    try:
        cv2.setNumThreads(threads)
    except Exception as e:
        print("setNumThreads failed: %r" % (e,))
    twall = time.time()
    tcpu = time.process_time()
    size = 0
    for _ in range(n):
        img = frame if (tw, th) == (w0, h0) else cv2.resize(frame, (tw, th), interpolation=interp)
        if img is frame:
            img = frame.copy()
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        size = len(buf)
    wall = (time.time() - twall) * 1000.0 / n
    cpu = (time.process_time() - tcpu) * 1000.0 / n
    print("  %-34s wall=%.1fms cpu=%.1fms size=%dKB" % (label, wall, cpu, size // 1024))


print("== high（1:1，无缩放）")
bench("high q80 threads=default", cv2.INTER_AREA, -1, w0, h0, 80)
bench("high q80 threads=1", cv2.INTER_AREA, 1, w0, h0, 80)
print("== mid 1600x900")
bench("mid q72 INTER_AREA threads=default", cv2.INTER_AREA, -1, 1600, 900, 72)
bench("mid q72 INTER_AREA threads=1", cv2.INTER_AREA, 1, 1600, 900, 72)
bench("mid q72 INTER_LINEAR threads=default", cv2.INTER_LINEAR, -1, 1600, 900, 72)
bench("mid q72 INTER_LINEAR threads=1", cv2.INTER_LINEAR, 1, 1600, 900, 72)
print("== low 1280x720")
bench("low q60 INTER_AREA threads=default", cv2.INTER_AREA, -1, 1280, 720, 60)
bench("low q60 INTER_AREA threads=1", cv2.INTER_AREA, 1, 1280, 720, 60)
bench("low q60 INTER_LINEAR threads=default", cv2.INTER_LINEAR, -1, 1280, 720, 60)
bench("low q60 INTER_LINEAR threads=1", cv2.INTER_LINEAR, 1, 1280, 720, 60)

try:
    cv2.setNumThreads(-1)
except Exception:
    pass
sb._close_cam(cam)
try:
    sb._release_factory()
except Exception:
    pass
print("== bench done")
sys.stdout.flush()
os._exit(0)
