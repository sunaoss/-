# -*- coding: utf-8 -*-
"""工部：改动 4 的真 HTTP 验证。起一个临时端口（非 8765），用真实 _serve_mjpeg 推 3 帧，
再用 socket 拉下来按 multipart 解析，确认 boundary / 头 / JPEG 完整。

注意：全程 monkeypatch 掉 _is_active/_status_view，绝不调用 start()，绝不碰 VDD 驱动与 8765 服务。
"""
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.join(os.path.dirname(HERE), "monitor")
sys.path.insert(0, MON)
os.chdir(os.path.join(MON, "vdd"))
cv2.setNumThreads(1)

import screen_bridge as sb          # noqa: E402

f = cv2.imread("sample_full.png")
ok, b = cv2.imencode(".jpg", f, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
JPEG = b.tobytes()

# 假活：绕过 start()，不碰驱动
sb._is_active = lambda: True
sb._status_view = lambda: {"active": True, "error": None}

N = 3


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        pass

    def do_GET(self):
        if self.path != "/screen.mjpg":
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        sb._serve_mjpeg(self)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
print("临时端口 %d（非 8765）" % port)


def feeder():
    time.sleep(0.3)
    for i in range(N):
        sb._publish(JPEG, time.time())
        time.sleep(0.15)


threading.Thread(target=feeder, daemon=True).start()

cli = socket.create_connection(("127.0.0.1", port), timeout=5.0)
cli.sendall(b"GET /screen.mjpg HTTP/1.1\r\nHost: x\r\n\r\n")
cli.settimeout(5.0)
buf = b""
deadline = time.time() + 8.0
while time.time() < deadline:
    try:
        chunk = cli.recv(1 << 20)
    except socket.timeout:
        break
    if not chunk:
        break
    buf += chunk
    if buf.count(b"--nexusframe\r\n") >= N + 1:
        break
cli.close()
srv.shutdown()

print("收到 %d 字节" % len(buf))
head_end = buf.find(b"\r\n\r\n")
hdr = buf[:head_end].decode("latin1")
body = buf[head_end + 4:]
print("--- HTTP 响应头 ---")
print(hdr)
ok_all = True


def chk(name, cond, extra=""):
    global ok_all
    print("  [%s] %s %s" % ("PASS" if cond else "FAIL", name, extra))
    ok_all = ok_all and cond


chk("Content-Type 为 multipart/x-mixed-replace; boundary=nexusframe",
    "multipart/x-mixed-replace; boundary=nexusframe" in hdr)
chk("状态行 200", hdr.startswith("HTTP/1.1 200"))

# 按 boundary 解析
parts = body.split(b"--nexusframe\r\n")
frames = []
for p in parts[1:]:
    he = p.find(b"\r\n\r\n")
    if he < 0:
        continue
    h = p[:he].decode("latin1")
    rest = p[he + 4:]
    cl = None
    for line in h.split("\r\n"):
        if line.lower().startswith("content-length:"):
            cl = int(line.split(":", 1)[1].strip())
    if cl is None or len(rest) < cl:
        continue
    jpg = rest[:cl]
    tail = rest[cl:cl + 2]
    frames.append((h, jpg, tail))

chk("解析出 %d 帧" % N, len(frames) == N, "(实际 %d)" % len(frames))
for i, (h, jpg, tail) in enumerate(frames):
    chk("帧%d 头含 Content-Type: image/jpeg" % i, "Content-Type: image/jpeg" in h)
    chk("帧%d JPEG SOI/EOI 完整" % i, jpg[:2] == b"\xff\xd8" and jpg[-2:] == b"\xff\xd9")
    chk("帧%d 尾部为 CRLF" % i, tail == b"\r\n")
    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
    chk("帧%d 可解码且尺寸 %dx%d" % (i, f.shape[1], f.shape[0]),
        img is not None and img.shape[:2] == f.shape[:2])

print()
print("汇总: %s" % ("全部通过" if ok_all else "存在 FAIL"))
sys.exit(0 if ok_all else 1)
