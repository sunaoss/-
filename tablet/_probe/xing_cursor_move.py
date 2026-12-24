# -*- coding: utf-8 -*-
"""刑部真机回归：连续移动光标 5 秒（在虚拟屏 rect 内），随后还原光标位置。"""
import ctypes
import math
import time

u32 = ctypes.windll.user32


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


orig = POINT()
u32.GetCursorPos(ctypes.byref(orig))
print("orig cursor = (%d, %d)" % (orig.x, orig.y), flush=True)

x0, y0, w, h = 1920, 0, 1920, 1200
t0 = time.time()
n = 0
try:
    while time.time() - t0 < 5.0:
        p = (time.time() - t0) / 5.0
        # 横向来回扫 + 纵向正弦，确保每 tick 光标位置都不同
        x = x0 + int((0.5 + 0.45 * math.sin(2 * math.pi * (p * 4 - 0.25))) * w)
        y = y0 + int((0.5 + 0.42 * math.sin(2 * math.pi * (p * 3))) * h)
        u32.SetCursorPos(x, y)
        n += 1
        time.sleep(0.008)
finally:
    u32.SetCursorPos(orig.x, orig.y)
print("moved %d steps in %.2fs; restored to (%d, %d)" % (n, time.time() - t0, orig.x, orig.y), flush=True)
