# -*- coding: utf-8 -*-
"""锦衣卫只读探测 4：量化 dxcam 采集路径的真实开销（验证皇帝第五节"已做 CPU 回读"）。

严格约束：
- 只读；不 ADD/REMOVE 虚拟屏；不改任何系统/平板配置；不碰 8765 生命周期。
- 只做计时，**像素全部丢弃，绝不落盘、绝不外发**。
- 独立进程，不影响正在运行的服务（dxcam Singleton 只在本进程内 pop）。
"""
import os
import sys
import time

import cv2
import numpy as np
import dxcam

cv2.setNumThreads(1)

dxcam.Singleton._instances.pop(dxcam.DXFactory, None)
fac = dxcam.DXFactory()
print("outputs:", fac.outputs)
di, oi = 0, 0
cam = fac.create(device_idx=di, output_idx=oi, output_color="BGR")
if cam is None:
    print("camera create failed")
    sys.exit(1)

# 预热
for _ in range(10):
    cam.grab(copy=False, new_frame_only=False)
print("frame shape:", None if cam.grab(copy=False, new_frame_only=False) is None else "ok")


def bench(label, fn, n=60):
    fn()
    t = time.perf_counter()
    for _ in range(n):
        fn()
    print("  %-52s %6.2f ms" % (label, (time.perf_counter() - t) * 1000.0 / n))


print("== 采集路径各环节（主屏 1920x1080，仅计时） ==")
bench("grab(copy=False, new_frame_only=False)", lambda: cam.grab(copy=False, new_frame_only=False))
bench("grab(copy=True,  new_frame_only=False)", lambda: cam.grab(copy=True, new_frame_only=False))

f = cam.grab(copy=False, new_frame_only=False)
if f is not None:
    print("  frame shape:", f.shape, "dtype:", f.dtype, "owndata:", f.flags["OWNDATA"],
          "c_contig:", f.flags["C_CONTIGUOUS"])
    bench("frame.copy()  (模拟 :1872 last_frame)", lambda: f.copy())
    bench("np.ascontiguousarray(f[::4,::4])", lambda: np.ascontiguousarray(f[::4, ::4]))

print()
print("== 关键判定：copy=False 返回的是否为 dxcam 内部可复用缓冲 ==")
a = cam.grab(copy=False, new_frame_only=False)
b = cam.grab(copy=False, new_frame_only=False)
if a is not None and b is not None:
    same_obj = a is b
    same_mem = a.__array_interface__["data"][0] == b.__array_interface__["data"][0]
    print("  两次 grab(copy=False) 返回同一对象? %s" % same_obj)
    print("  两次返回同一内存地址?              %s" % same_mem)
    print("  => 若为 True，则 screen_bridge.py:1872 的 frame.copy() 是必需的（防缓冲被下一次 grab 覆写）")
    # 验证覆写
    if same_mem:
        a_snapshot = a.copy()
        c = cam.grab(copy=False, new_frame_only=False)
        print("  第三次 grab 后，a 的内容是否被改写? %s"
              % ("是（证实必须 copy）" if not np.array_equal(a_snapshot, a) else "否"))

cam.release()
fac.clean_up()
print("== done ==")
