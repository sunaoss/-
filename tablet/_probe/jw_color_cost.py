# -*- coding: utf-8 -*-
"""锦衣卫只读探测 6：dxcam 输出格式对采集开销的影响（关键：BGRA 可省 cvtColor）。

严格约束：只读、只计时、像素全部丢弃不落盘、不碰虚拟屏、不碰 8765、不改任何配置。
"""
import time

import cv2
import dxcam

cv2.setNumThreads(1)
dxcam.Singleton._instances.pop(dxcam.DXFactory, None)
fac = dxcam.DXFactory()


def measure(color, n=30):
    cam = fac.create(device_idx=0, output_idx=0, output_color=color)
    if cam is None:
        print("  %-6s camera create failed" % color)
        return None
    # 预热
    for _ in range(5):
        cam.grab(copy=False, new_frame_only=False)
    times = []
    shape = None
    t_end = time.time() + 5.0
    while time.time() < t_end and len(times) < n:
        t0 = time.perf_counter()
        f = cam.grab(copy=False, new_frame_only=True)
        dt = (time.perf_counter() - t0) * 1000.0
        if f is not None:
            times.append(dt)
            shape = f.shape
        time.sleep(0.015)
    cam.release()
    if not times:
        print("  %-6s 无新帧" % color)
        return None
    s = sorted(times)
    print("  %-6s n=%2d  median=%6.2f  mean=%6.2f  max=%6.2f ms   shape=%s"
          % (color, len(times), s[len(s) // 2], sum(times) / len(times), s[-1], shape))
    return sum(times) / len(times)


print("== dxcam 不同 output_color 的真实抓帧耗时（主屏 1920x1080，仅计时）==")
r = {}
for c in ("BGR", "BGRA", "RGB", "RGBA", "GRAY"):
    try:
        r[c] = measure(c)
    except Exception as e:
        print("  %-6s ERR %r" % (c, e))

print()
print("== 单项对照（1920x1200 合成帧）==")
import numpy as np
bgra = np.random.randint(0, 255, (1200, 1920, 4), dtype=np.uint8)
for label, fn in (
    ("cv2.cvtColor BGRA2BGR", lambda: cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)),
    ("cv2.cvtColor BGRA2RGB", lambda: cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGB)),
    ("cv2.cvtColor BGRA2GRAY", lambda: cv2.cvtColor(bgra, cv2.COLOR_BGRA2GRAY)),
    ("bgra.copy()", lambda: bgra.copy()),
):
    fn()
    t = time.perf_counter()
    for _ in range(30):
        fn()
    print("  %-34s %6.2f ms" % (label, (time.perf_counter() - t) * 1000.0 / 30))

print()
print("== 判定 ==")
if r.get("BGR") and r.get("BGRA"):
    print("  BGR  mean=%.2f ms  vs  BGRA mean=%.2f ms  差=%.2f ms"
          % (r["BGR"], r["BGRA"], r["BGR"] - r["BGRA"]))
    print("  => 若 BGRA 显著更快，说明 dxcam 的 BGR 路径含 cvtColor，可考虑改用 BGRA 直出")

fac.clean_up()
print("== done ==")
