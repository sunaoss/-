# -*- coding: utf-8 -*-
"""轻量基准：变化检测缩略图（160x100 INTER_AREA / INTER_LINEAR / 步进采样）的耗时与 CPU。
不碰 8765 生命周期。用法: python vdd/t_bench_small.py"""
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
frame = frame.copy()


def bench(label, fn, n=40):
    tw = time.time()
    tc = time.process_time()
    for _ in range(n):
        fn()
    print("  %-42s wall=%.2fms cpu=%.2fms" % (label, (time.time() - tw) * 1000.0 / n,
                                             (time.process_time() - tc) * 1000.0 / n))


bench("160x100 INTER_AREA (threads default)", lambda: cv2.resize(frame, (160, 100), interpolation=cv2.INTER_AREA))
bench("160x100 INTER_LINEAR (threads default)", lambda: cv2.resize(frame, (160, 100), interpolation=cv2.INTER_LINEAR))
bench("stride sample frame[::8, ::8]", lambda: frame[::8, ::8])
try:
    cv2.setNumThreads(1)
except Exception:
    pass
bench("160x100 INTER_AREA (threads=1)", lambda: cv2.resize(frame, (160, 100), interpolation=cv2.INTER_AREA))
bench("160x100 INTER_LINEAR (threads=1)", lambda: cv2.resize(frame, (160, 100), interpolation=cv2.INTER_LINEAR))
sb._close_cam(cam)
try:
    sb._release_factory()
except Exception:
    pass
print("== done")
sys.stdout.flush()
os._exit(0)
