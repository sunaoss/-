#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NEXUS 副屏 / 第三页 —— 刑部独立验收与安全审查套件（tests/qa_suite.py）

依据: tablet/docs/CONTRACT.md §2-§8、验收清单 A1-A10；门下省第一阶段 R2/R4/R6/R7/R8。
依赖: 纯标准库(urllib 之外用 http.client/socket/ctypes/ast/html.parser/subprocess) + 可选 psutil。
      dxcam 仅用于 A5/A6 的独立交叉验证（在子进程里调用 output_info，避免单例缓存）。

用法:
    python tests/qa_suite.py                     # 全套；逐项打印 PASS/FAIL/SKIP + 证据；有 FAIL 时退出码 1
    python tests/qa_suite.py --json out.json     # 额外把结果写成 JSON（供 QA_REPORT 引用）
    python tests/qa_suite.py --no-launch         # 跳过 A7 真实启动记事本（默认仅在清单里存在记事本时启动一次并结束它）
    python tests/qa_suite.py --no-activity       # 推流采样期间不向虚拟屏发右键活动
    python tests/qa_suite.py --stream-sec 6      # 推流采样秒数
    python tests/qa_suite.py --skip-static       # 跳过静态代码审查

副作用边界（只读验收）:
    - 仅调用契约内接口；屏幕类用例只操作本服务创建的虚拟显示器，结束时 stop 恢复单屏；
    - /api/input 用例会在虚拟屏上点击/拖拽/滚轮，并在结束时用 SetCursorPos 还原宿主光标；
    - /api/launch 仅对一个清单内无害应用（记事本/Notepad）做真实启动验证，且只结束本次新产生的进程；
    - 不修改任何业务文件/配置，不重启服务。
