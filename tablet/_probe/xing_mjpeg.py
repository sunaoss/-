# -*- coding: utf-8 -*-
"""刑部独立验收（第四部分）：用真实 _serve_mjpeg 推帧，按 multipart 解析。

不修改生产代码；不连 8765 服务；用 socketpair + 假 handler 直接驱动生产函数。
"""
import os
import socket
import sys
import threading
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.join(os.path.dirname(HERE), "monitor")
sys.path.insert(0, MON)
os.chdir(os.path.join(MON, "vdd"))
cv2.setNumThreads(1)

import screen_bridge as sb          # noqa: E402

FAILED = []


def check(name, cond, extra=""):
    print("  [%s] %s %s" % ("PASS" if cond else "FAIL", name, extra))
    if not cond:
        FAILED.append(name)


f = cv2.imread("sample_full.png")
frames = []
for i, q in enumerate((80, 72, 60)):
    img = f.copy()
    img[0:40, 0:40] = (i * 60) % 255
    ok, b = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    frames.append(b.tobytes())

s_a, s_b = socket.socketpair()
recv = bytearray()
stop_reader = threading.Event()


def reader():
    s_b.settimeout(0.5)
    while not stop_reader.is_set():
        try:
            chunk = s_b.recv(65536)
        except socket.timeout:
            continue
        except OSError:
            return
        if not chunk:
            return
        recv.extend(chunk)


rt = threading.Thread(target=reader, daemon=True)
rt.start()

hdrs = []


class FakeHandler(object):
    def __init__(self, conn):
        self.connection = conn
        self.wfile = conn.makefile("wb", buffering=0)
        self.close_connection = False
        self.responses = []

    def send_response(self, code):
        self.responses.append(code)

    def send_header(self, k, v):
        hdrs.append((k, v))

    def end_headers(self):
        pass


sb._is_active = lambda: True
sb._status_view = lambda: {"active": True, "error": None}
with sb._frame_cond:
    sb._frame["viewers"] = 0
    sb._frame["seq"] = 0
    sb._frame["jpeg"] = None
    sb._frame["ts"] = 0.0
    sb._frame["stream_gen"] = 7

h = FakeHandler(s_a)
done = threading.Event()


def serve():
    sb._serve_mjpeg(h)
    done.set()


st = threading.Thread(target=serve, name="xing-mjpeg", daemon=True)
st.start()

# 等 viewer 注册
t0 = time.time()
while int(sb._frame["viewers"]) < 1 and time.time() - t0 < 5:
    time.sleep(0.01)
check("真实 _serve_mjpeg 注册 viewer（viewers=%d）" % int(sb._frame["viewers"]),
      int(sb._frame["viewers"]) == 1)

# 推 3 帧
for i, data in enumerate(frames):
    with sb._frame_cond:
        sb._frame["jpeg"] = data
        sb._frame["seq"] = i + 1
        sb._frame["ts"] = time.time()
        sb._frame_cond.notify_all()
    time.sleep(0.4)

# 结束流：bump stream_gen 让 _serve_mjpeg 跳出循环
with sb._frame_cond:
    sb._frame["stream_gen"] = 8
    sb._frame_cond.notify_all()
done.wait(timeout=10.0)
check("_serve_mjpeg 正常退出", done.is_set())
time.sleep(0.6)
stop_reader.set()
rt.join(timeout=3.0)

blob = bytes(recv)
print("  收到字节 %d" % len(blob))

# 期望：生产 head 格式 + data + CRLF，逐帧
expect = b""
for data in frames:
    head = ("--nexusframe\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
            % len(data)).encode("ascii")
    expect += head + data + b"\r\n"
check("真实 _serve_mjpeg 分次写出的字节流与拼接写法逐字节一致（%d 字节）" % len(expect),
      blob == expect)
check("HTTP 响应码 200", h.responses and h.responses[0] == 200)
hd = dict(hdrs)
check("Content-Type 头未变", hd.get("Content-Type") == "multipart/x-mixed-replace; boundary=nexusframe")
check("Cache-Control / Pragma / Connection 头未变",
      hd.get("Cache-Control") == "no-store, max-age=0" and hd.get("Pragma") == "no-cache"
      and hd.get("Connection") == "close")
check("finally 里 viewer 计数已归还（viewers=%d）" % int(sb._frame["viewers"]),
      int(sb._frame["viewers"]) == 0)

# multipart 解析（平板端口径）
pos = 0
parts = []
okparse = True
while True:
    i = blob.find(b"--nexusframe\r\n", pos)
    if i < 0:
        break
    he = blob.find(b"\r\n\r\n", i)
    hdr = blob[i + len(b"--nexusframe\r\n"):he]
    try:
        n = int(hdr.split(b"Content-Length: ")[1].split(b"\r\n")[0])
    except Exception:
        okparse = False
        break
    body = blob[he + 4:he + 4 + n]
    tail = blob[he + 4 + n:he + 4 + n + 2]
    if body[:2] != b"\xff\xd8" or body[-2:] != b"\xff\xd9" or tail != b"\r\n":
        okparse = False
        break
    img = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR)
    if img is None or img.shape[:2] != f.shape[:2]:
        okparse = False
        break
    parts.append((n, img.shape))
    pos = he + 4 + n + 2
check("multipart 解析出 %d 帧（期望 3），每帧可解码且尺寸正确" % len(parts),
      okparse and len(parts) == 3)
print("  解析结果: %s" % parts)

s_a.close()
s_b.close()
print()
print("== 汇总 ==")
if FAILED:
    print("  FAIL 项 (%d): %s" % (len(FAILED), FAILED))
    sys.exit(1)
print("  第四部分全部通过")
