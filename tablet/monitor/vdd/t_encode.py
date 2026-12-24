# -*- coding: utf-8 -*-
"""离线编码对比：从 Parsec 虚拟屏抓一帧，比较不同 长边/JPEG 质量 的字节数，并保存样本。"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import cv2
import dxcam

import screen_bridge as sb

sb._ensure_dpi_aware()
dxcam.Singleton._instances.pop(dxcam.DXFactory, None)
fac = dxcam.DXFactory()
target = None
for i, outs in enumerate(fac.outputs):
    for j, o in enumerate(outs):
        if str(getattr(o, "devicename", "")).lower() == "\\\\.\\display15":
            target = (i, j)
print("outputs:", sb._outputs_summary(fac), "target:", target)
cam = fac.create(device_idx=target[0], output_idx=target[1], output_color="BGR")
frame = None
for _ in range(200):
    frame = cam.grab(copy=True, new_frame_only=False)
    if frame is not None:
        break
    time.sleep(0.05)
print("frame:", None if frame is None else frame.shape)
if frame is not None:
    h0, w0 = frame.shape[:2]
    for tw in (1600, 1440, 1280):
        th = int(round(h0 * tw / float(w0)))
        img = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA) if tw != w0 else frame
        for q in (70, 64, 60, 56, 52, 48):
            ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), q])
            print("%dx%d q%d -> %.1f KB" % (tw, th, q, len(buf) / 1024.0), flush=True)
            if (tw, q) in ((1600, 64), (1600, 56), (1440, 60), (1280, 60)):
                out = os.path.join(HERE, "sample_%dx%d_q%d.jpg" % (tw, th, q))
                with open(out, "wb") as f:
                    f.write(buf.tobytes())
    cv2.imwrite(os.path.join(HERE, "sample_full.png"), frame)
cam.release()
fac.clean_up()
