# -*- coding: utf-8 -*-
"""测 dxcam 在静态虚拟屏上的 grab 耗时与行为（不 ADD/REMOVE，仅读当前已存在的虚拟输出）。"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import dxcam  # noqa: E402

dxcam.Singleton._instances.pop(dxcam.DXFactory, None)
fac = dxcam.DXFactory()
di = oi = -1
for i, outs in enumerate(fac.outputs):
    for j, o in enumerate(outs):
        print("output", i, j, o.devicename, o.resolution, fac.output_metadata.get(o.devicename)[:2])
        if "parsec" in str(fac.output_metadata.get(o.devicename)[0]).lower():
            di, oi = i, j
print("pick", di, oi)
cam = fac.create(device_idx=di, output_idx=oi, output_color="BGR")
for mode in ("new_frame_only=True", "new_frame_only=False"):
    print("=== mode", mode, "cam.is_capturing", cam.is_capturing)
    t0 = time.perf_counter()
    got = 0
    for k in range(20):
        a = time.perf_counter()
        if "True" in mode:
            f = cam.grab(copy=False, new_frame_only=True)
        else:
            f = cam.grab(copy=False, new_frame_only=False)
        b = time.perf_counter()
        if f is not None:
            got += 1
        print("  call %2d dt=%.1fms frame=%s ticks=%s latest_frame_time=%s" % (
            k, (b - a) * 1000, None if f is None else f.shape, cam.latest_frame_ticks, cam.latest_frame_time))
        time.sleep(0.02)
    print("  total %.2fs got %d" % (time.perf_counter() - t0, got))
cam.release()
fac.clean_up()
