# -*- coding: utf-8 -*-
"""8765 实时副屏接口端到端测试（仅标准库）。
覆盖：status / start 幂等 / 静态拉流(帧率+帧大小) / status.capturing+fps_actual /
      viewer 断连计数回落 / 2 并发上限 + 第 3 个 503 带 viewers / 释放名额后可再连 / stop 幂等。
用法: python t_e2e.py [port]
"""
import http.client
import json
import socket
import sys
import threading
import time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765


def api(method, path, body=None, timeout=30):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        c.request(method, path, body=body, headers={"Content-Type": "application/json"} if body else {})
        r = c.getresponse()
        raw = r.read()
        try:
            return r.status, json.loads(raw.decode("utf-8"))
        except Exception:
            return r.status, raw[:200]
    finally:
        c.close()


def status():
    code, d = api("GET", "/api/screen/status")
    return d


class Viewer(threading.Thread):
    """连接 /screen.mjpg 并持续收帧；close() 关闭 socket。"""

    def __init__(self, name, port=PORT):
        super().__init__(daemon=True)
        self.name = name
        self.port = port
        self.stop_evt = threading.Event()
        self.ready = threading.Event()
        self.sock = None
        self.status_line = ""
        self.body = b""
        self.times = []
        self.sizes = []
        self.first_frame_at = None
        self.errored = None

    def run(self):
        try:
            s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
            self.sock = s
            s.sendall(b"GET /screen.mjpg HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
            s.settimeout(0.1)
            buf = b""
            hdr = False
            cur_len = None
            cur_size = 0
            while not self.stop_evt.is_set():
                try:
                    chunk = s.recv(262144)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                if not hdr:
                    if b"\r\n\r\n" not in buf:
                        continue
                    head, buf = buf.split(b"\r\n\r\n", 1)
                    self.status_line = head.split(b"\r\n")[0].decode("latin1", "replace")
                    self.ready.set()
                    if " 200 " not in self.status_line + " ":
                        self.body = buf[:400]
                        break
                    hdr = True
                while True:
                    if cur_len is None:
                        if b"\r\n\r\n" not in buf:
                            break
                        phead, buf = buf.split(b"\r\n\r\n", 1)
                        cl = [l for l in phead.split(b"\r\n") if l.lower().startswith(b"content-length:")]
                        cur_len = int(cl[0].split(b":", 1)[1].strip()) if cl else 0
                        cur_size = cur_len
                    if len(buf) < cur_len + 2:
                        break
                    buf = buf[cur_len + 2:]
                    cur_len = None
                    now = time.time()
                    if self.first_frame_at is None:
                        self.first_frame_at = now
                    self.times.append(now)
                    self.sizes.append(cur_size)
        except Exception as e:
            self.errored = repr(e)
        finally:
            self.ready.set()

    def close(self):
        self.stop_evt.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass
        self.join(timeout=2.0)

    def stats(self, t_start):
        n = len(self.times)
        if n < 2:
            return "frames=%d http=%r err=%s" % (n, self.status_line, self.errored)
        span = self.times[-1] - self.times[0]
        return "frames=%d span=%.2fs fps=%.2f avgKB=%.1f maxKB=%.1f first_frame=%.2fs" % (
            n, span, (n - 1) / span, (sum(self.sizes) / n) / 1024.0, max(self.sizes) / 1024.0,
            self.first_frame_at - t_start)


def wait_status(pred, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = status()
        if pred(st):
            return time.time() - t0, st
        time.sleep(0.02)
    return None, status()


def raw_get(path):
    s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
    s.sendall(("GET %s HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n" % path).encode())
    buf = b""
    s.settimeout(5)
    try:
        while True:
            ch = s.recv(65536)
            if not ch:
                break
            buf += ch
    except Exception:
        pass
    s.close()
    head, _, body = buf.partition(b"\r\n\r\n")
    return head.split(b"\r\n")[0].decode("latin1", "replace"), body[:400].decode("utf-8", "replace")


t_start = time.time()
print("== 0) 初始 status:", json.dumps(status(), ensure_ascii=False))
code, d = api("POST", "/api/screen/start")
print("== 1) start #1 ->", code, "ok=%s active=%s mode=%s rect=%s pos_ok=%s err=%s" % (
    d.get("ok"), d.get("active"), d.get("mode"), d.get("rect"), d.get("position_ok"), d.get("error")))
code, d2 = api("POST", "/api/screen/start")
print("   start #2(幂等) -> ok=%s active=%s" % (d2.get("ok"), d2.get("active")))

# ---- 静态单 viewer ----
print("== 2) 静态单 viewer 9s")
va = Viewer("A")
t_start = time.time()
va.start()
time.sleep(4.5)
st = status()
print("   mid status: viewers=%s capturing=%s fps_actual=%s active=%s" % (
    st.get("viewers"), st.get("capturing"), st.get("fps_actual"), st.get("active")))
time.sleep(4.5)
print("   viewer A:", va.stats(t_start), "| http:", va.status_line)
va.close()
lag, st = wait_status(lambda s: s.get("viewers") == 0, 1.5)
print("   A 关闭后 viewers->0: %s s | capturing=%s fps_actual=%s" % (
    ("%.2f" % lag) if lag is not None else "TIMEOUT", st.get("capturing"), st.get("fps_actual")))

# ---- 并发上限 2 ----
print("== 3) 并发 2 viewer + 第 3 个应 503")
v1 = Viewer("1"); v2 = Viewer("2")
t_start = time.time()
v1.start(); v2.start()
lag, st = wait_status(lambda s: s.get("viewers") == 2, 3.0)
print("   两 viewer 注册完成: %s s (status.viewers=%s)" % (("%.2f" % lag) if lag is not None else "TIMEOUT", st.get("viewers")))
time.sleep(3.5)
st = status()
print("   并发中 status: viewers=%s capturing=%s fps_actual=%s" % (st.get("viewers"), st.get("capturing"), st.get("fps_actual")))
print("   v1:", v1.stats(t_start))
print("   v2:", v2.stats(t_start))
print("   v3 raw GET /screen.mjpg ->", raw_get("/screen.mjpg"))
v2.close()
lag, st = wait_status(lambda s: s.get("viewers") == 1, 1.5)
print("   v2 关闭后 viewers->1: %s s" % (("%.2f" % lag) if lag is not None else "TIMEOUT"))
v4 = Viewer("4")
t_start = time.time()
v4.start()
v4.ready.wait(2.0)
time.sleep(3.0)
print("   v4(顶替名额):", v4.stats(t_start), "| http:", v4.status_line)
v1.close(); v4.close()
lag, st = wait_status(lambda s: s.get("viewers") == 0, 1.5)
print("   全部关闭后 viewers->0: %s s | capturing=%s fps_actual=%s" % (
    ("%.2f" % lag) if lag is not None else "TIMEOUT", st.get("capturing"), st.get("fps_actual")))

# ---- stop ----
print("== 4) stop + 重复 stop（幂等）")
t0 = time.time()
code, d = api("POST", "/api/screen/stop")
print("   stop #1 ->", code, "ok=%s active=%s viewers=%s error=%s in %.2fs" % (
    d.get("ok"), d.get("active"), d.get("viewers"), d.get("error"), time.time() - t0))
code, d = api("POST", "/api/screen/stop")
print("   stop #2 -> ok=%s active=%s" % (d.get("ok"), d.get("active")))
print("   final status:", json.dumps(status(), ensure_ascii=False))