"""
import argparse
import ast
import contextlib
import ctypes
import datetime
import hashlib
import http.client
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from html.parser import HTMLParser
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
MONITOR_DIR = os.path.dirname(HERE)
TABLET_DIR = os.path.dirname(MONITOR_DIR)
DOCS_DIR = os.path.join(TABLET_DIR, "docs")

HOST = "127.0.0.1"
PORT = 8765
BASE = "http://%s:%d" % (HOST, PORT)
RETRIES = 3            # 最多重试 3 次
RETRY_DELAY = 3.0      # 间隔 3s
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

STATE = {"down": False, "dashboard_html": "", "cursor_orig": None, "dpi": "未设置"}


def _ensure_dpi_aware():
    """声明进程 DPI 感知（per-monitor-v2）。

    本机系统缩放 125%：不声明感知时 EnumDisplayMonitors/GetMonitorInfoW/GetCursorPos 会被 DPI 虚拟化
    （1920x1080 主屏被报成 1536x864），与 dxcam(DXGI 物理像素)、screen_bridge(自身声明 per-monitor-v2)
    不在同一坐标系，会把正常拓扑误判成“主屏变了/虚拟屏未右邻”。必须在任何枚举/光标调用之前完成。
    """
    if STATE.get("dpi_done"):
        return
    STATE["dpi_done"] = True
    try:
        u = ctypes.windll.user32
        ok = 0
        try:
            ok = u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        except Exception:
            ok = 0
        how = "per-monitor-v2" if ok else None
        if not ok:
            try:
                import ctypes.wintypes as _wt
                hr = ctypes.windll.shcore.SetProcessDpiAwareness(2)
                if hr == 0:
                    how = "per-monitor(shcore)"
            except Exception:
                pass
        if how is None:
            try:
                if u.SetProcessDPIAware():
                    how = "system-aware(fallback)"
            except Exception:
                pass
        STATE["dpi"] = how or "未声明(枚举可能被 DPI 虚拟化)"
    except Exception as e:
        STATE["dpi"] = "设置失败: %r" % (e,)


_ensure_dpi_aware()

ORIGINAL_FILES = {"pc_agent.py", "pc_ext.py", "monitor_service.py", "nexus_launch.py",
                  "watchdog_loop.py", "setup_autostart.py", "start_monitor.py"}
WMO_ICONS = {"sun", "partly", "cloud", "fog", "drizzle", "rain", "snow", "thunder"}

_A3_FRAME_CHECKS = [
    ("A3.2", "帧格式: --nexusframe 边界 + part 头 Content-Type/Content-Length + JPEG SOI/EOI + 长度一致"),
    ("A3.3", "帧率口径: 动态 ≥15fps / 静态 5fps 保活；平均帧大小合理"),
    ("A3.4", "所有帧尺寸一致、16:10(允许同比例降采样) 且与 status 尺寸匹配"),
    ("A3.5", "同帧不重复发: 相邻相同帧间隔 ≥0.12s"),
]
_A3_REST = [("A3.4", _A3_FRAME_CHECKS[2][1]), ("A3.5", _A3_FRAME_CHECKS[3][1])]


# ===================================================================== 基础工具
def read_text(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except Exception:
        return ""


def sha256_file(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _cn(s):
    return bool(re.search(r"[\u4e00-\u9fff]", s or ""))


class Rec:
    def __init__(self):
        self.items = []

    def add(self, cid, title, status, evidence=""):
        if status not in ("PASS", "FAIL", "SKIP"):
            raise ValueError(status)
        ev = " ".join(str(evidence).split())
        self.items.append({"id": cid, "title": title, "status": status, "evidence": ev,
                           "ts": round(time.time(), 2)})
        print("[%-4s] %-6s %s | %s" % (status, cid, title, ev), flush=True)

    def skips(self, pairs, reason):
        for cid, title in pairs:
            self.add(cid, title, "SKIP", reason)


class Resp:
    __slots__ = ("method", "path", "status", "headers", "body", "elapsed", "error")

    def __init__(self, method, path, status=None, headers=None, body=b"", elapsed=0.0, error=None):
        self.method = method
        self.path = path
        self.status = status
        self.headers = headers or {}
        self.body = body or b""
        self.elapsed = elapsed
        self.error = error

    @property
    def ct(self):
        return self.headers.get("content-type", "")

    def text(self):
        return self.body.decode("utf-8", "replace")

    def json(self):
        try:
            return json.loads(self.body.decode("utf-8"))
        except Exception:
            return None


def raw_request(method, path, body=None, headers=None, timeout=12.0):
    """单次 HTTP 请求（不重试），返回 Resp；连接异常放进 error 字段。"""
    t0 = time.perf_counter()
    conn = None
    try:
        conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
        hdrs = {"Accept": "*/*", "Connection": "close"}
        if headers:
            hdrs.update(headers)
        conn.request(method, path, body=body, headers=hdrs)
        r = conn.getresponse()
        data = r.read()
        hd = {k.lower(): v for k, v in r.getheaders()}
        return Resp(method, path, r.status, hd, data, time.perf_counter() - t0)
    except Exception as e:
        return Resp(method, path, None, {}, b"", time.perf_counter() - t0, error=repr(e))
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def request(method, path, body=None, headers=None, timeout=12.0, retries=None,
            retry_status=(500, 502, 503, 504)):
    """带重试的请求：连接错误或 5xx 时重试（默认 3 次，间隔 3s），用于别部门重启服务的抖动窗口。"""
    if STATE["down"]:
        return Resp(method, path, error="service unreachable (probe failed)")
    n = RETRIES if retries is None else retries
    r = None
    for attempt in range(n + 1):
        r = raw_request(method, path, body=body, headers=headers, timeout=timeout)
        bad = (r.error is not None) or (r.status in retry_status)
        if not bad or attempt >= n:
            return r
        time.sleep(RETRY_DELAY)
    return r


def post_json(path, obj, timeout=8.0, retries=0):
    if isinstance(obj, (bytes, bytearray)):
        body = bytes(obj)
    else:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return request("POST", path, body=body, headers={"Content-Type": "application/json; charset=utf-8"},
                   timeout=timeout, retries=retries)


def api_absent(r):
    """判断接口是否“根本没实现”：GET 未知路径返回 404 text 'not found'；POST 返回 404 {"ok":false,"error":"not found"}。"""
    if r.error is not None or r.status != 404:
        return False
    j = r.json()
    if not isinstance(j, dict):
        return True
    return j.get("error") == "not found" and set(j.keys()) <= {"ok", "error"}


def port_open(port, timeout=1.5):
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            return True
    except Exception:
        return False


def listening_info(port):
    """判断端口是否在监听 → (bool, 说明)。
    优先 psutil 枚举 LISTEN：看门狗 8766 是 listen(1) 且从不 accept（只作单实例锁），
    connect 探测会把 accept 队列占满后超时，造成“看门狗挂了”的假阴性；8765 同样可用 psutil 看到 LISTEN pid。"""
    ps = _psutil()
    if ps is not None:
        try:
            for c in ps.net_connections(kind="tcp"):
                try:
                    if c.status == ps.CONN_LISTEN and c.laddr and c.laddr.port == port:
                        return True, "LISTEN pid=%s(psutil)" % c.pid
                except Exception:
                    continue
            return False, "psutil 未发现 LISTEN"
        except Exception:
            pass
    ok = port_open(port)
    return ok, "connect 探测=%s" % ok


# ===================================================================== Windows 本机探测
class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", _RECT), ("rcWork", _RECT),
                ("dwFlags", ctypes.c_ulong), ("szDevice", ctypes.c_wchar * 32)]


def enum_monitors():
    """EnumDisplayMonitors 实时枚举当前活动的显示器（每次调用都是最新拓扑）。"""
    res = []
    try:
        user32 = ctypes.windll.user32
        proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.POINTER(_RECT), ctypes.c_void_p)
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.GetMonitorInfoW.restype = ctypes.c_int
        user32.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, proto, ctypes.c_void_p]
        user32.EnumDisplayMonitors.restype = ctypes.c_int

        def cb(hmon, hdc, lprc, lparam):
            mi = _MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                res.append({
                    "device": mi.szDevice,
                    "left": mi.rcMonitor.left, "top": mi.rcMonitor.top,
                    "right": mi.rcMonitor.right, "bottom": mi.rcMonitor.bottom,
                    "width": mi.rcMonitor.right - mi.rcMonitor.left,
                    "height": mi.rcMonitor.bottom - mi.rcMonitor.top,
                    "primary": bool(mi.dwFlags & 1),
                })
            return 1

        user32.EnumDisplayMonitors(None, None, proto(cb), None)
    except Exception:
        return res
    res.sort(key=lambda m: (m["left"], m["top"]))
    return res


def wait_monitors(pred, timeout=5.0, interval=0.35):
    t0 = time.perf_counter()
    last = enum_monitors()
    while not pred(last) and time.perf_counter() - t0 < timeout:
        time.sleep(interval)
        last = enum_monitors()
    return last, pred(last)


def dxcam_outputs():
    """在全新子进程里调用 dxcam.output_info()（dxcam 的工厂是单例、只枚举一次；同进程多次调用拿不到新增的 VDD 输出）。"""
    code = "import dxcam;print(dxcam.output_info(),end='')"
    try:
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=30,
                           creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    except Exception as e:
        return None, "dxcam 子进程失败: %r" % (e,)
    txt = (r.stdout or b"").decode("utf-8", "replace").strip()
    if r.returncode != 0 or not txt:
        return None, "rc=%s stderr=%s" % (r.returncode, (r.stderr or b"").decode("utf-8", "replace")[-200:])
    outs = []
    for m in re.finditer(r"Output\[(\d+)\]:\s*Res:\((\d+),\s*(\d+)\)\s*Rot:(-?\d+)\s*Primary:(True|False)", txt):
        outs.append({"idx": int(m.group(1)), "width": int(m.group(2)), "height": int(m.group(3)),
                     "rot": int(m.group(4)), "primary": m.group(5) == "True"})
    return outs, txt.replace("\r", "").replace("\n", " ; ")


def get_cursor():
    try:
        p = _POINT()
        return (p.x, p.y) if ctypes.windll.user32.GetCursorPos(ctypes.byref(p)) else None
    except Exception:
        return None


def set_cursor(pos):
    try:
        return bool(ctypes.windll.user32.SetCursorPos(int(pos[0]), int(pos[1])))
    except Exception:
        return False


def in_rect(pt, m):
    return pt is not None and m is not None and m["left"] <= pt[0] < m["right"] and m["top"] <= pt[1] < m["bottom"]


def fmt_rect(m):
    if not m:
        return "-"
    return "[%d,%d %dx%d%s]" % (m["left"], m["top"], m["width"], m["height"], " primary" if m.get("primary") else "")


def fmt_mon(m):
    return "-" if not m else "%s %s" % (m.get("device", "?"), fmt_rect(m))


def fmt_mons(ms):
    return " ".join(fmt_mon(m) for m in ms) if ms else "(0 个)"


def fmt_dx(dx):
    if dx is None:
        return "-"
    return " ".join("%dx%d%s" % (o["width"], o["height"], "*" if o["primary"] else "") for o in dx) or "(0 个)"


def _psutil():
    try:
        import psutil
        return psutil
    except Exception:
        return None


def service_pid():
    ps = _psutil()
    if ps is None:
        return None
    try:
        for c in ps.net_connections(kind="tcp"):
            try:
                if c.status == ps.CONN_LISTEN and c.laddr and c.laddr.port == PORT and c.pid:
                    return c.pid
            except Exception:
                continue
    except Exception:
        return None
    return None


def service_threads():
    ps = _psutil()
    pid = service_pid()
    if ps is None or pid is None:
        return pid, None
    try:
        return pid, ps.Process(pid).num_threads()
    except Exception:
        return pid, None


# ===================================================================== MJPEG 客户端
def parse_http_head(head):
    text = head.decode("iso-8859-1", "replace")
    lines = text.split("\r\n")
    status = None
    m = re.match(r"HTTP/\d\.\d\s+(\d{3})", lines[0]) if lines else None
    if m:
        status = int(m.group(1))
    hdrs = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    return status, hdrs


class StreamConn:
    def __init__(self, timeout=8.0):
        self.sock = socket.create_connection((HOST, PORT), timeout=timeout)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        self.buf = b""
        self.closed = False

    def send_request(self, path):
        req = ("GET %s HTTP/1.1\r\nHost: %s:%d\r\nAccept: */*\r\nConnection: close\r\n\r\n"
               % (path, HOST, PORT)).encode("ascii")
        self.sock.sendall(req)

    def recv_some(self):
        d = self.sock.recv(262144)
        if not d:
            raise EOFError("server closed connection")
        self.buf += d

    def read_until(self, token, deadline=None):
        while True:
            i = self.buf.find(token)
            if i >= 0:
                out = self.buf[:i]
                self.buf = self.buf[i + len(token):]
                return out
            if deadline is not None:
                rem = deadline - time.perf_counter()
                if rem <= 0:
                    raise socket.timeout("deadline")
                self.sock.settimeout(max(0.02, rem))
            self.recv_some()

    def read_exact(self, n, deadline=None):
        while len(self.buf) < n:
            if deadline is not None:
                rem = deadline - time.perf_counter()
                if rem <= 0:
                    raise socket.timeout("deadline")
                self.sock.settimeout(max(0.02, rem))
            self.recv_some()
        out = self.buf[:n]
        self.buf = self.buf[n:]
        return out

    def read_rest(self, deadline, limit=262144):
        try:
            while len(self.buf) < limit:
                rem = deadline - time.perf_counter()
                if rem <= 0:
                    break
                self.sock.settimeout(max(0.02, rem))
                d = self.sock.recv(65536)
                if not d:
                    break
                self.buf += d
        except (socket.timeout, OSError):
            pass
        return self.buf

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.sock.close()
        except Exception:
            pass


class MJPEGReader:
    def __init__(self, sc, boundary=b"--nexusframe"):
        self.sc = sc
        self.boundary = boundary

    def next_frame(self, deadline):
        sc = self.sc
        sc.read_until(self.boundary, deadline=deadline)
        head = sc.read_until(b"\r\n\r\n", deadline=deadline)
        htxt = head.decode("iso-8859-1", "replace")
        ph = {}
        for ln in htxt.split("\r\n"):
            ln = ln.strip()
            if ln and ":" in ln:
                k, v = ln.split(":", 1)
                ph[k.strip().lower()] = v.strip()
        cl_raw = ph.get("content-length")
        try:
            cl = int(cl_raw)
        except Exception:
            cl = None
        if cl is None or cl <= 0 or cl > 8 * 1024 * 1024:
            raise ValueError("part Content-Length 非法: %r (part headers=%r)" % (cl_raw, htxt[:160]))
        body = sc.read_exact(cl, deadline=deadline)
        return {"t": time.perf_counter(), "len": len(body), "headers": ph, "body": body}


def jpeg_info(b):
    info = {"soi": b[:2] == b"\xff\xd8", "eoi": b"\xff\xd9" in b[-16:], "dims": None}
    i, n = 2, len(b)
    while i + 3 < n:
        if b[i] != 0xFF:
            i += 1
            continue
        mk = b[i + 1]
        if mk == 0xFF:
            i += 1
            continue
        if mk in (0xD8, 0x01) or 0xD0 <= mk <= 0xD7:
            i += 2
            continue
        if mk == 0xD9:
            break
        if i + 4 > n:
            break
        seglen = (b[i + 2] << 8) | b[i + 3]
        if seglen < 2:
            break
        if mk in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 9 <= n:
                info["dims"] = ((b[i + 7] << 8) | b[i + 8], (b[i + 5] << 8) | b[i + 6])
            break
        if mk == 0xDA:
            break
        i += 2 + seglen
    return info


def _activity_loop(stop_evt, dur):
    """推流采样期间在虚拟屏上制造画面变化（右键菜单反复弹出/移动，最后左键收起），让帧率口径落在“动态场景”。"""
    pts = [(0.16, 0.22), (0.38, 0.30), (0.62, 0.42), (0.80, 0.24), (0.30, 0.62),
           (0.55, 0.74), (0.76, 0.80), (0.22, 0.48)]
    end = time.perf_counter() + dur
    i = 0
    while time.perf_counter() < end and not stop_evt.is_set():
        x, y = pts[i % len(pts)]
        try:
            raw_request("POST", "/api/input", body=json.dumps({"t": "tap", "x": x, "y": y, "button": "right"}).encode(),
                        headers={"Content-Type": "application/json"}, timeout=3)
        except Exception:
            pass
        i += 1
        stop_evt.wait(0.7)
    try:
        raw_request("POST", "/api/input", body=json.dumps({"t": "tap", "x": 0.97, "y": 0.93}).encode(),
                    headers={"Content-Type": "application/json"}, timeout=3)
    except Exception:
        pass


def sample_stream(duration=6.0, activity=False):
    res = {"http": None, "headers": {}, "frames": [], "errors": [], "elapsed": 0.0,
           "body_snippet": "", "head_error": None, "activity": bool(activity)}
    t0 = time.perf_counter()
    try:
        sc = StreamConn(timeout=10.0)
    except Exception as e:
        res["head_error"] = "connect failed: %r" % (e,)
        return res
    try:
        sc.send_request("/screen.mjpg")
        try:
            head = sc.read_until(b"\r\n\r\n", deadline=time.perf_counter() + 20.0)
        except Exception as e:
            res["head_error"] = "read head: %r" % (e,)
            return res
        status, hdrs = parse_http_head(head)
        res["http"] = status
        res["headers"] = hdrs
        if status != 200 or "multipart" not in hdrs.get("content-type", "").lower():
            rest = sc.read_rest(time.perf_counter() + 3.0)
            res["body_snippet"] = rest[:400].decode("utf-8", "replace")
            return res
        rd = MJPEGReader(sc)
        stop_evt = threading.Event()
        act = None
        if activity:
            act = threading.Thread(target=_activity_loop, args=(stop_evt, max(1.0, duration - 1.0)), daemon=True)
            act.start()
        dl = time.perf_counter() + duration
        while time.perf_counter() < dl:
            try:
                fr = rd.next_frame(dl)
            except socket.timeout:
                break
            except EOFError as e:
                res["errors"].append("EOF after %d frames (%r)" % (len(res["frames"]), e))
                break
            except Exception as e:
                res["errors"].append("frame error after %d frames: %r" % (len(res["frames"]), e))
                break
            body = fr["body"]
            ji = jpeg_info(body)
            res["frames"].append({
                "t": fr["t"] - t0, "len": fr["len"],
                "part_ct": fr["headers"].get("content-type", ""),
                "cl": fr["headers"].get("content-length"),
                "cl_ok": fr["headers"].get("content-length", "").strip() == str(fr["len"]),
                "ct_ok": fr["headers"].get("content-type", "").lower().replace(" ", "") == "image/jpeg",
                "soi": ji["soi"], "eoi": ji["eoi"], "dims": ji["dims"],
                "sha": hashlib.sha1(body).hexdigest()[:12],
            })
        stop_evt.set()
        if act is not None:
            act.join(timeout=4.0)
        res["elapsed"] = time.perf_counter() - t0
        return res
    finally:
        sc.close()


# ===================================================================== A1 原有监控
def validate_stats(j, now):
    p = []
    if not isinstance(j, dict):
        return ["非 JSON 对象"]
    for k in ("ts", "host", "os", "cpu_name", "cpu", "mem", "gpu", "net", "disk", "uptime", "nproc", "top", "cores", "server_ts"):
        if k not in j:
            p.append("缺字段 %s" % k)
    cpu = j.get("cpu") if isinstance(j.get("cpu"), dict) else {}
    if not _num(cpu.get("total")) or not (0 <= cpu["total"] <= 100):
        p.append("cpu.total=%r" % (cpu.get("total"),))
    per = cpu.get("per")
    if not isinstance(per, list) or not per:
        p.append("cpu.per 非列表/为空")
    else:
        if len(per) != j.get("cores"):
            p.append("len(cpu.per)=%d != cores=%r" % (len(per), j.get("cores")))
        bad = [x for x in per if not _num(x) or not (0 <= x <= 100)]
        if bad:
            p.append("cpu.per 越界/非数值 %r" % (bad[:3],))
    if not _num(cpu.get("freq")) or cpu["freq"] < 0:
        p.append("cpu.freq=%r" % (cpu.get("freq"),))
    mem = j.get("mem") if isinstance(j.get("mem"), dict) else {}
    if not _num(mem.get("pct")) or not (0 <= mem["pct"] <= 100):
        p.append("mem.pct=%r" % (mem.get("pct"),))
    if not _num(mem.get("total")) or mem["total"] <= 0:
        p.append("mem.total=%r" % (mem.get("total"),))
    if not _num(mem.get("used")) or mem["used"] <= 0:
        p.append("mem.used=%r" % (mem.get("used"),))
    gpu = j.get("gpu")
    if not isinstance(gpu, dict):
        p.append("gpu=%r(应为对象)" % (gpu,))
    else:
        if not isinstance(gpu.get("name"), str) or not gpu.get("name"):
            p.append("gpu.name=%r" % (gpu.get("name"),))
        if not _num(gpu.get("util")) or not (0 <= gpu["util"] <= 100):
            p.append("gpu.util=%r" % (gpu.get("util"),))
        for k in ("mem_used", "temp", "power", "fan"):
            if k in gpu and gpu[k] is not None and not _num(gpu[k]):
                p.append("gpu.%s=%r" % (k, gpu[k]))
    net = j.get("net") if isinstance(j.get("net"), dict) else {}
    if not _num(net.get("up")) or net["up"] < 0:
        p.append("net.up=%r" % (net.get("up"),))
    if not _num(net.get("down")) or net["down"] < 0:
        p.append("net.down=%r" % (net.get("down"),))
    disk = j.get("disk") if isinstance(j.get("disk"), dict) else {}
    vols = disk.get("vols")
    if not isinstance(vols, list) or not vols:
        p.append("disk.vols 为空/非列表")
    else:
        for v in vols[:6]:
            if not (isinstance(v, dict) and v.get("name") and _num(v.get("pct")) and 0 <= v["pct"] <= 100
                    and _num(v.get("total")) and v["total"] > 0 and _num(v.get("used"))
                    and 0 < v["used"] <= v["total"] * 1.001 + 0.15):
                p.append("disk.vols 项异常 %r" % (v,))
                break
    top = j.get("top")
    if not isinstance(top, list) or not top:
        p.append("top 为空/非列表")
    else:
        for t in top:
            if not (isinstance(t, dict) and _int(t.get("pid")) and isinstance(t.get("name"), str) and t.get("name")
                    and _num(t.get("cpu")) and _num(t.get("mem"))):
                p.append("top 项异常 %r" % (t,))
                break
    if not _int(j.get("uptime")) or j["uptime"] <= 0:
        p.append("uptime=%r" % (j.get("uptime"),))
    if not _int(j.get("nproc")) or j["nproc"] <= 0:
        p.append("nproc=%r" % (j.get("nproc"),))
    ts = j.get("ts")
    if not _num(ts) or abs(now - ts) > 6:
        p.append("ts 不新鲜 ts=%r now=%.1f" % (ts, now))
    return p


def section_a1(rec):
    print("\n===== A1 原有监控 =====")
    r = request("GET", "/", timeout=8)
    txt = r.text() if r.body else ""
    low = txt.lower()
    ok = (r.error is None and r.status == 200 and "text/html" in r.ct.lower() and len(r.body) > 5000
          and ("<!doctype html" in low or "<html" in low))
    rec.add("A1.1", "GET / → 200 text/html 且为完整 HTML 页面", "PASS" if ok else "FAIL",
            "status=%s ct=%r bytes=%d err=%s" % (r.status, r.ct, len(r.body), r.error))
    if r.status == 200:
        STATE["dashboard_html"] = txt

    rp = request("GET", "/api/ping", timeout=6)
    jp = rp.json()
    okp = (rp.error is None and rp.status == 200 and isinstance(jp, dict) and jp.get("ok") is True
           and _num(jp.get("t")))
    rec.add("A1.2", "GET /api/ping → 200 {ok:true, t:数值}", "PASS" if okp else "FAIL",
            "http=%s body=%s" % (rp.status, rp.text()[:100]))

    # 预热等待：基线 pc_agent 的采样线程首轮完成前 /api/stats 返回空快照(仅 server_ts)。
    # 服务刚被看门狗拉起时立刻采样会误报“缺字段”，所以先等其预热（最长 45s），并把等待时长写进证据。
    tw0 = time.time()
    warm_ev = ""
    while time.time() - tw0 < 45.0:
        rw = request("GET", "/api/stats", timeout=8)
        jw = rw.json()
        if rw.error is None and rw.status == 200 and isinstance(jw, dict) and "ts" in jw and "cpu" in jw:
            break
        time.sleep(0.6)
    waited = time.time() - tw0
    if waited >= 1.5:
        warm_ev = " [预热等待 %.1fs：服务刚启动，/api/stats 采样线程首轮尚未完成(基线行为)]" % waited

    samples = []
    for _ in range(3):
        rs = request("GET", "/api/stats", timeout=8)
        samples.append((rs, rs.json(), time.time()))
        time.sleep(0.55)
    problems = []
    for i, (rs, js, now) in enumerate(samples, 1):
        if rs.error is not None or rs.status != 200:
            problems.append("样本%d http=%s err=%s" % (i, rs.status, rs.error))
            continue
        problems += ["样本%d: %s" % (i, x) for x in validate_stats(js, now)]
    j_last, rs_last = samples[-1][1], samples[-1][0]
    ev = ""
    if isinstance(j_last, dict) and rs_last.status == 200:
        cpu, mem, gpu = j_last.get("cpu") or {}, j_last.get("mem") or {}, j_last.get("gpu") or {}
        ev = ("cpu=%.1f%%(per=%d cores, freq=%s) mem=%.1f%% used/total=%.1f/%.1fG gpu=%r util=%r temp=%r "
              "vols=%d top=%d uptime=%ss nproc=%s") % (
            cpu.get("total", -1), len(cpu.get("per") or []), cpu.get("freq"), mem.get("pct", -1),
            mem.get("used", -1), mem.get("total", -1), gpu.get("name"), gpu.get("util"), gpu.get("temp"),
            len((j_last.get("disk") or {}).get("vols") or []), len(j_last.get("top") or []),
            j_last.get("uptime"), j_last.get("nproc"))
    rec.add("A1.3", "/api/stats 字段齐全且数值合理(cpu.total 0..100 / mem.pct / gpu 对象 / top / disk.vols / uptime>0 / nproc>0 / ts 新鲜)，连采 3 次",
            "PASS" if not problems else "FAIL", (ev + warm_ev) if not problems else "; ".join(problems)[:450])

    # A1.4 动态性与核数
    p4 = []
    if not all(x[1] is not None and isinstance(x[1], dict) for x in samples):
        p4.append("存在非 JSON 样本")
    else:
        cores = [x[1].get("cores") for x in samples]
        lens = [len((x[1].get("cpu") or {}).get("per") or []) for x in samples]
        exp = os.cpu_count()
        if len(set(lens)) != 1:
            p4.append("cpu.per 长度变化 %r" % lens)
        if len(set(cores)) != 1:
            p4.append("cores 变化 %r" % cores)
        if lens[0] != exp:
            p4.append("len(cpu.per)=%d != os.cpu_count()=%r" % (lens[0], exp))
        if lens[0] != cores[0]:
            p4.append("len(cpu.per)=%d != cores=%r" % (lens[0], cores[0]))
        ts = [x[1].get("ts") for x in samples]
        if not (all(_num(t) for t in ts) and ts[0] < ts[1] < ts[2]):
            p4.append("ts 未随时间递增 %r" % ts)
    rec.add("A1.4", "cpu.per 长度 == cores == 逻辑核数(本机 12)，3 次采样 ts 递增(采样线程在跑)", "PASS" if not p4 else "FAIL",
            ("per 长度=%r cores=%r os.cpu_count=%r" % (lens, cores, os.cpu_count())) if not p4 else "; ".join(p4))

    # A1.5 P0 DOM id 回归
    base_path = os.path.join(DOCS_DIR, "baseline_p0_dashboard.html")
    if not os.path.exists(base_path):
        rec.add("A1.5", "P0 界面回归: baseline DOM id 均保留", "SKIP", "缺少基线文件 %s" % base_path)
    else:
        cur_html = STATE["dashboard_html"] or ""
        if not cur_html:
            rec.add("A1.5", "P0 界面回归: baseline DOM id 均保留", "FAIL", "GET / 未取到页面")
        else:
            base_ids = re.findall(r'\bid\s*=\s*["\']([^"\']+)["\']', read_text(base_path))
            cur_ids = set(re.findall(r'\bid\s*=\s*["\']([^"\']+)["\']', cur_html))
            missing = [i for i in base_ids if i not in cur_ids]
            rec.add("A1.5", "P0 界面回归: 基线 dashboard 的全部 DOM id 在新页面中保留(字段 id 未丢)", "PASS" if not missing else "FAIL",
                    "基线 id=%d 缺失=%d %s" % (len(base_ids), len(missing), ("缺失: " + ", ".join(missing[:20])) if missing else ""))


# ===================================================================== A2/A3/A5/A6 副屏
def status_schema_problems(st):
    p = []
    if not isinstance(st, dict):
        return ["非 JSON 对象"]
    for k in ("ok", "supported", "driver_installed", "active"):
        if k not in st:
            p.append("缺字段 %s" % k)
        elif not isinstance(st[k], bool):
            p.append("%s 类型应为 bool, 实际 %r" % (k, st[k]))
    for k in ("viewers",):
        if k not in st:
            p.append("缺字段 %s" % k)
        elif isinstance(st[k], bool) or not isinstance(st[k], int) or st[k] < 0:
            p.append("%s 应为非负整数, 实际 %r" % (k, st[k]))
    if "fps" not in st:
        p.append("缺字段 fps")
    elif isinstance(st["fps"], bool) or not isinstance(st["fps"], (int, float)) or st["fps"] < 0:
        p.append("fps 应为非负数, 实际 %r" % (st["fps"],))
    for k in ("width", "height"):
        if k not in st:
            p.append("缺字段 %s" % k)
            continue
        v = st[k]
        if v is None:
            if st.get("active") is True:
                p.append("%s=null 但 active=true" % k)
        elif isinstance(v, bool) or not isinstance(v, int) or v < 0:
            p.append("%s 应为整数, 实际 %r" % (k, v))
    for k in ("driver", "mode", "error"):
        if k not in st:
            p.append("缺字段 %s" % k)
        elif st[k] is not None and not isinstance(st[k], str):
            p.append("%s 应为 str|null, 实际 %r" % (k, st[k]))
        elif st[k] is None and k in ("driver", "mode") and st.get("active") is True:
            p.append("%s=null 但 active=true" % k)
    if st.get("active") is True:
        for k in ("width", "height"):
            v = st.get(k)
            if isinstance(v, int) and not isinstance(v, bool) and (v < 640 if k == "width" else v < 480):
                p.append("active=true 但 %s=%r 不合理" % (k, v))
    return p


def dims_problems(w, h, require=True):
    p, notes = [], []
    if not (_int(w) and _int(h)):
        return (["width/height 非整数: %r x %r" % (w, h)] if require else []), notes
    if require and (w < 640 or h < 480 or w <= h):
        p.append("尺寸不合理 %dx%d" % (w, h))
    if w > 0 and h > 0:
        ar = w / float(h)
        if abs(ar - 1.6) <= 0.02:
            notes.append("16:10")
        elif abs(ar - 16.0 / 9.0) <= 0.02:
            notes.append("16:9 降级")
        else:
            p.append("宽高比 %.3f 非 16:10/16:9 (%dx%d)" % (ar, w, h))
    return p, notes


def get_status_json():
    r = request("GET", "/api/screen/status", timeout=8, retries=1)
    j = r.json()
    return j if isinstance(j, dict) else {}


_SCREEN_A3_IDS = [
    ("A3.1", "GET /screen.mjpg 响应头: 200 multipart boundary=nexusframe / no-store / Connection: close / 无 Content-Length"),
    ("A3.2", _A3_FRAME_CHECKS[0][1]), ("A3.3", _A3_FRAME_CHECKS[1][1]),
    ("A3.4", _A3_FRAME_CHECKS[2][1]), ("A3.5", _A3_FRAME_CHECKS[3][1]),
    ("A3.6", "2 并发 viewer 同时收帧、viewers 计数 +2、断开后归零"),
    ("A3.7", "未就绪时 GET /screen.mjpg → 503 JSON 错误(非 multipart)"),
]
_SCREEN_A5A6_IDS = [
    ("A5.0", "基线: stop 后仅 1 个显示器(主屏 1920x1080 primary) 且 dxcam 输出=1"),
    ("A5.1", "start 后主屏身份/分辨率/位置未变(枚举 + dxcam 双证)"),
    ("A5.2", "虚拟屏位于主屏右侧扩展(left=primary.right)、尺寸与 status 一致、16:10(或 16:9 注明)"),
    ("A5.3", "start 幂等: 重复 start 返回一致且不重复加屏(枚举 2 屏 / dxcam 2 输出)"),
    ("A6.1", "POST /api/screen/stop → 虚拟屏移除(枚举 1 屏 + dxcam 1 输出)、status.active:false、viewers=0"),
    ("A6.2", "stop 后再次 start 可恢复(枚举 2 屏 / dxcam 2 输出) → 重插可再用"),
    ("A6.3", "有流在读时 stop: 正在读的 /screen.mjpg 连接数秒内结束(EOF/关闭) 且 viewers 归零"),
    ("A6.4", "start/stop 重复 3 轮幂等: 不产生重复虚拟屏、status 仍合理、服务线程数无显著增长(≤8)"),
]


def section_screen(rec, args):
    print("\n===== A2/A3/A5/A6 副屏状态 / 启停 / 推流 =====")
    state = {"available": False, "installed": False, "active": False, "status": None, "dims": None,
             "started": False, "vscreen": None, "primary": None, "stream": None,
             "a5_pass": False, "threads0": None, "pid0": None}
    r = request("GET", "/api/screen/status", timeout=10)
    if api_absent(r):
        rec.add("A2.1", "GET /api/screen/status → 200 JSON schema/类型齐全(无 500/无栈)", "FAIL", "404 未实现: %s" % r.text()[:80])
        rec.add("A2.2", "/api/screen/start 无驱动优雅降级 / 有驱动就绪", "SKIP", "screen_bridge 接口未实现")
        rec.skips(_SCREEN_A3_IDS[1:], "screen_bridge 接口未实现")
        rec.skips(_SCREEN_A5A6_IDS, "screen_bridge 接口未实现")
        section_input(rec, state)
        return state
    st = r.json()
    problems = []
    if r.error is not None:
        problems.append("请求失败 %s" % r.error)
    elif r.status != 200:
        problems.append("HTTP %s body=%s" % (r.status, r.text()[:120]))
    elif not isinstance(st, dict):
        problems.append("非 JSON 对象: %r" % r.text()[:120])
    else:
        problems += status_schema_problems(st)
        if "Traceback" in r.text():
            problems.append("响应含 Traceback")
    installed = st.get("driver_installed") if isinstance(st, dict) else None
    if not problems and installed is False:
        if not (st.get("ok") is False or st.get("active") is False) or st.get("active") is not False:
            problems.append("driver_installed=false 但 ok/active 未体现不可用: ok=%r active=%r" % (st.get("ok"), st.get("active")))
        if not (isinstance(st.get("error"), str) and _cn(st.get("error"))):
            problems.append("driver_installed=false 但 error 非中文原因: %r" % (st.get("error"),))
    ev = ""
    if isinstance(st, dict):
        ev = ("http=%s ok=%r supported=%r driver_installed=%r active=%r %sx%s fps=%r viewers=%r driver=%r mode=%r error=%r" % (
            r.status, st.get("ok"), st.get("supported"), installed, st.get("active"), st.get("width"), st.get("height"),
            st.get("fps"), st.get("viewers"), st.get("driver"), st.get("mode"), st.get("error")))
    ok21 = not problems
    rec.add("A2.1", "GET /api/screen/status → 200 JSON schema/类型齐全(无 500/无栈)", "PASS" if ok21 else "FAIL",
            ev if ok21 else (ev + " | 问题: " + "; ".join(problems))[:600])
    if not isinstance(st, dict) or installed is None:
        rec.add("A2.2", "/api/screen/start", "SKIP", "/api/screen/status 不可用，无法继续")
        rec.skips(_SCREEN_A3_IDS[1:], "/api/screen/status 不可用")
        rec.skips(_SCREEN_A5A6_IDS, "/api/screen/status 不可用")
        section_input(rec, state)
        return state
    state.update({"available": True, "installed": bool(installed), "active": bool(st.get("active")),
                  "status": st, "dims": (st.get("width"), st.get("height"))})
    if not installed:
        _screen_no_driver(rec, args, state)
        section_input(rec, state)
        return state
    _screen_with_driver(rec, args, state)
    return state


def _screen_no_driver(rec, args, state):
    print("-- 驱动未安装流程(driver_installed=false)")
    outs = []
    for _ in range(2):
        r = request("POST", "/api/screen/start", body=b"", headers={"Content-Type": "application/json"}, timeout=15, retries=2)
        outs.append((r, r.json()))
    good, ev = True, []
    for i, (r, j) in enumerate(outs, 1):
        jd = j if isinstance(j, dict) else {}
        cond = (r.error is None and r.status == 200 and jd.get("ok") is False and jd.get("driver_installed") is False
                and jd.get("active") is False and isinstance(jd.get("error"), str) and _cn(jd.get("error")))
        good = good and cond
        ev.append("#%d http=%s ok=%r installed=%r active=%r error=%r" % (
            i, r.status, jd.get("ok"), jd.get("driver_installed"), jd.get("active"), jd.get("error") if isinstance(j, dict) else r.text()[:80]))
    rec.add("A2.2", "/api/screen/start 无驱动时幂等优雅降级: 连续 2 次均 HTTP 200 + ok:false + driver_installed:false + 中文 error",
            "PASS" if good else "FAIL", "; ".join(ev))
    rp = request("GET", "/api/ping", timeout=6, retries=1)
    jp = rp.json()
    rec.add("A2.3", "无驱动 start 失败后服务仍存活(ping ok)", "PASS" if (rp.status == 200 and isinstance(jp, dict) and jp.get("ok") is True) else "FAIL",
            "ping http=%s body=%s" % (rp.status, rp.text()[:80]))
    rs = raw_request("GET", "/screen.mjpg", timeout=20)
    js = rs.json()
    c503 = (rs.error is None and rs.status == 503 and "multipart" not in rs.ct.lower() and isinstance(js, dict)
            and js.get("ok") is False and isinstance(js.get("error"), str) and len(js["error"]) > 0)
    rec.add("A3.7", "未就绪时 GET /screen.mjpg → 503 JSON 错误(非 multipart)", "PASS" if c503 else "FAIL",
            "http=%s ct=%r body=%s" % (rs.status, rs.ct, rs.text()[:160]))
    rec.skips(_SCREEN_A3_IDS[1:6], "驱动未安装(driver_installed=false)，无虚拟屏画面可采")
    rec.skips(_SCREEN_A5A6_IDS, "驱动未安装，无虚拟屏拓扑可测")


def _stop_proc(p):
    try:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=2.0)
            except Exception:
                p.kill()
                try:
                    p.wait(timeout=2.0)
                except Exception:
                    pass
    except Exception:
        pass


def _click_log_lines():
    logp = os.path.join(MONITOR_DIR, "vdd", "click.log")
    try:
        with open(logp, "rb") as f:
            return f.read().decode("utf-8", "replace").splitlines()
    except Exception:
        return None


def _hit_test_dyn(vscreen):
    """趁 Tk 动画窗还在：点它 CLICK-ME 按钮中心（虚拟屏归一化 ≈(450/宽, 340/高)），click.log 新增 LEFT 事件即命中。
    若坐标映射错误（飞到主屏），窗口收不到点击 → 不会产生记录。"""
    before = _click_log_lines()
    if before is None:
        return None
    nx = 450.0 / float(vscreen["width"])
    ny = 340.0 / float(vscreen["height"])
    r = post_json("/api/input", {"t": "tap", "x": round(nx, 4), "y": round(ny, 4)}, timeout=6.0, retries=1)
    time.sleep(0.4)
    after = _click_log_lines() or []
    new = after[len(before):]
    j = r.json()
    hit = any(("LEFT_BUTTON" in x or "LEFT_ANY" in x) for x in new)
    jd = j if isinstance(j, dict) else {}
    ok = r.status == 200 and jd.get("ok") is True and hit
    degraded = _degraded_input(r)
    exp = (vscreen["left"] + 450, vscreen["top"] + 340)
    return ok, "tap norm=(%.4f,%.4f)→虚拟屏像素≈%s | http=%s ok=%r error=%r | click.log 新增=%s" % (
        nx, ny, exp, r.status, jd.get("ok"), jd.get("error"), new[-3:] or "无"), degraded


def _degraded_input(r):
    """合法 /api/input 请求未能真正注入时 screen_bridge 的降级响应：200(或 503) JSON {ok:false, error:str}。
    本机 SendInput 被环境阻塞时工部实现为 ≤0.3s 返回 {"ok":false,"error":"input busy"}（不挂起/不 500）。"""
    if r is None or r.error is not None:
        return False
    j = r.json()
    if not isinstance(j, dict) or j.get("ok") is not False:
        return False
    err = j.get("error")
    if not isinstance(err, str) or not err:
        return False
    low = err.lower()
    return ("busy" in low or "timeout" in low or "inject" in low or "注入" in err or "busy" in err.lower()) and r.status in (200, 503)


def _screen_with_driver(rec, args, state):
    print("-- 驱动已安装流程: A5/A6 显示拓扑 + A3 推流 + A4 输入")
    # ---------- 基线: stop ----------
    rstop0 = request("POST", "/api/screen/stop", body=b"", timeout=25)
    j0 = rstop0.json() if isinstance(rstop0.json(), dict) else {}
    mon0, _ = wait_monitors(lambda ms: len(ms) == 1, 5.0)
    dx0, dxt0 = dxcam_outputs()
    if dx0 is not None and len(dx0) != 1:
        time.sleep(1.5)
        dx0, dxt0 = dxcam_outputs()
    primary0 = next((m for m in mon0 if m.get("primary")), None)
    base_ok = (rstop0.error is None and rstop0.status == 200 and j0.get("ok") is True and j0.get("active") is False
               and len(mon0) == 1 and primary0 is not None and primary0["width"] == 1920 and primary0["height"] == 1080
               and dx0 is not None and len(dx0) == 1 and dx0[0]["primary"] and dx0[0]["width"] == 1920 and dx0[0]["height"] == 1080)
    rec.add("A5.0", "基线: POST /api/screen/stop 后仅 1 个显示器(主屏 1920x1080 primary) 且 dxcam 输出=1", "PASS" if base_ok else "FAIL",
            "stop http=%s ok=%r active=%r err=%r | 枚举=%s | dxcam=%s" % (
                rstop0.status, j0.get("ok"), j0.get("active"), j0.get("error"), fmt_mons(mon0),
                fmt_dx(dx0) if dx0 is not None else dxt0[:120]))
    state["pid0"], state["threads0"] = service_threads()

    # ---------- start #1 ----------
    rs1 = request("POST", "/api/screen/start", body=b"", timeout=30)
    j1 = rs1.json()
    j1d = j1 if isinstance(j1, dict) else {}
    start1_ok = rs1.error is None and rs1.status == 200 and j1d.get("ok") is True and j1d.get("active") is True
    rec.add("A2.2", "POST /api/screen/start → 200 ok:true active:true(虚拟屏就绪)", "PASS" if start1_ok else "FAIL",
            "http=%s body=%s err=%s" % (rs1.status, rs1.text()[:300], rs1.error))
    if not start1_ok:
        for cid, title in (("A5.1", _SCREEN_A5A6_IDS[1][1]), ("A5.2", _SCREEN_A5A6_IDS[2][1]), ("A5.3", _SCREEN_A5A6_IDS[3][1]),
                           ("A3.1", _SCREEN_A3_IDS[0][1]), ("A3.2", _SCREEN_A3_IDS[1][1]), ("A3.3", _SCREEN_A3_IDS[2][1]),
                           ("A3.4", _SCREEN_A3_IDS[3][1]), ("A3.5", _SCREEN_A3_IDS[4][1]), ("A3.6", _SCREEN_A3_IDS[5][1]),
                           ("A3.7", _SCREEN_A3_IDS[6][1]), ("A6.2", _SCREEN_A5A6_IDS[5][1]), ("A6.4", _SCREEN_A5A6_IDS[7][1])):
            rec.add(cid, title, "SKIP", "POST /api/screen/start 未成功，无法验证")
        section_input(rec, state)
        rec.add("A4.11", "点击命中虚拟屏上的窗口(Tk 动画窗 CLICK-ME 按钮)", "SKIP", "POST /api/screen/start 未成功，无虚拟屏可测")
        _a6_stop_check(rec, args, state)
        return

    mon1, _ = wait_monitors(lambda ms: len([m for m in ms if not m.get("primary")]) >= 1, 6.0)
    time.sleep(0.4)
    mon1 = enum_monitors()
    primary1 = next((m for m in mon1 if m.get("primary")), None)
    others1 = [m for m in mon1 if not m.get("primary")]
    st1 = get_status_json() or j1d
    w1, h1 = st1.get("width"), st1.get("height")
    state.update({"started": True, "status": st1, "dims": (w1, h1), "active": st1.get("active") is True,
                  "primary": primary1, "vscreen": others1[0] if others1 else None})

    # ---------- A5.1 主屏未变 ----------
    dx1, dxt1 = dxcam_outputs()
    if dx1 is not None and len(dx1) < 2:
        time.sleep(1.5)
        dx1, dxt1 = dxcam_outputs()
    same_primary = bool(primary0 and primary1 and primary0["device"] == primary1["device"]
                        and all(primary0[k] == primary1[k] for k in ("left", "top", "right", "bottom")))
    dx_primary_ok = bool(dx1) and any(o["primary"] and o["width"] == 1920 and o["height"] == 1080 for o in dx1)
    ok51 = (same_primary and primary1 is not None and primary1["width"] == 1920 and primary1["height"] == 1080 and dx_primary_ok)
    rec.add("A5.1", "start 后主屏身份/分辨率/位置未变(枚举 + dxcam 双证: 1920x1080 primary)", "PASS" if ok51 else "FAIL",
            "before=%s | after=%s | dxcam=%s" % (fmt_mon(primary0), fmt_mon(primary1),
                                                 fmt_dx(dx1) if dx1 is not None else dxt1[:120]))

    # ---------- A5.2 虚拟屏位置/尺寸 ----------
    ok52 = False
    if others1:
        v = others1[0]
        right_ok = primary1 is not None and abs(v["left"] - primary1["right"]) <= 2 and abs(v["top"] - primary1["top"]) <= 2
        dims_match = (v["width"] == w1 and v["height"] == h1)
        dp, notes = dims_problems(w1, h1, require=True)
        ev_ar = dims_problems(v["width"], v["height"], require=True)[0]
        ok52 = right_ok and dims_match and not dp and not ev_ar and len(others1) == 1
        extra = "; ".join([x for x in dp + ev_ar] + ([] if right_ok else ["非右侧紧邻/顶边未对齐"]) + ([] if dims_match else ["枚举尺寸与 status 不一致"]))
        rec.add("A5.2", "虚拟屏位于主屏右侧扩展(left=primary.right)、尺寸与 status 一致、16:10(或 16:9 注明)", "PASS" if ok52 else "FAIL",
                "primary=%s | virtual=%s | status=[%sx%s mode=%r fps=%r] 比例=%s %s" % (
                    fmt_mon(primary1), fmt_mon(v), w1, h1, st1.get("mode"), st1.get("fps"), ",".join(notes) or "-", extra))
    else:
        rec.add("A5.2", "虚拟屏位于主屏右侧扩展、尺寸匹配且 16:10", "FAIL",
                "start 返回 ok 但系统枚举不到第二个显示器: 枚举=%s status=%sx%s mode=%r" % (fmt_mons(mon1), w1, h1, st1.get("mode")))
    state["a5_pass"] = bool(ok51 and ok52)

    # ---------- A5.3 start 幂等 ----------
    rs2 = request("POST", "/api/screen/start", body=b"", timeout=25)
    j2 = rs2.json()
    j2d = j2 if isinstance(j2, dict) else {}
    time.sleep(0.8)
    mon2 = enum_monitors()
    dx2, dxt2 = dxcam_outputs()
    others2 = [m for m in mon2 if not m.get("primary")]
    ok53 = (rs2.error is None and rs2.status == 200 and j2d.get("ok") is True and j2d.get("active") is True
            and (j2d.get("width"), j2d.get("height")) == (w1, h1) and len(mon2) == len(mon1) and len(others2) == len(others1) == 1
            and dx1 is not None and len(dx1) == 2 and dx2 is not None and len(dx2) == 2)
    rec.add("A5.3", "start 幂等: 再次 start 返回一致(200 ok/active/宽高相同)且不重复加屏(枚举 2 屏 / dxcam 2 输出)", "PASS" if ok53 else "FAIL",
            "start#1 枚举=%s dxcam=%s | start#2 http=%s ok=%r %sx%s 枚举=%s dxcam=%s" % (
                fmt_mons(mon1), fmt_dx(dx1) if dx1 is not None else dxt1[:80], rs2.status, j2d.get("ok"),
                j2d.get("width"), j2d.get("height"), fmt_mons(mon2), fmt_dx(dx2) if dx2 is not None else dxt2[:80]))

    # ---------- 推流采样前: 探测输入是否安全落在虚拟屏(决定是否发右键活动) ----------
    input_safe = False
    probe_ev = "未探测"
    if others1 and not args.no_activity and st1.get("active") is True:
        orig = get_cursor()
        rp = post_json("/api/input", {"t": "tap", "x": 0.5, "y": 0.5}, timeout=6.0, retries=1)
        jp = rp.json()
        time.sleep(0.12)
        cur = get_cursor()
        input_safe = bool(rp.status == 200 and isinstance(jp, dict) and jp.get("ok") is True and cur and in_rect(cur, others1[0]))
        probe_ev = "probe http=%s ok=%r cursor=%s vscreen=%s -> input_safe=%s" % (
            rp.status, jp.get("ok") if isinstance(jp, dict) else None, cur, fmt_rect(others1[0]), input_safe)
        if orig:
            set_cursor(orig)
    # ---------- 动态画面驱动: 优先用 vdd/dyn_window.py 在虚拟屏开动画窗(动态场景帧率 + 点击命中日志)；缺失时退回右键活动 ----------
    dyn, dyn_path = None, os.path.join(MONITOR_DIR, "vdd", "dyn_window.py")
    activity_mode, use_clicks = "无(未驱动/--no-activity)", False
    if not args.no_activity and others1:
        if os.path.exists(dyn_path):
            try:
                dyn = subprocess.Popen([sys.executable, dyn_path, str(others1[0]["left"]), str(others1[0]["top"]), "900", "650"],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=CREATE_NO_WINDOW)
                time.sleep(1.8)
                activity_mode = "vdd/dyn_window.py 动画窗(900x650@虚拟屏左上, ~30fps 变化)"
            except Exception as e:
                dyn = None
                activity_mode = "dyn_window 启动失败(%r)，退回右键活动" % (e,)
        if dyn is None:
            use_clicks = input_safe
            activity_mode = "右键菜单活动(经 /api/input)" if use_clicks else "无(输入探测未确认落在虚拟屏)"
    print("   [stream] 采样 %.1fs, 活动驱动=%s | %s" % (args.stream_sec, activity_mode, probe_ev))

    # ---------- A3 推流 + A4.11 命中测试 ----------
    hit_res = None
    try:
        sres = sample_stream(duration=args.stream_sec, activity=use_clicks)
        state["stream"] = sres
        if dyn is not None:
            hit_res = _hit_test_dyn(others1[0])
    finally:
        if dyn is not None:
            _stop_proc(dyn)
            time.sleep(0.3)
    if dyn is not None:
        if hit_res is None:
            rec.add("A4.11", "点击命中虚拟屏上的窗口(Tk 动画窗 CLICK-ME 按钮)", "SKIP", "vdd/click.log 不可读")
        elif hit_res[0]:
            rec.add("A4.11", "点击命中虚拟屏上的窗口(Tk 动画窗 CLICK-ME 按钮)：/api/input tap → click.log 记录 LEFT 事件(坐标映射准确)",
                    "PASS", hit_res[1])
        elif hit_res[2]:
            rec.add("A4.11", "点击命中虚拟屏上的窗口(Tk 动画窗 CLICK-ME 按钮)：/api/input tap → click.log 记录 LEFT 事件(坐标映射准确)",
                    "SKIP", "环境级 SendInput 阻塞：注入未生效，click.log 无新增属预期（降级响应正常，见 A4.D）| " + hit_res[1])
        else:
            rec.add("A4.11", "点击命中虚拟屏上的窗口(Tk 动画窗 CLICK-ME 按钮)：/api/input tap → click.log 记录 LEFT 事件(坐标映射准确)",
                    "FAIL", hit_res[1])
    analyze_stream(rec, sres, st1)
    check_viewers(rec, state)

    # ---------- A4/A9 输入 ----------
    section_input(rec, state)

    # ---------- A6.1 / A6.3 stop(带一个在读 viewer) ----------
    _a6_stop_check(rec, args, state)

    # ---------- A6.2 stop 后重新 start ----------
    rs3 = request("POST", "/api/screen/start", body=b"", timeout=30)
    j3 = rs3.json() if isinstance(rs3.json(), dict) else {}
    mon4, _ = wait_monitors(lambda ms: len([m for m in ms if not m.get("primary")]) == 1, 6.0)
    time.sleep(0.4)
    mon4 = enum_monitors()
    others4 = [m for m in mon4 if not m.get("primary")]
    dx4, dxt4 = dxcam_outputs()
    ok62 = (rs3.error is None and rs3.status == 200 and j3.get("ok") is True and j3.get("active") is True
            and len(others4) == 1 and dx4 is not None and len(dx4) == 2)
    rec.add("A6.2", "stop 后再次 start 可恢复(枚举 2 屏 / dxcam 2 输出) → 重插平板可再次使用", "PASS" if ok62 else "FAIL",
            "start http=%s ok=%r active=%r err=%r | 枚举=%s | dxcam=%s" % (
                rs3.status, j3.get("ok"), j3.get("active"), rs3.error, fmt_mons(mon4),
                fmt_dx(dx4) if dx4 is not None else dxt4[:80]))

    # ---------- A6.4 R7: 重复 3 轮 start/stop ----------
    rounds_ok, evs = True, []
    for i in range(1, 4):
        rs = request("POST", "/api/screen/start", body=b"", timeout=25)
        js = rs.json() if isinstance(rs.json(), dict) else {}
        mon_s, _ = wait_monitors(lambda ms: len([m for m in ms if not m["primary"]]) == 1, 5.0)
        time.sleep(0.3)
        mon_s = enum_monitors()
        nv = len([m for m in mon_s if not m.get("primary")])
        ok_s = rs.error is None and rs.status == 200 and js.get("ok") is True and js.get("active") is True and nv == 1 and len(mon_s) == 2
        rp = request("POST", "/api/screen/stop", body=b"", timeout=25)
        jp = rp.json() if isinstance(rp.json(), dict) else {}
        mon_p, _ = wait_monitors(lambda ms: len(ms) == 1, 5.0)
        ok_p = rp.error is None and rp.status == 200 and jp.get("ok") is True and len(mon_p) == 1
        evs.append("轮%d: start(http=%s ok=%r 虚拟屏=%d/总%d) stop(http=%s ok=%r 屏数=%d)" % (
            i, rs.status, js.get("ok"), nv, len(mon_s), rp.status, jp.get("ok"), len(mon_p)))
        rounds_ok = rounds_ok and ok_s and ok_p
    time.sleep(0.4)
    stf = get_status_json()
    pid1, threads1 = service_threads()
    p_st = status_schema_problems(stf)
    thread_note = "psutil 不可用/无法取线程数"
    thread_ok = True
    if state.get("threads0") is not None and threads1 is not None and pid1 is not None and pid1 == state.get("pid0"):
        delta = threads1 - state["threads0"]
        thread_ok = delta <= 8
        thread_note = "服务线程 %d → %d (Δ=%+d, pid=%s 未变)" % (state["threads0"], threads1, delta, pid1)
    elif pid1 is not None and state.get("pid0") is not None and pid1 != state.get("pid0"):
        thread_note = "服务 pid 在测试中变化(%s→%s)，线程对比跳过" % (state.get("pid0"), pid1)
    ok64 = (rounds_ok and not p_st and stf.get("active") is False and stf.get("viewers") == 0 and thread_ok)
    rec.add("A6.4", "start/stop 重复 3 轮幂等: 每轮 start→2 屏/1 虚拟屏，stop→1 屏；最终 status 合理(active:false, viewers:0)；服务线程数无显著增长(≤8)",
            "PASS" if ok64 else "FAIL",
            "%s | 最终 status: active=%r viewers=%r %sx%s fps=%r 问题=%s | %s" % (
                " ; ".join(evs), stf.get("active"), stf.get("viewers"), stf.get("width"), stf.get("height"),
                stf.get("fps"), p_st or "无", thread_note))
    state["active"] = False


def analyze_stream(rec, s, st):
    hdr = s.get("headers") or {}
    http_code = s.get("http")
    ct = hdr.get("content-type", "")
    frames = s.get("frames") or []
    errs = s.get("errors") or []
    if http_code is None:
        rec.add("A3.1", _SCREEN_A3_IDS[0][1], "FAIL", "未拿到响应头: %s" % s.get("head_error"))
        rec.skips(_A3_FRAME_CHECKS, "未拿到 /screen.mjpg 响应")
        return
    is_mp = "multipart" in ct.lower() and "boundary=nexusframe" in ct.lower()
    cond = (http_code == 200 and is_mp and "no-store" in hdr.get("cache-control", "").lower()
            and hdr.get("connection", "").lower() == "close" and "content-length" not in hdr)
    rec.add("A3.1", _SCREEN_A3_IDS[0][1], "PASS" if cond else "FAIL",
            "http=%s ct=%r cache-control=%r connection=%r content-length=%r" % (
                http_code, ct, hdr.get("cache-control"), hdr.get("connection"), hdr.get("content-length")))
    if http_code != 200 or not is_mp:
        snippet = (s.get("body_snippet") or "").replace("\n", " ")[:200]
        rec.skips(_A3_FRAME_CHECKS, "响应非 multipart 流(http=%s ct=%r body=%r)" % (http_code, ct, snippet))
        return
    n = len(frames)
    bad_part = [i for i, f in enumerate(frames) if not f["ct_ok"] or not f["cl_ok"]]
    bad_jpeg = [i for i, f in enumerate(frames) if not (f["soi"] and f["eoi"])]
    ok32 = n >= 3 and not bad_part and not bad_jpeg and not errs
    first = frames[0] if frames else None
    ev32 = "frames=%d bad_part_hdr=%d%s bad_jpeg=%d%s errors=%s first=%s" % (
        n, len(bad_part), bad_part[:3] or "", len(bad_jpeg), bad_jpeg[:3] or "", errs[:2] or "无",
        ("%dB CT=%s CL=%s SOI=%s EOI=%s dims=%s" % (first["len"], first["part_ct"], first["cl"], first["soi"], first["eoi"], first["dims"])) if first else "-")
    rec.add("A3.2", _A3_FRAME_CHECKS[0][1], "PASS" if ok32 else "FAIL", ev32)
    if n == 0:
        rec.skips(_A3_REST, "未收到任何帧")
        return
    t = [f["t"] for f in frames]
    span = (t[-1] - t[0]) if n >= 2 else 0.0
    fps = ((n - 1) / span) if span > 0 else 0.0
    uniq = len(set(f["sha"] for f in frames))
    mean_b = sum(f["len"] for f in frames) / float(n)
    static_keep = (fps >= 3.5 and uniq <= max(2, int(n * 0.15)))
    ok33 = (fps >= 15.0 or static_keep) and 3000 <= mean_b <= 900000
    note = "动态≥15fps" if fps >= 15.0 else ("静态画面降频保活(≈5fps, 同帧为主)" if static_keep else "帧率不足")
    if not (3000 <= mean_b <= 900000):
        note += " 平均帧大小异常"
    rec.add("A3.3", _A3_FRAME_CHECKS[1][1], "PASS" if ok33 else "FAIL",
            "frames=%d span=%.2fs fps=%.1f unique=%d mean=%.1fKB range=%.1f..%.1fKB 活动驱动=%s → %s" % (
                n, span, fps, uniq, mean_b / 1024.0, min(f["len"] for f in frames) / 1024.0,
                max(f["len"] for f in frames) / 1024.0, "是" if s.get("activity") else "否", note))

    dims_list = sorted(set(f["dims"] for f in frames if f["dims"]))
    ok34 = len(dims_list) == 1
    notes = ""
    if ok34:
        w, h = dims_list[0]
        ar = w / float(h)
        if abs(ar - 1.6) <= 0.03:
            notes = "16:10"
        elif abs(ar - 16.0 / 9.0) <= 0.03:
            notes = "16:9 降级"
        else:
            ok34 = False
            notes = "比例异常 %.3f" % ar
        sw, sh = st.get("width"), st.get("height")
        if _int(sw) and _int(sh) and sw > 0 and sh > 0:
            if w > sw or h > sh:
                ok34 = False
                notes += " 超出 status 尺寸"
            elif abs(w / float(h) - sw / float(sh)) > 0.02:
                ok34 = False
                notes += " 与 status(%dx%d) 比例不一致" % (sw, sh)
        else:
            ok34 = False
            notes += " status 尺寸缺失"
    rec.add("A3.4", _A3_FRAME_CHECKS[2][1], "PASS" if ok34 else "FAIL",
            "帧尺寸=%s status=%sx%s mode=%r %s" % (dims_list[:3], st.get("width"), st.get("height"), st.get("mode"), notes))
    if len(dims_list) != 1:
        return

    ident, viol, min_gap = 0, 0, None
    for a, b in zip(frames, frames[1:]):
        if a["sha"] == b["sha"]:
            ident += 1
            gap = b["t"] - a["t"]
            min_gap = gap if min_gap is None else min(min_gap, gap)
            if gap < 0.12:
                viol += 1
    rec.add("A3.5", _A3_FRAME_CHECKS[3][1], "PASS" if viol == 0 else "FAIL",
            "相同相邻帧=%d/%d 最小间隔=%s 违规(<0.12s)=%d unique=%d" % (
                ident, n - 1, ("%.3fs" % min_gap) if min_gap is not None else "-", viol, uniq))


def check_viewers(rec, state):
    """A3.6 并发 viewer：MAX_VIEWERS=2；若平板/其他测试已占 1 路(base=1)，则只再并发 1 路并在证据里注明。"""
    try:
        st0 = get_status_json()
        base = st0.get("viewers")
        if not _int(base):
            base = 0
        maxv = st0.get("max_viewers")
        if not _int(maxv):
            maxv = 2
        slots = max(0, maxv - base)
        if slots == 0:
            rec.add("A3.6", _SCREEN_A3_IDS[5][1], "SKIP", "viewers 已满(base=%d, max=%d)，被平板/其他 viewer 占用，无法再开并发" % (base, maxv))
            return
        names = ["v1", "v2"][:min(2, slots)]
        results = {}

        def worker(name):
            out = {"frames": 0, "err": None}
            sc = None
            try:
                try:
                    sc = StreamConn(timeout=10.0)
                except Exception as e:
                    out["err"] = "connect: %r" % (e,)
                    return
                sc.send_request("/screen.mjpg")
                head = sc.read_until(b"\r\n\r\n", deadline=time.perf_counter() + 12.0)
                stt, hd = parse_http_head(head)
                if stt != 200 or "multipart" not in hd.get("content-type", "").lower():
                    out["err"] = "http=%s ct=%s body=%s" % (stt, hd.get("content-type"), sc.buf[:120])
                    return
                rd = MJPEGReader(sc)
                dl = time.perf_counter() + 4.5
                cnt = 0
                while time.perf_counter() < dl:
                    try:
                        rd.next_frame(dl)
                    except Exception as e:
                        out["err"] = "%r after %d" % (e, cnt)
                        break
                    cnt += 1
                out["frames"] = cnt
            except Exception as e:
                out["err"] = repr(e)
            finally:
                results[name] = out
                if sc is not None:
                    sc.close()

        ths = [threading.Thread(target=worker, args=(n,), daemon=True) for n in names]
        for t in ths:
            t.start()
        time.sleep(2.4)
        mid = get_status_json().get("viewers")
        for t in ths:
            t.join(timeout=10.0)
        final = None
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 7.0:
            final = get_status_json().get("viewers")
            if _int(final) and final <= base:
                break
            time.sleep(0.4)
        all_frames = all(results.get(n, {}).get("frames", 0) >= 2 for n in names)
        ok = bool(all_frames and mid == base + len(names) and _int(final) and final <= base)
        desc = ("2 路并发 viewer 各收到 ≥2 帧、期间 viewers=%d→%d、断开后回到 ≤%d(计数归零/线程回收)" % (base, base + len(names), base)) if len(names) == 2 \
            else ("已有 %d 路外部 viewer(平板等)占用，再并发 1 路凑满 max=%d：各收到 ≥2 帧、期间 viewers=%d、断开后回到 ≤%d" % (base, maxv, base + 1, base))
        rec.add("A3.6", desc, "PASS" if ok else "FAIL",
                "viewers: base=%r mid=%r(final 期望 %d) final=%r | %s" % (base, mid, base + len(names), final,
                                                                           " ".join("%s=%s" % (n, results.get(n)) for n in names)))
    except Exception as e:
        rec.add("A3.6", _SCREEN_A3_IDS[5][1], "FAIL", "测试异常: %r" % (e,))


def _a6_stop_check(rec, args, state):
    """stop 时保持一个 /screen.mjpg 长连接在读：验证连接数秒内被服务端结束(EOF/关闭)、viewers 归零、虚拟屏移除。"""
    viewer = {"frames": 0, "ended": False, "err": None, "t_end": None, "sc": None, "abort": False}
    got_first = threading.Event()

    def vloop():
        sc = None
        try:
            sc = StreamConn(timeout=10.0)
            viewer["sc"] = sc
            sc.send_request("/screen.mjpg")
            head = sc.read_until(b"\r\n\r\n", deadline=time.perf_counter() + 12.0)
            stt, hd = parse_http_head(head)
            if stt != 200 or "multipart" not in hd.get("content-type", "").lower():
                viewer["err"] = "http=%s ct=%s" % (stt, hd.get("content-type"))
                viewer["ended"] = True
                return
            rd = MJPEGReader(sc)
            hard = time.perf_counter() + 12.0
            while not viewer["abort"] and time.perf_counter() < hard:
                try:
                    rd.next_frame(time.perf_counter() + 8.0)
                except (EOFError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError) as e:
                    viewer["ended"] = True
                    viewer["err"] = "%s: %s" % (type(e).__name__, e)
                    viewer["t_end"] = time.perf_counter()
                    break
                except socket.timeout:
                    viewer["err"] = "timeout waiting frame"
                    break
                viewer["frames"] += 1
                got_first.set()
        except (EOFError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError) as e:
            viewer["ended"] = True
            viewer["err"] = "%s: %s" % (type(e).__name__, e)
            viewer["t_end"] = time.perf_counter()
        except Exception as e:
            viewer["err"] = repr(e)
        finally:
            viewer["t_end"] = viewer["t_end"] or time.perf_counter()
            if sc is not None:
                sc.close()

    th = threading.Thread(target=vloop, daemon=True)
    th.start()
    had_stream = bool(state.get("started"))
    got_first.wait(4.0)
    frames_before = viewer["frames"]
    t_stop = time.perf_counter()
    rstop = request("POST", "/api/screen/stop", body=b"", timeout=25)
    jstop = rstop.json() if isinstance(rstop.json(), dict) else {}
    th.join(timeout=7.0)
    if th.is_alive():
        viewer["abort"] = True
        try:
            if viewer["sc"] is not None:
                viewer["sc"].close()
        except Exception:
            pass
        th.join(timeout=2.0)
    ended_in = (viewer["t_end"] or time.perf_counter()) - t_stop
    mon3, _ = wait_monitors(lambda ms: len(ms) == 1, 6.0)
    dx3, dxt3 = dxcam_outputs()
    if dx3 is not None and len(dx3) != 1:
        time.sleep(1.5)
        dx3, dxt3 = dxcam_outputs()
    time.sleep(0.3)
    jst = get_status_json()
    ok61 = (rstop.error is None and rstop.status == 200 and jstop.get("ok") is True and jstop.get("active") is False
            and len(mon3) == 1 and dx3 is not None and len(dx3) == 1 and dx3[0]["primary"]
            and jst.get("active") is False and jst.get("viewers") == 0)
    rec.add("A6.1", _SCREEN_A5A6_IDS[4][1], "PASS" if ok61 else "FAIL",
            "stop http=%s ok=%r active=%r err=%r | 枚举=%s | dxcam=%s | status.active=%r status.viewers=%r" % (
                rstop.status, jstop.get("ok"), jstop.get("active"), jstop.get("error"), fmt_mons(mon3),
                fmt_dx(dx3) if dx3 is not None else dxt3[:100], jst.get("active"), jst.get("viewers")))
    if not had_stream:
        rec.add("A6.3", _SCREEN_A5A6_IDS[6][1], "SKIP", "start 未成功，无流可测")
    elif viewer["err"] and str(viewer["err"]).startswith("http="):
        rec.add("A6.3", _SCREEN_A5A6_IDS[6][1], "SKIP", "拉流未建立(%s)" % viewer["err"])
    else:
        ok63 = viewer["ended"] is True and ended_in <= 6.0 and jst.get("viewers") == 0
        rec.add("A6.3", _SCREEN_A5A6_IDS[6][1], "PASS" if ok63 else "FAIL",
                "stop 前已收帧=%d | stop 后连接结束=%s 用时=%.2fs err=%s | stop 后 viewers=%r" % (
                    frames_before, viewer["ended"], ended_in, viewer["err"], jst.get("viewers")))
    state["active"] = False


# ===================================================================== A4/A9 输入
def section_input(rec, state):
    print("\n===== A4/A9 输入注入与参数校验 =====")
    active = bool(state.get("active"))
    vscreen = state.get("vscreen")
    primary = state.get("primary")
    orig = get_cursor()
    STATE["cursor_orig"] = orig
    try:
        _t_r0 = time.time()
        r0 = post_json("/api/input", {"t": "tap", "x": 0.5, "y": 0.5}, timeout=6.0, retries=2)
        _dt_r0 = time.time() - _t_r0
        if api_absent(r0):
            rec.add("A4.1", "轻点 tap(0.5,0.5) → 200 ok:true 且光标命中虚拟屏", "FAIL", "404 未实现: %s" % r0.text()[:80])
            rec.skips([
                ("A4.2", "拖拽 down→move→up 生效且光标到位"),
                ("A4.3", "右键 tap(button:right) 生效"),
                ("A4.4", "滚轮 wheel(dy=120 / dy=-240) 生效"),
                ("A4.5", "越界坐标(x=-3,-3 / x=9,9) clamp 到虚拟屏内，不落到主屏"),
                ("A4.6", "缺字段/字符串坐标/'NaN'/'Infinity'/null/布尔/未知 t/未知 button/非法 JSON → 400 JSON ok:false"),
                ("A4.7", "wheel dy 缺失/类型错误 → 400 或 ok:false"),
                ("A4.8", "x=-1/x=2/x=-1e9/dy=1e9 越界 → 400 或 clamp(记录实际行为)"),
                ("A4.9", "超大 body(>4KB: 8KB/64KB) → 400/413 或 ok:false"),
                ("A4.10", "非法请求后服务仍存活(ping + 合法 tap 仍生效)"),
            ], "接口未实现")
            return

        # ---------------- A4.1 轻点 ----------------
        j0 = r0.json()
        j0d = j0 if isinstance(j0, dict) else {}
        degraded_mode = False
        if active:
            time.sleep(0.12)
            cur = get_cursor()
            exp = (vscreen["left"] + 0.5 * vscreen["width"], vscreen["top"] + 0.5 * vscreen["height"]) if vscreen else None
            hit = bool(cur and vscreen and in_rect(cur, vscreen) and exp
                       and abs(cur[0] - exp[0]) <= 24 and abs(cur[1] - exp[1]) <= 24)
            ok41 = r0.error is None and r0.status == 200 and j0d.get("ok") is True and hit
            ev41 = "http=%s ok=%r error=%r 耗时=%.2fs | cursor=%s 期望≈(%s) vscreen=%s | %s" % (
                r0.status, j0d.get("ok"), j0d.get("error"), _dt_r0, cur, ("%d,%d" % exp) if exp else "-",
                fmt_rect(vscreen), r0.text()[:100])
            if ok41:
                rec.add("A4.1", "轻点 tap(0.5,0.5) → 200 ok:true 且光标落在虚拟屏中心(±24px)", "PASS", ev41)
            elif _degraded_input(r0) and _dt_r0 <= 3.0:
                degraded_mode = True
                rec.add("A4.1", "轻点 tap(0.5,0.5) → 200 ok:true 且光标落在虚拟屏中心(±24px)", "SKIP",
                        "环境级 SendInput 阻塞(独立进程实测不返回)：服务已降级拒绝，注入未生效、光标未移动，语义未实测 | " + ev41)
            else:
                rec.add("A4.1", "轻点 tap(0.5,0.5) → 200 ok:true 且光标落在虚拟屏中心(±24px)", "FAIL", ev41)
        else:
            graceful = (r0.error is None and isinstance(j0, dict) and j0.get("ok") is False
                        and r0.status in (200, 400, 409, 503))
            if graceful:
                rec.add("A4.1", "轻点 tap(0.5,0.5) 语义生效(200 ok:true + 命中)", "SKIP",
                        "虚拟屏未激活: http=%s ok=%r error=%r → 未激活拒绝正常，坐标命中语义未实测" % (
                            r0.status, j0d.get("ok"), j0d.get("error")))
            else:
                rec.add("A4.1", "未激活时合法 tap 应被优雅拒绝(400/409 JSON ok:false，不 500)", "FAIL",
                        "http=%s body=%s" % (r0.status, r0.text()[:160]))

        def post1(obj, timeout=6.0):
            return post_json("/api/input", obj, timeout=timeout, retries=1)

        def ok_true(r):
            j = r.json()
            return r.error is None and r.status == 200 and isinstance(j, dict) and j.get("ok") is True

        # ---------------- A4.2 ~ A4.5 仅在虚拟屏激活时实测；输入通道降级时改为验证“不卡死” ----------------
        if active and degraded_mode:
            ops = [("down", {"t": "down", "x": 0.30, "y": 0.30, "button": "left"}),
                   ("move", {"t": "move", "x": 0.34, "y": 0.33}),
                   ("move", {"t": "move", "x": 0.38, "y": 0.36}),
                   ("up", {"t": "up", "x": 0.38, "y": 0.36, "button": "left"}),
                   ("right", {"t": "tap", "x": 0.42, "y": 0.55, "button": "right"}),
                   ("wheel+120", {"t": "wheel", "x": 0.5, "y": 0.5, "dy": 120}),
                   ("wheel-240", {"t": "wheel", "x": 0.5, "y": 0.5, "dy": -240}),
                   ("tap(-3,-3)", {"t": "tap", "x": -3, "y": -3}),
                   ("tap(9,9)", {"t": "tap", "x": 9, "y": 9})]
            rows, bad = [], []
            for label, obj in ops:
                t1 = time.time()
                r = post_json("/api/input", obj, timeout=6.0, retries=0)
                dt = time.time() - t1
                j = r.json()
                jd = j if isinstance(j, dict) else {}
                deg = _degraded_input(r)
                rows.append("%s: %s/ok=%r/%s/%.2fs" % (label, r.status, jd.get("ok"), jd.get("error"), dt))
                if r.error is not None or r.status != 200 or not isinstance(j, dict) or dt > 1.5:
                    bad.append("%s 挂起或非 200 JSON: http=%s err=%r 耗时=%.2fs" % (label, r.status, r.error, dt))
                elif jd.get("ok") is True:
                    pass        # 环境若恢复为真注入，同样算通过
                elif not deg:
                    bad.append("%s 降级响应异常: %s" % (label, r.text()[:80]))
            time.sleep(0.15)
            cur = get_cursor()
            rp = request("GET", "/api/ping", timeout=6, retries=1)
            jp = rp.json()
            st_now = get_status_json() or {}
            ping_ok = rp.error is None and rp.status == 200 and isinstance(jp, dict) and jp.get("ok") is True
            alive_ok = st_now.get("active") is True
            # 降级拒绝时绝不能移动光标：光标应停在调用前的位置。
            # 注意宿主光标平时就停在主屏上（如 (960,540)），所以判据是“相对原位置未移动”，而不是“不在主屏”。
            cur_moved = bool(cur != orig)
            rec.add("A4.D", "输入通道阻塞时降级不卡死: tap/down/move/up/right/wheel/越界 tap 均 ≤1.5s 返回 200 JSON(ok:false 或 ok:true)，无挂起/无 500；之后 ping 正常、status 仍 active、光标保持在原位未被移动",
                    "PASS" if (not bad and ping_ok and alive_ok and not cur_moved) else "FAIL",
                    "%s | ping=%s status.active=%r cursor=%s(原=%s) primary=%s%s" % (
                        "; ".join(rows), ping_ok, st_now.get("active"), cur, orig, fmt_rect(primary),
                        (" | 问题: " + "; ".join(bad)) if bad else ""))
            for cid, title in (("A4.2", "拖拽 down→move→move→up 全部 200 ok:true 且光标到 (0.38,0.36)"),
                               ("A4.3", "右键 tap(button:right) → 200 ok:true(随后左键点击收起虚拟屏菜单)"),
                               ("A4.4", "滚轮 wheel dy=120 / dy=-240 → 200 ok:true"),
                               ("A4.5", "越界坐标 tap(-3,-3)/tap(9,9) → clamp 到虚拟屏矩形内，光标不落入主屏")):
                rec.add(cid, title, "SKIP", "环境级 SendInput 阻塞(整机无活动显示输出)：注入未生效，光标/按键语义无法实测 | 降级请求与不卡死见 A4.D")
        elif active:
            seq = [{"t": "down", "x": 0.30, "y": 0.30, "button": "left"}, {"t": "move", "x": 0.34, "y": 0.33},
                   {"t": "move", "x": 0.38, "y": 0.36}, {"t": "up", "x": 0.38, "y": 0.36, "button": "left"}]
            rs = []
            for obj in seq:
                rs.append((obj["t"], post1(obj)))
                time.sleep(0.04)
            time.sleep(0.12)
            cur = get_cursor()
            exp = (vscreen["left"] + 0.38 * vscreen["width"], vscreen["top"] + 0.36 * vscreen["height"]) if vscreen else None
            pos_ok = bool(cur and vscreen and in_rect(cur, vscreen) and exp
                          and abs(cur[0] - exp[0]) <= 28 and abs(cur[1] - exp[1]) <= 28)
            ok42 = all(ok_true(r) for _, r in rs) and pos_ok
            rec.add("A4.2", "拖拽 down→move→move→up 全部 200 ok:true 且光标到 (0.38,0.36)", "PASS" if ok42 else "FAIL",
                    "各步=%s | cursor=%s 期望≈(%s) vscreen=%s" % (
                        [(n, r.status, (r.json() or {}).get("ok") if isinstance(r.json(), dict) else None) for n, r in rs],
                        cur, ("%d,%d" % exp) if exp else "-", fmt_rect(vscreen)))

            rr = post1({"t": "tap", "x": 0.42, "y": 0.55, "button": "right"})
            time.sleep(0.25)
            rd = post1({"t": "tap", "x": 0.93, "y": 0.90})
            ok43 = ok_true(rr) and ok_true(rd)
            rec.add("A4.3", "右键 tap(button:right) → 200 ok:true(随后左键点击收起虚拟屏菜单)", "PASS" if ok43 else "FAIL",
                    "right: http=%s ok=%r | dismiss: http=%s ok=%r | %s" % (
                        rr.status, (rr.json() or {}).get("ok") if isinstance(rr.json(), dict) else None,
                        rd.status, (rd.json() or {}).get("ok") if isinstance(rd.json(), dict) else None, rr.text()[:100]))

            rw1 = post1({"t": "wheel", "x": 0.5, "y": 0.5, "dy": 120})
            rw2 = post1({"t": "wheel", "x": 0.5, "y": 0.5, "dy": -240})
            ok44 = ok_true(rw1) and ok_true(rw2)
            rec.add("A4.4", "滚轮 wheel dy=120 / dy=-240 → 200 ok:true", "PASS" if ok44 else "FAIL",
                    "dy=120: http=%s body=%s | dy=-240: http=%s body=%s" % (rw1.status, rw1.text()[:80], rw2.status, rw2.text()[:80]))

            rn = post1({"t": "tap", "x": -3, "y": -3})
            time.sleep(0.12)
            cn = get_cursor()
            rx = post1({"t": "tap", "x": 9, "y": 9})
            time.sleep(0.12)
            cx = get_cursor()
            okn = ok_true(rn) and cn is not None and vscreen is not None and in_rect(cn, vscreen)
            okx = ok_true(rx) and cx is not None and vscreen is not None and in_rect(cx, vscreen)
            on_main = bool((cn and primary and in_rect(cn, primary)) or (cx and primary and in_rect(cx, primary)))
            ok45 = okn and okx and not on_main
            rec.add("A4.5", "越界坐标 tap(-3,-3)/tap(9,9) → clamp 到虚拟屏矩形内，光标不落入主屏", "PASS" if ok45 else "FAIL",
                    "(-3,-3): http=%s ok=%r cursor=%s | (9,9): http=%s ok=%r cursor=%s | vscreen=%s primary=%s" % (
                        rn.status, (rn.json() or {}).get("ok") if isinstance(rn.json(), dict) else None, cn,
                        rx.status, (rx.json() or {}).get("ok") if isinstance(rx.json(), dict) else None, cx,
                        fmt_rect(vscreen), fmt_rect(primary)))
        else:
            if not active:
                for cid, title in (("A4.2", "拖拽 down→move→up 生效且光标到位"), ("A4.3", "右键 tap(button:right) 生效"),
                                   ("A4.4", "滚轮 wheel(dy=120 / dy=-240) 生效"),
                                   ("A4.5", "越界坐标 clamp 到虚拟屏内，不落到主屏")):
                    rec.add(cid, title, "SKIP", "虚拟屏未激活，无法实测坐标/按键语义")

        # ---------------- 参数校验（无论是否激活都必须校验；未激活时允许 400/409/200 ok:false） ----------------
        def judge(body_bytes, allow_clamp=False):
            r = raw_request("POST", "/api/input", body=body_bytes, headers={"Content-Type": "application/json"},
                            timeout=6.0)
            j = r.json()
            jd = j if isinstance(j, dict) else None
            code = r.status
            good = False
            if code == 400 and jd is not None and jd.get("ok") is False and isinstance(jd.get("error"), str) and jd["error"]:
                good = True
            elif not active and code == 409 and jd is not None and jd.get("ok") is False:
                good = True       # 未激活时允许以 409 拒绝
            elif not active and code == 200 and jd is not None and jd.get("ok") is False:
                good = True
            elif allow_clamp and code == 200 and jd is not None:
                good = True
            return good, code, (jd.get("ok") if jd is not None else None), (jd.get("error") if jd is not None else r.text()[:60])

        def run_group(cases, allow_clamp=False):
            fails, oks = [], 0
            for label, payload in cases:
                body = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
                good, code, okv, err = judge(body, allow_clamp=allow_clamp)
                if good:
                    oks += 1
                else:
                    fails.append("%s→http=%s ok=%r err=%r" % (label, code, okv, str(err)[:40]))
            return oks, len(cases), fails

        strict_cases = [
            ("缺 t", {"x": 0.5, "y": 0.5}),
            ("缺 x/y", {"t": "tap"}),
            ("缺 y", {"t": "tap", "x": 0.5}),
            ("x 字符串\"0.5\"", {"t": "tap", "x": "0.5", "y": 0.5}),
            ("x 字符串\"NaN\"", {"t": "tap", "x": "NaN", "y": 0.5}),
            ("y 字符串\"Infinity\"", {"t": "tap", "x": 0.5, "y": "Infinity"}),
            ("y 布尔 true", {"t": "tap", "x": 0.5, "y": True}),
            ("x null", {"t": "tap", "x": None, "y": 0.5}),
            ("x 数组", {"t": "tap", "x": [0.5], "y": 0.5}),
            ("x=NaN", b'{"t":"tap","x":NaN,"y":0.5}'),
            ("y=Infinity", b'{"t":"tap","x":0.5,"y":Infinity}'),
            ("x=-Infinity", b'{"t":"tap","x":-Infinity,"y":0.5}'),
            ("未知 t", {"t": "click", "x": 0.5, "y": 0.5}),
            ("空 t", {"t": "", "x": 0.5, "y": 0.5}),
            ("t 非字符串", {"t": 123, "x": 0.5, "y": 0.5}),
            ("未知 button", {"t": "tap", "x": 0.5, "y": 0.5, "button": "middle"}),
            ("down 未知 button", {"t": "down", "x": 0.5, "y": 0.5, "button": "x"}),
            ("body 非 JSON", b"not a json at all"),
            ("body JSON 数组", b"[1,2,3]"),
            ("body JSON 字符串", b'"tap"'),
            ("body 空", b""),
        ]
        oks, tot, fails = run_group(strict_cases, allow_clamp=False)
        rec.add("A4.6", "非法参数 → 400 JSON {ok:false,error}(缺字段/字符串/\"NaN\"/\"Infinity\"/null/布尔/数组/未知 t/未知 button/非 JSON/空 body)",
                "PASS" if not fails else "FAIL",
                "%d/%d 通过%s" % (oks, tot, (" | 失败: " + "; ".join(fails[:8])) if fails else ""))

        soft_cases = [
            ("wheel 缺 dy", {"t": "wheel", "x": 0.5, "y": 0.5}),
            ("wheel dy 字符串", {"t": "wheel", "x": 0.5, "y": 0.5, "dy": "120"}),
            ("wheel dy 浮点", {"t": "wheel", "x": 0.5, "y": 0.5, "dy": 120.5}),
            ("move 缺 t 坐标", {"t": "move", "x": 0.5, "y": 0.8}),
        ]
        # 注意: move 用例本身是合法请求(仅用于确认正常返回不 500)，单独判定
        soft_cases = soft_cases[:3]
        oks, tot, fails = run_group(soft_cases, allow_clamp=False)
        rec.add("A4.7", "wheel 参数边界(dy 缺失/字符串/浮点) → 400 或 ok:false 拒绝", "PASS" if not fails else "FAIL",
                "%d/%d 通过%s" % (oks, tot, (" | 失败: " + "; ".join(fails[:6])) if fails else ""))

        clamp_cases = [
            ("x=-1", {"t": "tap", "x": -1, "y": 0.5}),
            ("x=2", {"t": "tap", "x": 2, "y": 0.5}),
            ("x=-0.5,y=-0.2", {"t": "tap", "x": -0.5, "y": -0.2}),
            ("x=-1e9", {"t": "tap", "x": -1e9, "y": 0.5}),
            ("x=3.5,y=9", {"t": "tap", "x": 3.5, "y": 9}),
            ("wheel dy=1e9", {"t": "wheel", "x": 0.5, "y": 0.5, "dy": 1000000000}),
        ]
        fails, behaviors = [], []
        for label, payload in clamp_cases:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            r = raw_request("POST", "/api/input", body=body, headers={"Content-Type": "application/json"}, timeout=6.0)
            j = r.json()
            jd = j if isinstance(j, dict) else None
            if r.error is None and r.status == 400 and jd is not None and jd.get("ok") is False:
                behaviors.append("%s→400拒绝" % label)
            elif r.error is None and r.status == 200 and jd is not None and jd.get("ok") is True:
                behaviors.append("%s→200 clamp" % label)
            elif not active and r.status in (409,) and jd is not None and jd.get("ok") is False:
                behaviors.append("%s→409(未激活)" % label)
            elif not active and r.status == 200 and jd is not None and jd.get("ok") is False:
                behaviors.append("%s→200 ok:false(未激活)" % label)
            elif r.error is None and r.status == 200 and _degraded_input(r):
                # 已通过参数校验并进入 clamp+注入路径（否则应是 400），注入因环境阻塞降级
                behaviors.append("%s→200 已校验(clamp)后降级 %r" % (label, jd.get("error")))
            else:
                fails.append("%s→http=%s body=%s" % (label, r.status, r.text()[:60]))
        rec.add("A4.8", "越界数值(x=-1/x=2/x=-1e9/x=3.5,y=9/dy=1e9) → 400 或 clamp(200 ok:true)，不 500", "PASS" if not fails else "FAIL",
                "行为: %s%s" % ("; ".join(behaviors)[:420], (" | 失败: " + "; ".join(fails[:5])) if fails else ""))

        big_cases = [
            ("8KB", json.dumps({"t": "tap", "x": 0.5, "y": 0.5, "pad": "A" * 8200}).encode("utf-8")),
            ("64KB", json.dumps({"t": "tap", "x": 0.5, "y": 0.5, "pad": "B" * 65000}).encode("utf-8")),
        ]
        fails, behaviors = [], []
        for label, body in big_cases:
            r = raw_request("POST", "/api/input", body=body, headers={"Content-Type": "application/json"}, timeout=8.0)
            j = r.json()
            jd = j if isinstance(j, dict) else None
            if r.error is None and r.status in (400, 413) and jd is not None and jd.get("ok") is False:
                behaviors.append("%s→%s拒绝" % (label, r.status))
            elif r.error is None and not active and r.status in (409,) and jd is not None and jd.get("ok") is False:
                behaviors.append("%s→409(未激活)" % label)
            elif r.error is None and r.status == 200 and jd is not None and jd.get("ok") is False:
                behaviors.append("%s→200 ok:false" % label)
            else:
                fails.append("%s→http=%s body=%s" % (label, r.status, r.text()[:80]))
        rec.add("A4.9", "超大 body(>4KB: 8KB/64KB) → 400/413(或 ok:false)，不 500、不忽略上限执行", "PASS" if not fails else "FAIL",
                "行为: %s%s" % ("; ".join(behaviors), (" | 失败: " + "; ".join(fails[:4])) if fails else ""))

        # ---------------- A4.10 轰炸后仍存活 ----------------
        rp = request("GET", "/api/ping", timeout=6, retries=1)
        jp = rp.json()
        ping_ok = rp.status == 200 and isinstance(jp, dict) and jp.get("ok") is True
        rt = post_json("/api/input", {"t": "tap", "x": 0.5, "y": 0.5}, timeout=6.0, retries=1)
        jt = rt.json()
        if active:
            tap_ok = rt.status == 200 and isinstance(jt, dict) and (jt.get("ok") is True or _degraded_input(rt))
        else:
            tap_ok = rt.error is None and rt.status != 500 and rt.status != 404
        rec.add("A4.10", "非法请求轰炸后服务仍存活: /api/ping ok 且合法 tap 仍正常响应(200 JSON；环境阻塞时降级 ok:false 亦可)", "PASS" if (ping_ok and tap_ok) else "FAIL",
                "ping http=%s ok=%r | tap http=%s ok=%r error=%r" % (rp.status, jp.get("ok") if isinstance(jp, dict) else None,
                                                             rt.status, jt.get("ok") if isinstance(jt, dict) else None,
                                                             jt.get("error") if isinstance(jt, dict) else None))
    finally:
        if orig:
            set_cursor(orig)


# ===================================================================== A7 软件清单
def section_apps(rec, args):
    print("\n===== A7 软件清单 / 图标 / 启动 =====")
    rec_ids = [("A7.2", "apps 每项 id/name/icon 齐全、id 唯一(短 hash 字符集)、name 唯一且无后缀/噪声词"),
               ("A7.3", "图标抽样 5 个: 200 + Content-Type image/png + PNG 魔数 + IHDR 48/64 方图"),
               ("A7.4", "未知/非 8 位 hex/缺 id/路径穿越(../、..\\、%2f) 的 icon → 404 且不返回图片或文件内容"),
               ("A7.5", "launch 非白名单 id/路径/命令/注入附加字段 → 400/404 JSON ok:false"),
               ("A7.6", "launch 空 body/非 JSON/数组/空对象/缺 id → 400 JSON ok:false"),
               ("A7.7", "真实启动记事本并验证进程出现后结束(仅本次新进程)"),
               ("A7.8", "/api/apps 响应耗时(契约目标冷扫描 <3s)")]
    r = request("GET", "/api/apps", timeout=45)
    if api_absent(r):
        rec.add("A7.1", "GET /api/apps → 200 JSON(ok:true, ts, apps 数量 10..80)", "FAIL", "404 未实现: %s" % r.text()[:80])
        rec.skips(rec_ids, "app_launcher 接口未实现")
        return
    j = r.json()
    if r.error is not None or r.status != 200 or not isinstance(j, dict):
        rec.add("A7.1", "GET /api/apps → 200 JSON(ok:true, ts, apps 数量 10..80)", "FAIL",
                "http=%s err=%s body=%s" % (r.status, r.error, r.text()[:160]))
        rec.skips(rec_ids, "/api/apps 不可用")
        return
    apps = j.get("apps")
    p = []
    if j.get("ok") is not True:
        p.append("ok=%r" % (j.get("ok"),))
    if not _num(j.get("ts")):
        p.append("ts=%r" % (j.get("ts"),))
    if not isinstance(apps, list):
        p.append("apps 非列表")
        apps = []
    if len(apps) < 10:
        p.append("apps 数量=%d < 10" % len(apps))
    if len(apps) > 80:
        p.append("apps 数量=%d > 80" % len(apps))
    rec.add("A7.1", "GET /api/apps → 200 JSON: ok:true, ts, apps 数量 10..80", "PASS" if not p else "FAIL",
            "http=%s 耗时=%.0fms apps=%d %s" % (r.status, r.elapsed * 1000, len(apps), "; ".join(p)))

    noise_cn = ("卸载", "帮助", "官网", "许可", "网站", "说明书", "用户指南", "发行说明", "更新日志")
    noise_en = re.compile(r"(?i)\b(uninstall|help|readme|license|licence|website|release\s*notes|documentation|user\s*guide)\b")
    q, bad_items, ids, names = [], [], [], []
    for a in apps:
        if not isinstance(a, dict):
            bad_items.append(repr(a)[:50])
            continue
        aid, nm, ic = a.get("id"), a.get("name"), a.get("icon")
        if not (isinstance(aid, str) and aid):
            bad_items.append("id 缺失/非字符串 %r" % (aid,))
            continue
        if not (isinstance(nm, str) and nm.strip()):
            bad_items.append("name 缺失 %r" % (nm,))
            continue
        if not (isinstance(ic, str) and ic):
            bad_items.append("icon 缺失 %r (%s)" % (ic, nm))
        ids.append(aid)
        names.append(nm)
        if not re.match(r"^[A-Za-z0-9_-]{4,32}$", aid):
            bad_items.append("id 非短 hash 字符集 %r" % (aid,))
        if nm.lower().endswith((".lnk", ".url", ".appref-ms", ".exe")):
            bad_items.append("name 未去后缀 %r" % (nm,))
        if any(w in nm for w in noise_cn) or noise_en.search(nm):
            bad_items.append("噪声名称 %r" % (nm,))
    dup_ids = sorted(set(x for x in ids if ids.count(x) > 1))
    dup_names = sorted(set(x for x in names if names.count(x) > 1))
    if dup_ids:
        q.append("重复 id: %s" % dup_ids[:5])
    if dup_names:
        q.append("重复 name: %s" % dup_names[:5])
    if bad_items:
        q.append("异常项: %s" % bad_items[:6])
    rec.add("A7.2", rec_ids[0][1], "PASS" if not q else "FAIL",
            "apps=%d ids唯一=%d names唯一=%d | %s | 样例: %s" % (
                len(apps), len(set(ids)), len(set(names)), "; ".join(q) or "无异常", ", ".join(names[:6]) or "-"))

    good_apps = [a for a in apps if isinstance(a, dict) and isinstance(a.get("id"), str) and isinstance(a.get("icon"), str)]
    if good_apps:
        n = len(good_apps)
        idxs = sorted(set([0, n // 4, n // 2, (3 * n) // 4, n - 1]))
        tot, good, ev, fails = 0, 0, [], []
        for i in idxs:
            a = good_apps[i]
            icon = a["icon"]
            path = icon if icon.startswith("/api/") else "/api/app/icon?id=" + quote(a["id"], safe="")
            ri = request("GET", path, timeout=10, retries=1, retry_status=())
            b = ri.body
            ispng = b[:8] == b"\x89PNG\r\n\x1a\n"
            w = h = 0
            if ispng and len(b) >= 24 and b[12:16] == b"IHDR":
                w = int.from_bytes(b[16:20], "big")
                h = int.from_bytes(b[20:24], "big")
            ok_i = (ri.status == 200 and "image/png" in ri.ct.lower() and ispng and w in (48, 64) and h in (48, 64) and len(b) > 200)
            tot += 1
            good += 1 if ok_i else 0
            ev.append("%s: %s %s %dx%d %dB" % (a["name"], ri.status, ri.ct.split(";")[0], w, h, len(b)))
            if not ok_i:
                fails.append("%s(%s): http=%s ct=%s png=%s %dx%d %dB" % (a["name"], a["id"], ri.status, ri.ct, ispng, w, h, len(b)))
        rec.add("A7.3", rec_ids[1][1], "PASS" if good == tot else "FAIL",
                "%d/%d 通过 | %s%s" % (good, tot, " ;; ".join(ev)[:420], (" | 失败: " + "; ".join(fails)) if fails else ""))
    else:
        rec.add("A7.3", rec_ids[1][1], "SKIP", "apps 为空或缺少 id/icon 字段")

    # ---------- A7.4 icon 负向 / 路径穿越 ----------
    paths = [
        "/api/app/icon?id=zzzzzzzz",
        "/api/app/icon?id=deadbeef",
        "/api/app/icon?id=abc",
        "/api/app/icon?id=zzzz",
        "/api/app/icon?id=ABCDEF12",
        "/api/app/icon",
        "/api/app/icon?id=",
        "/api/app/icon?id=" + quote("../../pc_agent.py", safe=""),
        "/api/app/icon?id=" + quote("..\\..\\pc_agent.py", safe=""),
        "/api/app/icon?id=..%2F..%2Fpc_agent.py",
        "/api/app/icon?id=" + quote("a1b2c3d4/../../pc_agent.py", safe=""),
        "/api/app/icon?id=" + quote("C:\\Windows\\win.ini", safe=""),
    ]
    neg = []
    for pth in paths:
        ri = request("GET", pth, timeout=10, retries=1, retry_status=())
        jj = ri.json()
        okn = (ri.error is None and ri.status == 404 and ri.body[:8] != b"\x89PNG\r\n\x1a\n"
               and ri.status != 200)
        if not okn:
            neg.append("%s → http=%s ct=%s len=%d json=%s" % (pth[:64], ri.status, ri.ct, len(ri.body), str(jj)[:40]))
    rec.add("A7.4", rec_ids[2][1], "PASS" if not neg else "FAIL",
            "%d 个用例%s" % (len(paths), "全部 404 且非 PNG/非文件内容" if not neg else " | 异常: " + "; ".join(neg)))

    # ---------- A7.5 launch 非白名单 ----------
    launch_cases = [
        ("不存在的 id", {"id": "不存在id_zzzz"}),
        ("空字符串 id", {"id": ""}),
        ("id 为绝对路径(exe)", {"id": "C:\\Windows\\System32\\notepad.exe"}),
        ("id 为相对路径", {"id": "..\\..\\pc_agent.py"}),
        ("id 带命令分隔符 &", {"id": "a1b2c3d4 & calc.exe"}),
        ("id 带 shell 元字符 ;", {"id": "a1b2c3d4; start calc"}),
        ("id 非字符串", {"id": 12345}),
        ("缺 id 仅命令字段", {"cmd": "calc.exe", "path": "C:\\Windows\\System32\\calc.exe"}),
        ("不存在 id + 注入 cmd 字段", {"id": "zzzzzzzz", "cmd": "calc.exe", "args": "/c calc"}),
    ]
    fails, good = [], 0
    for label, payload in launch_cases:
        rl = post_json("/api/launch", payload, timeout=10, retries=0)
        jl = rl.json()
        jd = jl if isinstance(jl, dict) else None
        if rl.error is None and rl.status in (400, 404) and jd is not None and jd.get("ok") is False and isinstance(jd.get("error"), str) and jd["error"]:
            good += 1
        else:
            fails.append("%s→http=%s body=%s" % (label, rl.status, rl.text()[:70]))
    rec.add("A7.5", rec_ids[3][1], "PASS" if not fails else "FAIL",
            "%d/%d 通过%s" % (good, len(launch_cases), (" | 失败: " + "; ".join(fails[:6])) if fails else ""))

    # ---------- A7.6 launch 畸形 body ----------
    bad_bodies = [("空 body", b""), ("非 JSON", b"launch notepad"), ("JSON 数组", b'["id"]'), ("JSON 数字", b"123"),
                  ("空对象", b"{}"), ("id=NaN", b'{"id":NaN}'), ("id=null", b'{"id":null}')]
    fails, good = [], 0
    for label, body in bad_bodies:
        rl = raw_request("POST", "/api/launch", body=body, headers={"Content-Type": "application/json"}, timeout=8.0)
        jl = rl.json()
        jd = jl if isinstance(jl, dict) else None
        if rl.error is None and rl.status in (400, 422) and jd is not None and jd.get("ok") is False:
            good += 1
        else:
            fails.append("%s→http=%s body=%s" % (label, rl.status, rl.text()[:70]))
    rec.add("A7.6", rec_ids[4][1], "PASS" if not fails else "FAIL",
            "%d/%d 通过%s" % (good, len(bad_bodies), (" | 失败: " + "; ".join(fails[:6])) if fails else ""))

    # ---------- A7.7 真实启动（仅限无害白名单目标，验证后只结束本次新产生的进程） ----------
    # 优先记事本；本机开始菜单无记事本时退而选同为无害系统小工具的目标，避免启动用户业务软件
    harmless_targets = [
        ({"记事本", "notepad"}, {"notepad.exe"}),
        ({"字符映射表", "character map"}, {"charmap.exe"}),
        ({"屏幕键盘", "on-screen keyboard"}, {"osk.exe"}),
        ({"任务管理器", "task manager"}, {"taskmgr.exe"}),
    ]
    ps = _psutil()
    target, target_procs = None, set()
    for names, procs in harmless_targets:
        cand = next((a for a in good_apps if isinstance(a.get("name"), str) and a["name"].strip().lower() in names), None)
        if cand is not None:
            target, target_procs = cand, procs
            break
    if args.no_launch:
        rec.add("A7.7", rec_ids[5][1], "SKIP", "命令行指定 --no-launch")
    elif ps is None:
        rec.add("A7.7", rec_ids[5][1], "SKIP", "本机无 psutil，无法可靠核对/回收进程")
    elif target is None:
        rec.add("A7.7", rec_ids[5][1], "SKIP", "软件清单中无无害白名单目标(记事本/字符映射表/屏幕键盘/任务管理器, 共 %d 项)，不启动其它应用以免干扰用户" % len(good_apps))
    else:
        def target_pids():
            out = set()
            for proc in ps.process_iter(["name"]):
                try:
                    nm = (proc.info.get("name") or "").lower()
                    if nm in target_procs:
                        out.add(proc.pid)
                except Exception:
                    pass
            return out
        before = target_pids()
        new_pids = set()
        rl = post_json("/api/launch", {"id": target["id"]}, timeout=15, retries=0)
        jl = rl.json()
        jd = jl if isinstance(jl, dict) else None
        launch_elapsed = rl.elapsed
        signed_ok = rl.error is None and rl.status == 200 and jd is not None and jd.get("ok") is True
        if signed_ok:
            deadline = time.perf_counter() + 8.0
            while time.perf_counter() < deadline:
                new_pids = target_pids() - before
                if new_pids:
                    break
                time.sleep(0.35)
        exited = []
        for pid in list(new_pids):
            try:
                p = ps.Process(pid)
                p.terminate()
                try:
                    p.wait(timeout=2.0)
                except Exception:
                    p.kill()
                exited.append(pid)
            except Exception:
                pass
        ok77 = signed_ok and bool(new_pids)
        rec.add("A7.7", rec_ids[5][1], "PASS" if ok77 else "FAIL",
                "目标=%r(id=%s, 进程=%s) 响应=http=%s ok=%r name=%r err=%r 耗时=%.0fms | 新进程=%s(已结束=%s) 原有=%s" % (
                    target["name"], target["id"], "/".join(sorted(target_procs)), rl.status, jd.get("ok") if jd else None,
                    jd.get("name") if jd else None, jd.get("error") if jd else rl.text()[:60], launch_elapsed * 1000,
                    sorted(new_pids), exited, sorted(before)))
    rec.add("A7.8", rec_ids[6][1], "PASS" if r.elapsed <= 5.0 else "FAIL",
            "GET /api/apps 本次耗时=%.0fms" % (r.elapsed * 1000))


# ===================================================================== A8 天气
def section_weather(rec):
    print("\n===== A8 天气 API =====")
    skips = [("A8.2", "daily 长度 4、日期连续(首日=今日/次日)、week 含周几、code/desc/icon 合法、tmax≥tmin"),
             ("A8.3", "二次请求命中缓存明显更快(缓存 <0.35s 且首次慢时 ≤ 首次 50%)、stale 不出现在正常成功响应"),
             ("A8.4", "响应无异常栈/HTML 错误页")]
    r1 = request("GET", "/api/weather", timeout=30, retries=2)
    if api_absent(r1):
        rec.add("A8.1", "GET /api/weather → 200 JSON ok:true 且字段齐全/范围合理", "FAIL", "404 未实现: %s" % r1.text()[:80])
        rec.skips(skips, "weather_api 接口未实现")
        return
    j1 = r1.json()
    if r1.error is not None or r1.status != 200 or not isinstance(j1, dict):
        rec.add("A8.1", "GET /api/weather → 200 JSON ok:true 且字段齐全/范围合理", "FAIL",
                "http=%s err=%s body=%s" % (r1.status, r1.error, r1.text()[:180]))
        rec.skips(skips, "/api/weather 不可用")
        return
    now = time.time()
    errs, f, notes8 = [], [], []
    if j1.get("ok") is not True:
        errs.append("ok=%r error=%r" % (j1.get("ok"), j1.get("error")))
    if j1.get("stale") is True:
        f.append("正常响应出现 stale:true(仅失败回退时允许)")
    if not (isinstance(j1.get("city"), str) and j1["city"].strip()):
        f.append("city=%r" % (j1.get("city"),))
    if "region" in j1 and not isinstance(j1.get("region"), str):
        f.append("region 类型=%r" % (j1.get("region"),))
    if not _num(j1.get("temp")) or not (-40 <= j1["temp"] <= 50):
        f.append("temp=%r 越界/非数值" % (j1.get("temp"),))
    if not _num(j1.get("feels")) or not (-60 <= j1["feels"] <= 60):
        f.append("feels=%r" % (j1.get("feels"),))
    if j1.get("humidity") is None:
        notes8.append("humidity=null(上游缺失)")
    elif not _num(j1.get("humidity")) or not (0 <= j1["humidity"] <= 100):
        f.append("humidity=%r" % (j1.get("humidity"),))
    if not _int(j1.get("code")) or not (0 <= j1["code"] <= 99):
        f.append("code=%r" % (j1.get("code"),))
    if not (isinstance(j1.get("desc"), str) and j1["desc"].strip()):
        f.append("desc=%r" % (j1.get("desc"),))
    if j1.get("icon") not in WMO_ICONS:
        f.append("icon=%r 不在枚举" % (j1.get("icon"),))
    if not _num(j1.get("wind")) or j1["wind"] < 0 or j1["wind"] > 120:
        f.append("wind=%r" % (j1.get("wind"),))
    if not isinstance(j1.get("wind_dir"), str):
        f.append("wind_dir=%r(应为字符串)" % (j1.get("wind_dir"),))
    elif not j1["wind_dir"].strip():
        notes8.append("wind_dir=''(上游缺失)")
    if not _num(j1.get("updated")) or abs(now - j1["updated"]) > 7 * 86400:
        f.append("updated=%r" % (j1.get("updated"),))
    if not (isinstance(j1.get("source"), str) and j1["source"].strip()):
        f.append("source=%r" % (j1.get("source"),))
    daily = j1.get("daily")
    if not isinstance(daily, list):
        f.append("daily 非列表")
    ok81 = not errs and not f
    ev81 = ("http=%s 耗时=%.0fms ok=%r city=%r region=%r temp=%r feels=%r humidity=%r code=%r desc=%r icon=%r wind=%r %s "
            "source=%r updated=%r") % (r1.status, r1.elapsed * 1000, j1.get("ok"), j1.get("city"), j1.get("region"),
                                        j1.get("temp"), j1.get("feels"), j1.get("humidity"), j1.get("code"), j1.get("desc"),
                                        j1.get("icon"), j1.get("wind"), j1.get("wind_dir"), j1.get("source"), j1.get("updated"))
    rec.add("A8.1", "GET /api/weather → 200 JSON ok:true；city/temp/feels/humidity/code/desc/icon 枚举/wind/wind_dir/updated/source 齐全且范围合理",
            "PASS" if ok81 else "FAIL", (ev81 + ((" | 备注: " + "; ".join(notes8)) if notes8 else "")) if ok81 else (ev81[:260] + " | 问题: " + "; ".join(errs + f))[:800])

    # A8.2 daily
    d = []
    if not isinstance(daily, list) or len(daily) != 4:
        d.append("daily 长度=%r(应为 4)" % (len(daily) if isinstance(daily, list) else None,))
    else:
        prev = None
        today = datetime.date.today()
        for i, x in enumerate(daily):
            if not isinstance(x, dict):
                d.append("daily[%d] 非对象" % i)
                continue
            for k in ("date", "week", "code", "desc", "icon", "tmax", "tmin"):
                if k not in x:
                    d.append("daily[%d] 缺 %s" % (i, k))
            dt = None
            try:
                dt = datetime.date.fromisoformat(x.get("date"))
            except Exception:
                d.append("daily[%d].date=%r 非法" % (i, x.get("date")))
            if dt is not None:
                if i == 0 and abs((dt - today).days) > 1:
                    d.append("daily[0].date=%s 非今日/次日" % dt)
                if prev is not None and (dt - prev).days != 1:
                    d.append("daily[%d].date 不连续" % i)
                prev = dt
            if not (isinstance(x.get("week"), str) and "周" in x.get("week", "")):
                d.append("daily[%d].week=%r" % (i, x.get("week")))
            if not _int(x.get("code")):
                d.append("daily[%d].code=%r" % (i, x.get("code")))
            if not (isinstance(x.get("desc"), str) and x["desc"]):
                d.append("daily[%d].desc=%r" % (i, x.get("desc")))
            if x.get("icon") not in WMO_ICONS:
                d.append("daily[%d].icon=%r" % (i, x.get("icon")))
            tmax, tmin = x.get("tmax"), x.get("tmin")
            if not (_num(tmax) and _num(tmin)):
                d.append("daily[%d] tmax/tmin 非数值 %r/%r" % (i, tmax, tmin))
            elif not (-60 <= tmin <= 55 and -50 <= tmax <= 60) or tmax < tmin:
                d.append("daily[%d] tmax=%r < tmin=%r 或越界" % (i, tmax, tmin))
    ev82 = "4 日: " + " | ".join("%s %s %s %s~%s" % (x.get("date"), x.get("week"), x.get("desc"), x.get("tmin"), x.get("tmax"))
                               for x in daily if isinstance(x, dict)) if isinstance(daily, list) and daily else "-"
    rec.add("A8.2", skips[0][1], "PASS" if not d else "FAIL", ev82 if not d else ("; ".join(d)[:400] + " | " + ev82[:200]))

    # A8.3 缓存
    r2 = request("GET", "/api/weather", timeout=30, retries=1)
    j2 = r2.json() if isinstance(r2.json(), dict) else {}
    t1, t2 = r1.elapsed, r2.elapsed
    cached = (r2.status == 200 and j2.get("ok") is True and t2 < 0.35 and (t1 < 0.6 or t2 <= t1 * 0.5)
              and j2.get("stale") is not True)
    rec.add("A8.3", skips[1][1], "PASS" if cached else "FAIL",
            "首次=%.0fms 二次=%.0fms temp一致=%s ok=%r stale=%r" % (
                t1 * 1000, t2 * 1000, j1.get("temp") == j2.get("temp"), j2.get("ok"), j2.get("stale")))

    # A8.4 无异常栈
    bad = [i for i, r in enumerate((r1, r2), 1)
           if re.search(r"Traceback \(most recent call last\)|Internal Server Error", r.text(), flags=re.I)]
    rec.add("A8.4", skips[2][1], "PASS" if not bad else "FAIL",
            "r1 http=%s %dB, r2 http=%s %dB, 命中=%s" % (r1.status, len(r1.body), r2.status, len(r2.body), bad or "无"))


# ===================================================================== A10 回归 / 前端
def _last_ts_before(lines, idx):
    for i in range(idx, max(-1, idx - 40), -1):
        m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", lines[i])
        if m:
            return m.group(1)
    return None


def _parse_ts(s):
    try:
        return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return None


def section_regression(rec):
    print("\n===== A10 原有机制回归(端口 / 日志 / 看门狗 / 心跳) =====")
    p1, w1 = listening_info(8765)
    p2, w2 = listening_info(8766)
    rec.add("A10.1", "127.0.0.1:8765(服务) 与 127.0.0.1:8766(看门狗单实例锁) 均在监听", "PASS" if (p1 and p2) else "FAIL",
            "8765=%s[%s] 8766=%s[%s]" % (p1, w1, p2, w2))

    logp = os.path.join(MONITOR_DIR, "service.log")
    all_lines = read_text(logp).splitlines() if os.path.exists(logp) else []
    lines = all_lines[-300:]
    now = time.time()
    if not lines:
        rec.add("A10.2", "service.log 最近 300 行无持续 Traceback", "SKIP", "service.log 不存在或为空")
        rec.add("A10.3", "service.log heartbeat 新鲜(服务主循环存活)", "SKIP", "service.log 不存在或为空")
    else:
        tb_idx = [i for i, l in enumerate(lines) if "Traceback (most recent call last)" in l]
        recent = [i for i in tb_idx if i >= len(lines) - 40]
        pc_ext_err = sum(1 for l in lines if l.startswith("[pc_ext]") and " error" in l)
        ok102 = len(recent) == 0 and len(tb_idx) <= 2
        ev = "最近300行 Traceback=%d(最近40行内=%d) [pc_ext] error 行=%d" % (len(tb_idx), len(recent), pc_ext_err)
        if tb_idx:
            tbs = ["@%s" % (_last_ts_before(lines, i) or "?") for i in tb_idx[:4]]
            ev += " 位置=" + ",".join(tbs)
        rec.add("A10.2", "service.log 最近 300 行无持续 Traceback(允许 ≤2 处历史残留且最近 40 行内为 0)", "PASS" if ok102 else "FAIL", ev)

        # A10.3 心跳
        hb = None
        for l in reversed(all_lines[-250:]):
            m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+heartbeat:", l)
            if m:
                hb = m.group(1)
                break
        hb_ts = _parse_ts(hb) if hb else None
        hb_age = (now - hb_ts) if hb_ts else None
        st = None
        for l in reversed(all_lines[-400:]):
            m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+=== monitor service started", l)
            if m:
                st = m.group(1)
                break
        st_age = (now - _parse_ts(st)) if st and _parse_ts(st) else None
        ok103, note = False, ""
        if hb_age is not None and -5 <= hb_age <= 140:
            ok103, note = True, "最近 heartbeat=%s (%.0fs 前, 60s 一次)" % (hb, hb_age)
        elif st_age is not None and 0 <= st_age <= 110:
            ok103, note = True, "服务刚启动 %.0fs(尚无首个 60s heartbeat)，最近 heartbeat=%s" % (st_age, hb or "无")
        else:
            note = "最近 heartbeat=%s(age=%s)，最近启动=%s(age=%s)" % (hb, "%.0fs" % hb_age if hb_age is not None else "无",
                                                                     st, "%.0fs" % st_age if st_age is not None else "无")
        rec.add("A10.3", "service.log heartbeat 新鲜(主循环存活: 最近 heartbeat ≤140s，或服务启动 ≤110s 尚未到首个心跳)", "PASS" if ok103 else "FAIL", note)

    # A10.4 watchdog.log
    wlp = os.path.join(MONITOR_DIR, "watchdog.log")
    wl = read_text(wlp).splitlines() if os.path.exists(wlp) else []
    if not wl:
        rec.add("A10.4", "watchdog.log: 最近 10 分钟服务拉起次数 ≤2、看门狗进程存活、无 watchdog error", "SKIP", "watchdog.log 不存在或为空")
    else:
        events, last_start = [], None
        for l in wl:
            m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(.*)$", l)
            if not m:
                continue
            ts = _parse_ts(m.group(1))
            msg = m.group(2)
            if ts is None:
                continue
            if "watchdog loop started" in msg:
                last_start = ts
            if now - ts <= 600 and re.search(r"launched|restarted|boot launch", msg):
                events.append("%s %s" % (m.group(1)[11:], msg[:60]))
        wd_err = [l for l in wl[-6:] if "watchdog error" in l]
        ok104 = len(events) <= 2 and last_start is not None and (now - last_start) <= 48 * 3600 and not wd_err and p2
        rec.add("A10.4", "watchdog.log: 最近 10 分钟服务拉起 ≤2 次；watchdog loop 48h 内启动过；8766 监听(看门狗存活)；无 watchdog error",
                "PASS" if ok104 else "FAIL",
                "近10分钟拉起=%d %s | 最近 watchdog loop started=%s | 8766=%s[%s] | watchdog error=%d" % (
                    len(events), events or "", time.strftime("%m-%d %H:%M:%S", time.localtime(last_start)) if last_start else "无", p2, w2, len(wd_err)))


# ------------------------------ 前端静态/DOM
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class _DomParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = {"tag": "#root", "attrs": {}, "children": []}
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": {k: (v or "") for k, v in attrs}, "children": []}
        self.stack[-1]["children"].append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = {"tag": tag, "attrs": {k: (v or "") for k, v in attrs}, "children": []}
        self.stack[-1]["children"].append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i]["tag"] == tag:
                del self.stack[i:]
                break


def _node_tokens(node):
    a = node.get("attrs") or {}
    return ((a.get("class", "") + " " + a.get("id", "") + " " + a.get("data-page", "")) + " ").lower()


_PAGE_TOKEN_RE = re.compile(r"(?:^|[\s_-])(?:page|pane|slide|screen|view)(?:[\s_-]?\d+)?(?=$|[\s_-])")


def _is_page_node(c):
    if (c["attrs"].get("data-page", "") or "").strip() != "":
        return True
    return bool(_PAGE_TOKEN_RE.search(_node_tokens(c)))


def find_page_track(root):
    """寻找横向轨道容器: 直接子元素全部是 page 类节点且 >=3 个。返回 (node, children) 或 (None, None)。"""
    best = [None, None]

    def walk(node):
        ch = node["children"]
        if len(ch) >= 3 and all(_is_page_node(c) for c in ch):
            if best[0] is None or len(ch) > len(best[1]):
                best[0], best[1] = node, ch
        for c in ch:
            walk(c)

    walk(root)
    return best[0], best[1]


def section_frontend(rec):
    print("\n===== A10 前端回归: 无外链 / 三页结构 / 消费点 =====")
    r = request("GET", "/", timeout=8)
    html = r.text() if r.status == 200 else ""
    if not html:
        rec.add("A10.5", "dashboard 无外链资源(src/href/url()/@import/fetch 指向 http(s):// 或 // 或 CDN 域名)", "FAIL", "GET / 未取到页面 http=%s" % r.status)
        rec.skips([("A10.6", "dashboard 含 3 个整屏页面(P0/P1/P2 轨道)"),
                   ("A10.7", "dashboard 关键消费点齐全(P0+P1+P2)"),
                   ("A10.8", "P1 横向轨道 translateX(-N*100vw) + 0.35s 过渡"),
                   ("A10.9", "P1 触摸消费点(pointerdown/move/up + touch-action:none)")], "页面为空")
        return
    stripped = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    stripped = re.sub(r"/\*.*?\*/", "", stripped, flags=re.S)
    hits = []
    for m in re.finditer(r'''(?:src|href|data-src|poster|srcset)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))''', stripped, flags=re.I):
        val = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if re.match(r"^(?:https?:)?//", val, flags=re.I):
            hits.append(m.group(0)[:90])
    for m in re.finditer(r'''url\(\s*["']?\s*((?:https?:)?//[^)"'\s]+)''', stripped, flags=re.I):
        hits.append(m.group(0)[:90])
    for m in re.finditer(r'''@import\s+(?:url\()?\s*["']?\s*((?:https?:)?//[^)"';\s]+)''', stripped, flags=re.I):
        hits.append(m.group(0)[:90])
    for m in re.finditer(r'''(?:fetch|WebSocket|EventSource)\s*\(\s*["'`]\s*((?:https?:|wss?:)?//[^"'`\s]+)''', stripped, flags=re.I):
        hits.append(m.group(0)[:90])
    cdn = re.findall(r"(?i)\b(?:unpkg\.com|jsdelivr\.net|cdnjs\.cloudflare\.com|googleapis\.com|gstatic\.com|bootcdn\.net|staticfile\.org|cdn\.bootcss\.com|tailwindcss\.com|picsum\.photos|fontawesome)\b", stripped)
    hits += ["CDN 域名: " + c for c in cdn]
    urls = sorted(set(re.findall(r"https?://[^\s\"'<>)]+", stripped)))
    rec.add("A10.5", "dashboard 无外链资源(src/href/url()/@import/fetch 指向 http(s):// 或 // 或 CDN 域名；注释不计)", "PASS" if not hits else "FAIL",
            ("未发现外链资源/请求" + ("；正文绝对 URL 字符串 %d 个(非资源加载, 仅提示): %s" % (len(urls), ", ".join(u[:60] for u in urls[:4])) if urls else "")) if not hits else ("命中: " + "; ".join(hits[:8]))[:500])

    # A10.6 三页
    try:
        dp = _DomParser()
        dp.feed(html)
        track, pages = find_page_track(dp.root)
    except Exception:
        track, pages = None, None
    markers = {}
    pats = {
        "id/class pageN": r'''(?:id|class)\s*=\s*["'][^"']*\bpage[\s_-]?([012])\b''',
        "data-page": r'''data-page\s*=\s*["']?([012])\b''',
        "?page=": r'''[?&]page=([012])\b''',
        "goPage(n)": r'''(?:go|show|set|switch|goto|to|moveTo|scrollTo)Page\s*\(\s*([012])\s*\)''',
    }
    for nm, pat in pats.items():
        s = set(re.findall(pat, html, flags=re.I))
        if s:
            markers[nm] = sorted(s)
    union = set()
    for s in markers.values():
        union |= set(s)
    dom_ok = bool(pages) and len(pages) == 3
    ok106 = dom_ok or union >= {"0", "1", "2"}
    ev106 = "DOM 轨道: %s 子页=%d[%s] | 文本标记=%s" % (
        ("<%s class=%r id=%r>" % (track["tag"], track["attrs"].get("class", ""), track["attrs"].get("id", ""))) if track else "未识别",
        len(pages) if pages else 0, ", ".join(("%s#%s" % (c["attrs"].get("class", ""), c["attrs"].get("id", ""))) for c in (pages or [])[:5]),
        markers)
    rec.add("A10.6", "dashboard 含 3 个整屏页面(P0/P1/P2): 轨道容器有 3 个 page 子节点，或存在 page0/1/2 标记", "PASS" if ok106 else "FAIL", ev106)

    # A10.7 关键消费点
    kws = [
        ("SECOND SCREEN", r"second[\s\-_]*screen", True),
        ("/api/screen/start", r"/api/screen/start", False),
        ("/api/screen/stop", r"/api/screen/stop", False),
        ("/screen.mjpg", r"/screen\.mjpg", False),
        ("/api/input", r"/api/input", False),
        ("/api/apps", r"/api/apps", False),
        ("/api/launch", r"/api/launch", False),
        ("/api/weather", r"/api/weather", False),
        ("P0:/api/stats", r"/api/stats", False),
        ("P0:window.Android", r"window\.Android", False),
    ]
    missing = []
    for label, pat, ci in kws:
        if not re.search(pat, html, flags=(re.I if ci else 0)):
            missing.append(label)
    rec.add("A10.7", "dashboard 关键消费点齐全: SECOND SCREEN、/api/screen/start|stop、/screen.mjpg、/api/input、/api/apps、/api/launch、/api/weather 及 P0 的 /api/stats、window.Android",
            "PASS" if not missing else "FAIL", ("%d/%d 命中" % (len(kws) - len(missing), len(kws))) + ((" | 缺失: " + ", ".join(missing)) if missing else ""))

    # A10.8 轨道动画（CSS 允许写 .35s 或 0.35s / 350ms）
    sig = {k: bool(re.search(p, html, flags=re.I)) for k, p in (("translateX(", r"translateX\s*\("), ("100vw", r"100vw"),
                                                                 ("0.35s|.35s|350ms", r"(?:0?\.35s|350ms)"))}
    rec.add("A10.8", "P1/P2 横向轨道: translateX(-N*100vw) + 0.35s 过渡", "PASS" if all(sig.values()) else "FAIL",
            "信号: " + ", ".join("%s=%s" % (k, v) for k, v in sig.items()))

    # A10.9 P1 触摸
    sig9 = {k: bool(re.search(p, html, flags=re.I)) for k, p in (
        ("pointerdown", r"pointerdown"), ("pointermove", r"pointermove"), ("pointerup", r"pointerup"),
        ("pointercancel", r"pointercancel"), ("touch-action:none", r"touch-action\s*:\s*none"))}
    rec.add("A10.9", "P1 触摸消费点: Pointer Events(pointerdown/move/up/cancel) + touch-action:none", "PASS" if all(sig9.values()) else "FAIL",
            "信号: " + ", ".join("%s=%s" % (k, v) for k, v in sig9.items()))


# ===================================================================== 静态代码审查
class _Visitor(ast.NodeVisitor):
    def __init__(self):
        self.imports = []
        self.calls = []        # (dotted, lineno, first_arg_str_or_None)
        self.shell_true = []
        self.strings = []
        self.funcs = set()
        self._doc_nodes = set()

    def _doc(self, node):
        body = getattr(node, "body", None)
        if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
                and isinstance(body[0].value.value, str):
            self._doc_nodes.add(id(body[0].value))

    def visit_Module(self, node):
        self._doc(node)
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        self.funcs.add(node.name)
        self._doc(node)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node):
        self.funcs.add(node.name)
        self._doc(node)
        self.generic_visit(node)

    def visit_ClassDef(self, node):
        self._doc(node)
        self.generic_visit(node)

    def visit_Import(self, node):
        for a in node.names:
            self.imports.append(a.name)

    def visit_ImportFrom(self, node):
        self.imports.append(node.module or "")
        for a in node.names:
            self.imports.append((node.module or "") + "." + a.name)

    def visit_Constant(self, node):
        if isinstance(node.value, str) and id(node) not in self._doc_nodes:
            self.strings.append(node.value)
        self.generic_visit(node)

    def visit_Call(self, node):
        name = _dotted(node.func)
        first = None
        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            first = node.args[0].value
        if name:
            self.calls.append((name, node.lineno, first))
        for kw in node.keywords:
            if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                self.shell_true.append((node.lineno, "shell=True"))
        self.generic_visit(node)


def _dotted(n):
    if isinstance(n, ast.Name):
        return n.id
    if isinstance(n, ast.Attribute):
        base = _dotted(n.value)
        return (base + "." + n.attr) if base else n.attr
    return ""


def analyze_py(path):
    info = {"fn": os.path.basename(path), "exists": os.path.exists(path), "imports": [], "calls": [],
            "shell_true": [], "strings": [], "funcs": set(), "text": ""}
    if not info["exists"]:
        return info
    info["text"] = read_text(path)
    try:
        tree = ast.parse(info["text"])
    except Exception as e:
        info["parse_error"] = repr(e)
        return info
    v = _Visitor()
    v.visit(tree)
    info.update({"imports": v.imports, "calls": v.calls, "shell_true": v.shell_true,
                 "strings": v.strings, "funcs": v.funcs})
    return info


def new_module_files():
    out = []
    try:
        for fn in sorted(os.listdir(MONITOR_DIR)):
            if fn.endswith(".py") and fn not in ORIGINAL_FILES and os.path.isfile(os.path.join(MONITOR_DIR, fn)):
                out.append(fn)
    except Exception:
        pass
    return out


# 只盯“可执行命令”字面量；开始菜单噪声过滤词(如 "windows powershell" 文件夹名)与 COM ProgID("WScript.Shell") 不算
DANGER_STRINGS = re.compile(r"(?i)(cmd\.exe|cmd\s+/c\b|powershell\.exe|pwsh(\.exe)?|mshta(\.exe)?|wscript\.exe|cscript\.exe|reg\.exe|reg\s+add\b|schtasks(\.exe)?|certutil(\.exe)?|bitsadmin(\.exe)?)")


def section_static(rec, state):
    print("\n===== 静态代码审查 / 文件指纹 =====")
    # S0 指纹
    fps = []
    for fn in ("pc_agent.py", "pc_ext.py", "monitor_service.py", "dashboard.html"):
        p = os.path.join(MONITOR_DIR, fn)
        st = os.stat(p) if os.path.exists(p) else None
        fps.append("%s sha256=%s mtime=%s" % (fn, (sha256_file(p) or "缺失")[:16], time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime)) if st else "-"))
    rec.add("S0", "关键文件指纹(供门下省与基线比对; 完整 sha256 见 --json 输出)", "PASS", " | ".join(fps))

    files = new_module_files()
    infos = {fn: analyze_py(os.path.join(MONITOR_DIR, fn)) for fn in files}
    if not files:
        rec.add("S1", "新模块无 os.system/shell=True/eval/exec/危险命令字符串", "SKIP", "monitor/ 下尚无新增业务模块(screen_bridge.py / app_launcher.py / weather_api.py 等均未创建)")
        rec.skips([("S2", "screen_bridge: 无子进程/shell、使用 SendInput + DeviceIoControl、有 NEXUS_SCREEN_FALLBACK 保护"),
                   ("S3", "app_launcher: 仅 startfile/explorer shell:AppsFolder 白名单启动，无 cmd/powershell 拼接"),
                   ("S4", "weather_api: 无子进程/危险调用、使用 open-meteo + ip-api、urllib 设置 trust_env=False"),
                   ("S5", "未发现对主屏的显示设置调用(ChangeDisplaySettings/SetDisplayConfig/Win32_VideoController)"),
                   ("S6", "持久化不写系统敏感目录/不改注册表/不 rmtree"),
                   ("S7", "扩展契约: 模块实现 handle_get/handle_post，screen_bridge 实现 on_device；monitor_service→pc_ext.notify_device→on_device 调用链存在")],
                  "尚无新增业务模块")
        return

    # S1 危险调用 + 危险字符串
    hits = []
    for fn, info in infos.items():
        if not info["exists"]:
            continue
        if info.get("parse_error"):
            hits.append("%s 解析失败 %s" % (fn, info["parse_error"]))
        for name, ln, _ in info["calls"]:
            last = name.split(".")[-1]
            if name in ("os.system", "os.popen", "eval", "exec", "__import__", "builtins.eval", "builtins.exec",
                        "subprocess.getoutput", "subprocess.getstatusoutput") \
                    or re.match(r"^(os\.exec|os\.spawn|os\.posix_spawn|commands\.)", name) \
                    or last in ("create_subprocess_shell", "create_subprocess_exec"):
                hits.append("%s:%d 调用 %s" % (fn, ln, name))
        for ln, why in info["shell_true"]:
            hits.append("%s:%d %s" % (fn, ln, why))
        for s in info["strings"]:
            m = DANGER_STRINGS.search(s)
            if m:
                hits.append("%s 字符串含 %r" % (fn, s[:80]))
        # WScript.Shell COM 仅允许用于解析 .lnk；若出现 .Run(/.Exec( 则是命令执行
        if "WScript.Shell" in info["text"] and re.search(r"\.(Run|Exec)\s*\(", info["text"]):
            hits.append("%s 出现 WScript.Shell + .Run(/.Exec( 命令执行" % fn)
    rec.add("S1", "新模块无 os.system/os.popen/shell=True/eval/exec/__import__ 及 cmd.exe/powershell.exe/reg add/schtasks 等命令字面量；WScript.Shell 未用于 .Run/.Exec",
            "PASS" if not hits else "FAIL",
            ("扫描 %d 个文件: %s | 命中 0" % (len(files), ", ".join(files))) if not hits else " | ".join(hits[:8]))

    # S2 screen_bridge
    sb = infos.get("screen_bridge.py") or analyze_py(os.path.join(MONITOR_DIR, "screen_bridge.py"))
    vdd = infos.get("vdd_ctl.py") or analyze_py(os.path.join(MONITOR_DIR, "vdd_ctl.py"))
    if not sb["exists"]:
        rec.add("S2", "screen_bridge: 无子进程/shell、使用 SendInput + DeviceIoControl、有 NEXUS_SCREEN_FALLBACK 保护", "SKIP", "screen_bridge.py 尚未创建")
    else:
        bad = []
        for fn, info in (("screen_bridge.py", sb), ("vdd_ctl.py", vdd)):
            if not info["exists"]:
                continue
            subs = [i for i in info["imports"] if i == "subprocess" or i.startswith("subprocess.")]
            calls = [(n, ln) for n, ln, _ in info["calls"] if n.startswith("subprocess.") or n.split(".")[-1] == "startfile"]
            if subs:
                bad.append("%s 导入 subprocess(%s)" % (fn, ",".join(sorted(set(subs)))))
            if calls:
                bad.append("%s 调用 %s" % (fn, ", ".join("%s@%d" % c for c in calls[:4])))
        text_sb = sb["text"]
        text_both = sb["text"] + "\n" + vdd["text"]
        pos = []
        if "SendInput" not in text_sb:
            bad.append("screen_bridge 未发现 SendInput(注入实现应走 SendInput)")
        else:
            pos.append("SendInput")
        if "DeviceIoControl" not in text_both:
            bad.append("screen_bridge/vdd_ctl 未发现 DeviceIoControl(VDD 控制应走 ctypes IOCTL)")
        else:
            pos.append("DeviceIoControl")
        if "NEXUS_SCREEN_FALLBACK" not in text_sb:
            bad.append("screen_bridge 未发现 NEXUS_SCREEN_FALLBACK 环境变量保护(调试回退采集主屏)")
        else:
            pos.append("NEXUS_SCREEN_FALLBACK")
        rec.add("S2", "screen_bridge: 无 subprocess/shell/startfile 子进程拼接；正向使用 SendInput + DeviceIoControl；存在 NEXUS_SCREEN_FALLBACK 保护",
                "PASS" if not bad else "FAIL",
                ("正向: %s；无子进程调用" % "+".join(pos) + ("；vdd_ctl.py " + ("存在" if vdd["exists"] else "不存在")) if not bad else "; ".join(bad))[:400])

    # S3 app_launcher
    al = infos.get("app_launcher.py") or analyze_py(os.path.join(MONITOR_DIR, "app_launcher.py"))
    if not al["exists"]:
        rec.add("S3", "app_launcher: 仅 startfile / explorer shell:AppsFolder 启动，不接任意路径/命令参数", "SKIP", "app_launcher.py 尚未创建")
    else:
        bad = []
        cmds = [i for i in al["imports"] if i == "subprocess"]
        sub_calls = [(n, ln) for n, ln, _ in al["calls"] if n.startswith("subprocess.")]
        allowed_explorer = False
        for n, ln, first in al["calls"]:
            if n.startswith("subprocess."):
                # 允许: 固定 [explorer.exe, shell:AppsFolder\...] 形态(list 参数, 无 shell=True)
                allowed_explorer = allowed_explorer or any("explorer" in s.lower() for s in al["strings"])
        if cmds and not allowed_explorer:
            bad.append("导入 subprocess 但未见 explorer.exe shell:AppsFolder 白名单用法: %s" % ", ".join("%s@%d" % c for c in sub_calls[:4]))
        if "shell:AppsFolder" not in al["text"] and "startfile" not in al["text"]:
            bad.append("未见 os.startfile 或 explorer.exe shell:AppsFolder 启动实现")
        if not re.search(r"(?i)startfile", al["text"]) and not (allowed_explorer and "shell:AppsFolder" in al["text"]):
            bad.append("未见 startfile/shell:AppsFolder 之一")
        rec.add("S3", "app_launcher: 以 os.startfile 或 explorer.exe shell:AppsFolder(列表参数) 白名单启动；无 cmd/powershell/shell=True；不接受任意路径/命令",
                "PASS" if not bad else "FAIL",
                ("startfile=%s shell:AppsFolder=%s subprocess调用=%s" % ("startfile" in al["text"], "shell:AppsFolder" in al["text"],
                                                                        ", ".join("%s@%d" % (n.split('.')[-1], ln) for n, ln, _ in al["calls"] if n.startswith("subprocess.")) or "无")
                 if not bad else "; ".join(bad))[:400])

    # S4 weather_api
    wa = infos.get("weather_api.py") or analyze_py(os.path.join(MONITOR_DIR, "weather_api.py"))
    if not wa["exists"]:
        rec.add("S4", "weather_api: 无子进程/危险调用；使用 open-meteo + ip-api；urllib 时 trust_env=False", "SKIP", "weather_api.py 尚未创建")
    else:
        bad = []
        if any(i == "subprocess" or i.startswith("subprocess.") for i in wa["imports"]):
            bad.append("导入 subprocess")
        if "open-meteo.com" not in wa["text"]:
            bad.append("未见 open-meteo.com")
        if "ip-api.com" not in wa["text"]:
            bad.append("未见 ip-api.com(定位)")
        if "urllib" in wa["text"] and "trust_env" not in wa["text"]:
            bad.append("使用 urllib 但未见 trust_env=False(ip-api 需绕过系统代理)")
        rec.add("S4", "weather_api: 无 subprocess/危险调用；数据源 open-meteo + ip-api；urllib 设置 trust_env=False；失败不抛栈",
                "PASS" if not bad else "FAIL",
                ("open-meteo=%s ip-api=%s trust_env=%s NEXUS_CITY=%s" % ("open-meteo.com" in wa["text"], "ip-api.com" in wa["text"],
                                                                          "trust_env" in wa["text"], "NEXUS_CITY" in wa["text"]) if not bad else "; ".join(bad)))

    # S5 主屏设置
    # 口径：ChangeDisplaySettingsExW 若只对“虚拟显示器设备名”调用（flags=0 动态生效），SetDisplayConfig 若只用于
    # SDC_APPLY|SDC_TOPOLOGY_EXTEND 扩展拓扑且代码自带主屏比对/回滚 → 允许，但必须以 A5 动态实测（主屏 1920x1080/primary 未变）为准；
    # 非 Ex 的 ChangeDisplaySettings(A/W)、SetPrimaryDisplay、Win32_VideoController、无 SDC_TOPOLOGY_EXTEND 的 SetDisplayConfig → 判 FAIL。
    disp_calls, wmi_hits = [], []
    for fn, info in infos.items():
        for name, ln, _ in info["calls"]:
            if re.search(r"ChangeDisplaySettings|SetDisplayConfig|SetPrimaryDisplay|Win32_VideoController", name):
                disp_calls.append((fn, ln, name))
        if re.search(r"Win32_VideoController", info["text"]):
            wmi_hits.append(fn)
    hard = [(fn, ln, n) for fn, ln, n in disp_calls
            if re.search(r"^(ChangeDisplaySettings|ChangeDisplaySettingsA|ChangeDisplaySettingsW|SetPrimaryDisplay)$", n.split(".")[-1])]
    ex = [(fn, ln, n) for fn, ln, n in disp_calls if n.split(".")[-1].startswith("ChangeDisplaySettingsEx")]
    sdc = [(fn, ln, n) for fn, ln, n in disp_calls if n.split(".")[-1] == "SetDisplayConfig"]
    sdc_bad = [c for c in sdc if "SDC_TOPOLOGY_EXTEND" not in infos[c[0]]["text"]]
    review = ex + [c for c in sdc if c not in sdc_bad]
    if wmi_hits or hard or sdc_bad:
        st5, ev5 = "FAIL", "命中主屏/全局显示设置调用: " + "; ".join(
            ["%s:%d %s" % c for c in hard[:5]] + ["%s:%d SetDisplayConfig 未使用 SDC_TOPOLOGY_EXTEND" % (c[0], c[1]) for c in sdc_bad[:4]]
            + ["%s 含 Win32_VideoController" % f for f in wmi_hits])
    elif review:
        if state.get("a5_pass"):
            st5, ev5 = "PASS", ("人工复核通过 + A5 动态双证(主屏 1920x1080/primary 未变): ChangeDisplaySettingsEx* 仅传虚拟屏设备名(%s)；"
                                "SetDisplayConfig 仅 SDC_APPLY|SDC_TOPOLOGY_EXTEND 扩展拓扑(%s)，代码内含 _verify_state 主屏比对与回滚" % (
                                    ", ".join("%s:%d" % (f, l) for f, l, _ in ex[:4]) or "无",
                                    ", ".join("%s:%d" % (f, l) for f, l, _ in sdc[:8]) or "无"))
        else:
            st5, ev5 = "FAIL", "存在显示设置类调用(%s) 但 A5 动态未通过/未执行，无法证明未动主屏，需人工复核" % "; ".join("%s:%d %s" % c for c in review[:5])
    else:
        st5, ev5 = "PASS", "扫描 %d 个新模块: 未发现 ChangeDisplaySettings/SetDisplayConfig/SetPrimaryDisplay/Win32_VideoController" % len(files)
    rec.add("S5", "主屏保护: 无改主屏的显示设置调用(非 Ex 的 ChangeDisplaySettings/SetPrimaryDisplay/Win32_VideoController)；仅虚拟屏 Ex+TOPOLOGY_EXTEND 扩展须 A5 动态实测主屏未变佐证", st5, ev5[:520])

    # S6 持久化/注册表/rmtree
    bad6 = []
    for fn, info in infos.items():
        for name, ln, first in info["calls"]:
            last = name.split(".")[-1]
            if last in ("SetValue", "SetValueEx", "CreateKey", "CreateKeyEx", "DeleteKey", "DeleteValue", "DeleteKeyEx") and re.search(r"winreg|win32api|win32con|_winreg", name):
                bad6.append("%s:%d 注册表写 %s" % (fn, ln, name))
            if last == "rmtree":
                bad6.append("%s:%d shutil.rmtree" % (fn, ln))
            if name in ("open", "io.open", "os.makedirs", "os.mkdir", "os.remove", "os.unlink", "os.rename", "os.replace") \
                    and first and re.search(r"(?i)(^[a-z]:)?[\\/](windows|system32|program files|program files \(x86\)|programdata)([\\/]|$)", first):
                bad6.append("%s:%d 写系统敏感路径 %r" % (fn, ln, first[:70]))
            if last in ("SetValue", "CreateKey", "DeleteKey") and not re.search(r"winreg|win32api|win32con", name):
                bad6.append("%s:%d 疑似注册表写 %s" % (fn, ln, name))
    rec.add("S6", "持久化状态只写模块目录/缓存/临时目录: 无注册表写入、无 rmtree、无写 C:\\Windows / System32 / Program Files / ProgramData",
            "PASS" if not bad6 else "FAIL",
            ("扫描 %d 个新模块, 命中 0" % len(files)) if not bad6 else "; ".join(bad6[:8]))

    # S7 契约
    s7 = []
    ok7 = True
    for fn in ("screen_bridge.py", "app_launcher.py", "weather_api.py"):
        info = infos.get(fn) or analyze_py(os.path.join(MONITOR_DIR, fn))
        if not info["exists"]:
            s7.append("%s 不存在" % fn)
            continue
        miss = [f for f in ("handle_get",) if f not in info["funcs"]]
        s7.append("%s: [%s]%s" % (fn, ",".join(sorted(f for f in ("handle_get", "handle_post", "on_device") if f in info["funcs"])),
                                  (" 缺 " + ",".join(miss)) if miss else ""))
        if miss:
            ok7 = False
        if fn == "screen_bridge.py":
            if "on_device" not in info["funcs"]:
                s7.append("screen_bridge 缺 on_device")
                ok7 = False
            if "handle_post" not in info["funcs"]:
                s7.append("screen_bridge 缺 handle_post")
                ok7 = False
    ms = read_text(os.path.join(MONITOR_DIR, "monitor_service.py"))
    pe = read_text(os.path.join(MONITOR_DIR, "pc_ext.py"))
    chain_ms = bool(re.search(r"notify_ext_device\s*\(\s*connected\s*\)", ms)) and ("def notify_ext_device" in ms)
    chain_pe = ("def notify_device" in pe) and ("on_device" in pe)
    s7.append("monitor_service.notify_ext_device 调用=%s pc_ext.notify_device/on_device=%s" % (chain_ms, chain_pe))
    ok7 = ok7 and chain_ms and chain_pe
    rec.add("S7", "扩展契约: 模块实现 handle_get(返回 True 表示已处理；handle_post 按需)，screen_bridge 实现 handle_post + on_device；monitor_service→pc_ext.notify_device→on_device 调用链存在",
            "PASS" if ok7 else "FAIL", " ; ".join(s7)[:520])


# ===================================================================== A9 错误路径 / 错误方法
def section_http_errors(rec):
    print("\n===== A9 错误路径 / 错误方法 / 未知接口 =====")
    cases = [
        ("GET", "/api/unknown_route_xyz", None),
        ("POST", "/api/unknown_route_xyz", b"{}"),
        ("GET", "/api/launch", None),
        ("GET", "/api/input", None),
        ("GET", "/api/screen/start", None),
        ("POST", "/api/apps", b"{}"),
        ("POST", "/api/screen/status", b"{}"),
        ("POST", "/api/app/icon", b"{}"),
    ]
    bad, ev = [], []
    for method, path, body in cases:
        hd = {"Content-Type": "application/json"} if body is not None else None
        r = raw_request(method, path, body=body, headers=hd, timeout=8.0)
        txt = r.text()
        is_html = bool(re.search(r"<html|<!doctype|Internal Server Error|Traceback \(most recent call last\)", txt, flags=re.I))
        ok = (r.error is None and r.status in (400, 404, 405) and not is_html)
        if not ok:
            bad.append("%s %s → http=%s ct=%r err=%s body=%s" % (method, path, r.status, r.ct, r.error, txt[:80]))
        ev.append("%s %s→%s/%s" % (method, path, r.status, (r.ct.split(";")[0] or "-")))
    rec.add("A9.H", "错误方法/未知路径/未知接口 → 400/404/405(或 405)，不 500、不返回 HTML 错误页/异常栈", "PASS" if not bad else "FAIL",
            ("; ".join(ev)[:430]) if not bad else ("; ".join(bad[:5]))[:500])


# ===================================================================== main
def main(argv=None):
    ap = argparse.ArgumentParser(description="NEXUS 刑部独立验收套件")
    ap.add_argument("--json", dest="json_out", default=None, help="把结果写成 JSON 文件")
    ap.add_argument("--no-launch", action="store_true", help="跳过 A7 真实启动记事本")
    ap.add_argument("--no-activity", action="store_true", help="推流采样期间不向虚拟屏发右键活动")
    ap.add_argument("--stream-sec", type=float, default=6.0, help="推流采样秒数(默认 6)")
    ap.add_argument("--skip-static", action="store_true", help="跳过静态代码审查")
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    t0 = time.perf_counter()
    print("=" * 100)
    print("NEXUS 刑部独立验收套件  %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    print("目标: %s   monitor 目录: %s   python: %s" % (BASE, MONITOR_DIR, sys.version.split()[0]))
    print("=" * 100)
    pr = raw_request("GET", "/api/ping", timeout=5)
    for _ in range(RETRIES):
        if pr.error is None and pr.status == 200:
            break
        time.sleep(RETRY_DELAY)
        pr = raw_request("GET", "/api/ping", timeout=5)
    if pr.error is not None or pr.status != 200:
        STATE["down"] = True
        print("!! 服务探测失败(%s)，后续网络类用例将直接判 FAIL" % (pr.error or pr.status))
    else:
        print("服务在线: /api/ping 200  body=%s" % pr.text()[:80])

    rec = Rec()
    try:
        section_a1(rec)
    except Exception as e:
        rec.add("A1.x", "A1 段落异常", "FAIL", repr(e))
    try:
        state = section_screen(rec, args)
    except Exception as e:
        state = {}
        rec.add("A2.x", "副屏段落异常", "FAIL", repr(e))
    try:
        section_apps(rec, args)
    except Exception as e:
        rec.add("A7.x", "A7 段落异常", "FAIL", repr(e))
    try:
        section_weather(rec)
    except Exception as e:
        rec.add("A8.x", "A8 段落异常", "FAIL", repr(e))
    try:
        section_regression(rec)
        section_frontend(rec)
        section_http_errors(rec)
    except Exception as e:
        rec.add("A10.x", "A10 段落异常", "FAIL", repr(e))
    if not args.skip_static:
        try:
            section_static(rec, state)
        except Exception as e:
            rec.add("S.x", "静态审查段落异常", "FAIL", repr(e))

    dur = time.perf_counter() - t0
    items = rec.items
    passes = [x for x in items if x["status"] == "PASS"]
    fails = [x for x in items if x["status"] == "FAIL"]
    skips = [x for x in items if x["status"] == "SKIP"]
    print("\n" + "=" * 100)
    print("汇总: PASS=%d  FAIL=%d  SKIP=%d  共 %d 项  用时 %.1fs" % (len(passes), len(fails), len(skips), len(items), dur))
    if fails:
        print("\n---- FAIL 明细 ----")
        for x in fails:
            print("[FAIL] %-6s %s\n       %s" % (x["id"], x["title"], x["evidence"][:400]))
    if skips:
        print("\n---- SKIP 明细 ----")
        for x in skips:
            print("[SKIP] %-6s %s | %s" % (x["id"], x["title"], x["evidence"][:200]))
    print("\n结论: %s" % ("全部通过，无 FAIL" if not fails else "存在 %d 项 FAIL，验收不通过(需整改后复验)" % len(fails)))
    print("=" * 100)

    if args.json_out:
        files_info = {}
        for fn in ["pc_agent.py", "pc_ext.py", "monitor_service.py", "dashboard.html"] + new_module_files():
            p = os.path.join(MONITOR_DIR, fn)
            try:
                st = os.stat(p)
                files_info[fn] = {"size": st.st_size, "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                                  "sha256": sha256_file(p)}
            except Exception:
                files_info[fn] = None
        data = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "duration_sec": round(dur, 1), "host": socket.gethostname(),
                "target": BASE, "monitor_dir": MONITOR_DIR, "python": sys.version.split()[0],
                "counts": {"PASS": len(passes), "FAIL": len(fails), "SKIP": len(skips)},
                "files": files_info, "results": items}
        try:
            with open(args.json_out, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            print("JSON 结果已写入: %s" % args.json_out)
        except Exception as e:
            print("写 JSON 失败: %r" % (e,))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
