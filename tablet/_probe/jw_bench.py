# -*- coding: utf-8 -*-
"""锦衣卫独立复测：分解 _capture_loop 每 tick 的隐性开销（离线，不碰 8765 生命周期）。"""
import os
import sys
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(os.path.join(os.path.dirname(HERE), "monitor", "vdd"))
cv2.setNumThreads(1)

f = cv2.imread("sample_full.png")
f2 = f.copy()
f2[100:400, 100:900] = 255
h0, w0 = f.shape[:2]
print("frame %dx%d  cv2=%s" % (w0, h0, cv2.__version__))


def t(label, fn, n=60):
    fn()
    s = time.perf_counter()
    for _ in range(n):
        fn()
    print("  %-46s %6.2f ms" % (label, (time.perf_counter() - s) * 1000.0 / n))


s1 = np.ascontiguousarray(f[::4, ::4])
s2 = np.ascontiguousarray(f2[::4, ::4])


def cd_max():
    d = cv2.absdiff(s1, s2).max(axis=2)
    return int(np.count_nonzero(d > 10))


def cd_gray():
    d = cv2.cvtColor(cv2.absdiff(s1, s2), cv2.COLOR_BGR2GRAY)
    return int(cv2.countNonZero(cv2.threshold(d, 10, 255, cv2.THRESH_BINARY)[1]))


def enc_nocopy():
    ok, b = cv2.imencode(".jpg", f, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    return len(b)


def enc_copy():
    img = f.copy()
    ok, b = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    return len(b)


def full_tick():
    lf = f.copy()                                   # _capture_loop: last_frame = frame.copy()
    sm = np.ascontiguousarray(f[::4, ::4])          # 变化检测采样
    d = cv2.absdiff(sm, s2).max(axis=2)
    int(np.count_nonzero(d > 10))
    img = lf.copy()                                 # _encode_tier 1:1 分支再拷一次
    ok, b = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    return len(b)


print("== 单项 ==")
t("frame.copy() 1920x1200x3", lambda: f.copy())
t("np.ascontiguousarray(f[::4,::4])", lambda: np.ascontiguousarray(f[::4, ::4]))
t("changedet absdiff+max(axis=2)+count", cd_max)
t("changedet absdiff+cvtColor+threshold", cd_gray)
t("imencode q80 1920x1200 (no copy)", enc_nocopy, 30)
t("copy + imencode q80 1920x1200", enc_copy, 30)
print("== 档位 ==")
for name, (tw, th), q in (("high", (1920, 1200), 80), ("mid", (1600, 1000), 72), ("low", (1280, 800), 60)):
    img = f if (tw, th) == (w0, h0) else cv2.resize(f, (tw, th), interpolation=cv2.INTER_LINEAR)

    def e(img=img, q=q):
        ok, b = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        return len(b)
    n = e()
    t("%s %dx%d q%d (no copy) size=%dKB" % (name, tw, th, q, n // 1024), e, 30)
print("== 组合 ==")
t("FULL per-tick chain (2 copies+cd+enc)", full_tick, 30)
print("== done ==")
