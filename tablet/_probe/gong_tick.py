# -*- coding: utf-8 -*-
"""工部：改动前/改动后单 tick 耗时对比（真实帧、真实 _encode_for_publish）。

改动前链路 = 旧变化检测 + 采集循环拷贝 1 次 + _encode_tier 内再拷 1 次
改动后链路 = 新变化检测 + 采集循环拷贝 1 次 + _encode_tier 零拷贝（keep_clean）
"""
import os
import sys
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.join(os.path.dirname(HERE), "monitor")
sys.path.insert(0, MON)
os.chdir(os.path.join(MON, "vdd"))
cv2.setNumThreads(1)

import screen_bridge as sb          # noqa: E402

f = cv2.imread("sample_full.png")
h0, w0 = f.shape[:2]
f2 = f.copy()
f2[100:400, 100:900] = 255

fake_rgba = np.zeros((32, 32, 4), np.uint8)
fake_rgba[..., 0] = 255
fake_rgba[..., 2] = 255
fake_rgba[..., 3] = 255
sb._cursor_bitmap_scaled = lambda hcur, sx, sy: (fake_rgba, 0, 0)
rect = [0, 0, w0, h0]
cur = (True, 800, 600, 12345)

STEP, DIFF, PIX = sb.CHANGE_STEP, sb.CHANGE_DIFF, sb.CHANGE_PIXELS
s_prev = np.ascontiguousarray(f[::STEP, ::STEP])


def cd_old(s1, s2):
    d = cv2.absdiff(s1, s2).max(axis=2)
    return int(np.count_nonzero(d > DIFF))


def cd_new(s1, s2):
    d = cv2.absdiff(s1, s2)
    m = cv2.max(cv2.max(d[..., 0], d[..., 1]), d[..., 2])
    return int(cv2.countNonZero(cv2.threshold(m, DIFF, 255, cv2.THRESH_BINARY)[1]))


def tick_old():
    last_frame = f.copy()                                   # :1872 原写法
    small = np.ascontiguousarray(f[::STEP, ::STEP])
    cd_old(small, s_prev)
    # 旧 _encode_tier：1:1 分支再拷一次再叠光标
    img = last_frame.copy()
    sb._draw_cursor(img, cur, rect, w0, h0)
    ok, b = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    return len(b)


def tick_new():
    base = f.copy()                                         # 唯一一次全帧拷贝
    small = np.ascontiguousarray(f[::STEP, ::STEP])
    cd_new(small, s_prev)
    r = sb._encode_for_publish(base, cur, rect, "high", owned=True, keep_clean=True)
    return len(r[0])


def bench(fn, n=40):
    fn()
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t) * 1000.0)
    ts.sort()
    return ts[len(ts) // 2], sum(ts) / len(ts), ts[int(len(ts) * 0.9)]


print("frame %dx%d  tier=high q80" % (w0, h0))
print("JPEG size: old=%dKB new=%dKB" % (tick_old() // 1024, tick_new() // 1024))
mo, ao, po = bench(tick_old)
mn, an, pn = bench(tick_new)
print()
print("  %-14s %8s %8s %8s" % ("", "median", "mean", "p90"))
print("  %-14s %7.2fms %7.2fms %7.2fms" % ("改动前 tick", mo, ao, po))
print("  %-14s %7.2fms %7.2fms %7.2fms" % ("改动后 tick", mn, an, pn))
print("  %-14s %7.2fms %7.2fms %7.2fms" % ("节省", mo - mn, ao - an, po - pn))
print()
print("  分项（median）：")
for label, fn in (("变化检测 旧", lambda: cd_old(s_prev, np.ascontiguousarray(f2[::STEP, ::STEP]))),
                  ("变化检测 新", lambda: cd_new(s_prev, np.ascontiguousarray(f2[::STEP, ::STEP]))),
                  ("frame.copy()", lambda: f.copy())):
    m, a, p = bench(fn, 60)
    print("    %-14s %7.3f ms" % (label, m))
print()
print("  目标 tick 预算 TARGET_INTERVAL = %.1f ms" % (sb.TARGET_INTERVAL * 1000.0))
print("== done ==")
