# -*- coding: utf-8 -*-
"""锦衣卫只读探测 5：量化 dxcam 真实抓帧开销（new_frame_only=True，与生产一致）。

严格约束：只读、只计时、像素全部丢弃不落盘、不碰虚拟屏、不碰 8765、不改任何配置。
"""
import time

import cv2
import dxcam
import numpy as np

cv2.setNumThreads(1)
dxcam.Singleton._instances.pop(dxcam.DXFactory, None)
fac = dxcam.DXFactory()
cam = fac.create(device_idx=0, output_idx=0, output_color="BGR")
if cam is None:
    print("camera create failed")
    raise SystemExit(1)

print("== 用 new_frame_only=True 抓真实新帧，统计单次 grab 耗时分布 ==")
got = 0
times = []
none_times = []
t_end = time.time() + 6.0
while time.time() < t_end and got < 40:
    t0 = time.perf_counter()
    f = cam.grab(copy=False, new_frame_only=True)
    dt = (time.perf_counter() - t0) * 1000.0
    if f is not None:
        got += 1
        times.append(dt)
    else:
        none_times.append(dt)
    time.sleep(0.02)

if times:
    times_sorted = sorted(times)
    print("  抓到新帧 %d 次" % got)
    print("  grab 耗时: min=%.2f  median=%.2f  mean=%.2f  max=%.2f ms"
          % (times_sorted[0], times_sorted[len(times_sorted) // 2],
             sum(times) / len(times), times_sorted[-1]))
else:
    print("  6s 内桌面无新帧（静态桌面），无法测真实 grab 耗时")
print("  返回 None（无新帧）%d 次，耗时 mean=%.2f ms"
      % (len(none_times), (sum(none_times) / len(none_times)) if none_times else 0.0))

print()
print("== 强制走完整抓帧路径（new_frame_only=False 但绕过缓存）==")
# _grab 内部：_acquire_new_frame(wait_for_frame=False) 失败则走缓存。
# 直接测 _copy_region_to_stage + map + process 的组合成本
try:
    t0 = time.perf_counter()
    n = 0
    for _ in range(30):
        if cam._acquire_new_frame(wait_for_frame=False):
            n += 1
            cam._release_frame_if_late_release()
    print("  _acquire_new_frame 成功 %d/30" % n)
except Exception as e:
    print("  内部接口不可用: %r" % (e,))

print()
print("== 关键结论验证：copy=False 返回内部缓冲（复用） ==")
a = cam.grab(copy=False, new_frame_only=False)
b = cam.grab(copy=False, new_frame_only=False)
print("  同对象=%s  同内存=%s"
      % (a is b, a.__array_interface__["data"][0] == b.__array_interface__["data"][0]))
print("  owndata=%s  writeable=%s" % (a.flags["OWNDATA"], a.flags["WRITEABLE"]))

print()
print("== 复制成本对比（1920x1080x3 = 6.2MB）==")
f = a
for label, fn in (("f.copy()", lambda: f.copy()),
                  ("np.copy(f)", lambda: np.copy(f)),
                  ("f[::4,::4] 视图(零拷贝)", lambda: f[::4, ::4]),
                  ("np.ascontiguousarray(f[::4,::4])", lambda: np.ascontiguousarray(f[::4, ::4]))):
    fn()
    t = time.perf_counter()
    for _ in range(60):
        fn()
    print("  %-40s %6.2f ms" % (label, (time.perf_counter() - t) * 1000.0 / 60))

cam.release()
fac.clean_up()
print("== done ==")
