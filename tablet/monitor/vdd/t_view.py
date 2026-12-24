# -*- coding: utf-8 -*-
"""读取 /screen.mjpg 的测试客户端：统计收帧数、帧率、帧大小、到达间隔。
用法: python t_view.py [seconds] [port]
"""
import socket
import sys
import time

secs = float(sys.argv[1]) if len(sys.argv) > 1 else 6.0
port = int(sys.argv[2]) if len(sys.argv) > 2 else 8765

s = socket.create_connection(("127.0.0.1", port), timeout=10)
s.sendall(b"GET /screen.mjpg HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
s.settimeout(max(5.0, secs + 5))
buf = b""
hdr_done = False
cur_len = None
cur_size = 0
times = []
sizes = []
t0 = time.time()
status_line = ""
try:
    while time.time() - t0 < secs:
        try:
            chunk = s.recv(262144)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
        if not hdr_done:
            if b"\r\n\r\n" not in buf:
                continue
            head, buf = buf.split(b"\r\n\r\n", 1)
            status_line = head.split(b"\r\n")[0].decode("latin1", "replace")
            if " 200 " not in status_line + " ":
                rest = buf[:400].decode("utf-8", "replace")
                print("STATUS:", status_line, "|", rest)
                sys.exit(0)
            hdr_done = True
        while True:
            if cur_len is None:
                if b"\r\n\r\n" not in buf:
                    break
                phead, buf = buf.split(b"\r\n\r\n", 1)
                cl = [l for l in phead.split(b"\r\n") if l.lower().startswith(b"content-length:")]
                if not cl:
                    print("BAD PART HEADER:", phead[:120])
                    break
                cur_len = int(cl[0].split(b":", 1)[1].strip())
                cur_size = cur_len
            if len(buf) < cur_len + 2:
                break
            buf = buf[cur_len + 2:]
            cur_len = None
            times.append(time.time() - t0)
            sizes.append(cur_size)
finally:
    try:
        s.close()
    except Exception:
        pass

n = len(times)
if n == 0:
    print("frames=0 status=%s" % status_line)
    sys.exit(0)
span = times[-1] - times[0]
fps = (n - 1) / span if span > 0 and n > 1 else 0.0
intervals = [round(times[i] - times[i - 1], 3) for i in range(1, n)]
print("frames=%d span=%.2fs fps=%.2f avgKB=%.1f minKB=%.1f maxKB=%.1f" % (
    n, span, fps, sum(sizes) / n / 1024.0, min(sizes) / 1024.0, max(sizes) / 1024.0))
print("t=", [round(t, 2) for t in times[:12]], "..." if n > 12 else "")
print("dt=", intervals[:12], "..." if len(intervals) > 12 else "")
