# -*- coding: utf-8 -*-
"""中书省只读探测：dxcam CPU 回读开销分解（在主屏 output_idx=0 上测，代码路径与虚拟屏完全相同）。

约束：只读。不改项目代码、不碰 8765、不 ADD/REMOVE 虚拟屏、不写注册表/系统设置。
只在本进程内建 D3D11 设备 + Desktop Duplication 抓主屏，测完立即释放。
说明：此刻虚拟屏未激活（dxcam 仅 1 个 output），故在主屏上测；grab 的 staging+Map+cvtColor
      路径与输出无关，耗时量级可直接迁移到虚拟屏（1920x1200 略大于 1920x1080）。
"""
import statistics
import time

import numpy as np
import dxcam


def bench(fn, n=80):
    xs = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        xs.append((time.perf_counter() - t0) * 1000)
    xs.sort()
    return "med=%.2f p90=%.2f max=%.2f" % (statistics.median(xs), xs[int(n * 0.9)], xs[-1])


fac = dxcam.DXFactory()
print("devices:", [d.desc.Description for d in fac.devices])
print("outputs:", fac.outputs)
cam = fac.create(output_idx=0, device_idx=0)
print("camera region:", cam.region)

for _ in range(10):
    cam.grab(copy=False, new_frame_only=False)

print("grab(copy=False, new_frame_only=False) :", bench(lambda: cam.grab(copy=False, new_frame_only=False)))
print("grab(copy=False, new_frame_only=True)  :", bench(lambda: cam.grab(copy=False, new_frame_only=True)))
print("grab(copy=True,  new_frame_only=False) :", bench(lambda: cam.grab(copy=True, new_frame_only=False)))

f0 = cam.grab(copy=False, new_frame_only=False)
f1 = cam.grab(copy=False, new_frame_only=False)
print("copy=False 两次是否同一内存: %s (base=%s / %s)" % (
    f0.__array_interface__["data"][0] == f1.__array_interface__["data"][0],
    hex(f0.__array_interface__["data"][0]), hex(f1.__array_interface__["data"][0])))
print("frame shape=%s dtype=%s nbytes=%.1fMB" % (f0.shape, f0.dtype, f0.nbytes / 1048576.0))

print("np.ascontiguousarray(frame)  [一次全帧拷贝]:", bench(lambda: np.ascontiguousarray(f0)))
print("frame.copy()                            :", bench(lambda: f0.copy()))

try:
    cam.release()
except Exception:
    pass
try:
    fac.clean_up()
except Exception as e:
    print("clean_up:", e)
print("== done ==")
