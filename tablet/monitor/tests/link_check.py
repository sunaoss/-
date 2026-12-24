#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""NEXUS 链路检测（兵部）— 一条命令输出 PASS/FAIL 表

只依赖 Python 标准库（dxcam 可选，仅用于旁证虚拟屏输出数）；PC 侧用本机 Python 直接跑：
    python tests/link_check.py
    python tests/link_check.py --replug-sim      # 追加：reverse 丢失自动重建 + 重建后补拉 App + 前台兜底(窗口期内)
    python tests/link_check.py --screen-cycles   # 追加：start 幂等 / 运行中 stop → 流 2~3s 内 EOF / start-stop ×3 无残留
    python tests/link_check.py --adb-bounce      # 追加：adb kill-server → 服务自动拉起 adb server + reverse 重建 + 不误报断开
    python tests/link_check.py --reconnect       # 追加：adb reconnect 瞬时抖动 → 不误报断开
    python tests/link_check.py --motion-probe    # 追加：动态场景 fps（POST /api/input move 移动光标，不点击，结束后还原光标）
    python tests/link_check.py --watch-replug 60 # 追加：观测一次真实物理拔插（开始后请拔出平板 6~8s 再插回）
    python tests/link_check.py --all             # 以上追加项全做（不含 motion-probe / watch-replug）
    python tests/link_check.py --self-test       # 离线自测 monitor_service.Linker 状态机（不碰真实设备/服务）

默认（无参数）只做只读检查 + 单路/双路 MJPEG 吞吐与 viewers 归零，不改服务状态。
viewers 期望值以"开流前基线"为准（平板 P1 投屏页在线时会常驻占 1 路，MAX_VIEWERS=2）：
流进行中 = 基线+1，断开后 = 回落基线（基线为 0 时即归零）；基线为 1 时并发项测"常驻 1 + 本路 1 = 2/2 满载"。
返回码：存在 FAIL → 1，否则 0（SKIP 不算失败；副屏驱动未安装/未就绪时流相关项标 SKIP）。
"""
import argparse
import ctypes
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import urllib.error
import urllib.request
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
MONITOR_DIR = os.path.dirname(HERE)
if MONITOR_DIR not in sys.path:
    sys.path.insert(0, MONITOR_DIR)

HOST, PORT = "127.0.0.1", 8765
BASE = "http://%s:%d" % (HOST, PORT)
SERIAL = "165df54d"
ADB_EXE = r"C:\Users\ao'ao'ao'ao'ao'\AppData\Local\Android\Sdk\platform-tools\adb.exe"
if not os.path.isfile(ADB_EXE):
    import shutil
    ADB_EXE = shutil.which("adb") or ADB_EXE
SERVICE_LOG = os.path.join(MONITOR_DIR, "service.log")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

FALLBACK_WINDOW = 60.0          # monitor_service.FALLBACK_WINDOW：前台兜底只在连接后前 60s 生效
REVERSE_THROTTLE = 3.0          # monitor_service.REVERSE_RELAUNCH_THROTTLE
MAX_VIEWERS = 2                 # screen_bridge.MAX_VIEWERS：同时观看上限（平板 P1 投屏页在线时会常驻占 1 路）

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 绕过系统代理直连 127.0.0.1
ROWS = []


# ============================== 结果表 ==============================

def _dw(s):
    """终端显示宽度（CJK 宽字符算 2 列）"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def _pad(s, width):
    return s + " " * max(0, width - _dw(s))


def _trunc(s, n):
    s = " ".join(str(s).replace("\r", " ").replace("\n", " | ").split())
    if _dw(s) <= n:
        return s
    out = ""
    w = 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > n - 1:
            break
        out += ch
        w += cw
    return out + "…"


def add(group, name, status, detail=""):
    status = status.upper()
    ROWS.append({"group": group, "name": name, "status": status, "detail": str(detail)})
    print("  [%-4s] %s / %s — %s" % (status, group, name, _trunc(detail, 170)), flush=True)


def _safe(group, label, fn, *args, **kw):
    """单个检查项抛异常不拖垮整套测试"""
    try:
        return fn(*args, **kw)
    except Exception:
        tb = traceback.format_exc().strip().splitlines()
        add(group, label, "FAIL", "检查项异常: %s | %s" % (tb[-1], tb[-3] if len(tb) >= 3 else ""))
        return None


def print_table():
    name_w = min(52, max([_dw("检查项")] + [_dw("[%s] %s" % (r["group"], r["name"])) for r in ROWS]))
    det_w = 108
    bar = "-" * 118
    print()
    print("=" * 118)
    print("%-3s %-4s  %s  %s" % ("#", "状态", _pad("检查项", name_w), "详情"))
    print("%-3s %-4s  %s  %s" % ("---", "----", "-" * name_w, "-" * 60))
    for i, r in enumerate(ROWS, 1):
        nm = "[%s] %s" % (r["group"], r["name"])
        print("%-3d %-4s  %s  %s" % (i, r["status"], _pad(nm, name_w), _trunc(r["detail"], det_w)))
    print(bar)
    c = Counter(r["status"] for r in ROWS)
    print("汇总: PASS=%d  FAIL=%d  WARN=%d  SKIP=%d  INFO=%d  (共 %d 项)" % (
        c.get("PASS", 0), c.get("FAIL", 0), c.get("WARN", 0), c.get("SKIP", 0), c.get("INFO", 0), len(ROWS)))
    fails = [r for r in ROWS if r["status"] == "FAIL"]
    if fails:
        print("FAIL 项:")
        for r in fails:
            print("  - [%s] %s — %s" % (r["group"], r["name"], _trunc(r["detail"], 160)))
    print("RESULT: %s" % ("PASS" if not fails else "FAIL"))
    return 0 if not fails else 1


# ============================== HTTP ==============================

def http_get_raw(path, timeout=5.0):
    """返回 (code, headers(lower), body_bytes, ms, err)；网络错误 code=0"""
    t0 = time.time()
    try:
        req = urllib.request.Request(BASE + path, headers={"Connection": "close", "Cache-Control": "no-cache"})
        with _OPENER.open(req, timeout=timeout) as r:
            body = r.read()
            return r.status, {k.lower(): v for k, v in r.headers.items()}, body, (time.time() - t0) * 1000, None
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        hdrs = {k.lower(): v for k, v in e.headers.items()} if e.headers else {}
        return e.code, hdrs, body, (time.time() - t0) * 1000, None
    except Exception as e:
        return 0, {}, b"", (time.time() - t0) * 1000, repr(e)


def get_json(path, timeout=4.0):
    code, hdrs, body, ms, err = http_get_raw(path, timeout=timeout)
    text = body.decode("utf-8", "replace") if body else ""
    obj = None
    if text:
        try:
            obj = json.loads(text)
        except Exception:
            obj = None
    return code, obj, text, ms, err


def post_json(path, payload=None, timeout=10.0):
    data = b"" if payload is None else json.dumps(payload).encode("utf-8")
    t0 = time.time()
    try:
        req = urllib.request.Request(BASE + path, data=data, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Content-Length": str(len(data)), "Connection": "close"})
        with _OPENER.open(req, timeout=timeout) as r:
            code, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            body = e.read()
        except Exception:
            body = b""
    except Exception as e:
        return 0, None, "", repr(e)
    ms = (time.time() - t0) * 1000
    text = body.decode("utf-8", "replace") if body else ""
    obj = None
    if text:
        try:
            obj = json.loads(text)
        except Exception:
            obj = None
    return code, obj, text, ms


# ============================== adb（仅测试脚本用，常驻服务不走这里） ==============================

def adb(*args, **kw):
    timeout = kw.get("timeout", 10)
    try:
        p = subprocess.run([ADB_EXE] + [str(a) for a in args], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                           creationflags=CREATE_NO_WINDOW)
        return p.returncode, p.stdout.decode("utf-8", "replace")
    except FileNotFoundError:
        return -1, "adb.exe not found: %s" % ADB_EXE
    except subprocess.TimeoutExpired:
        return -2, "adb timeout (%ss): %s" % (timeout, " ".join(str(a) for a in args[:4]))


def probe_fg_adb():
    """平板前台焦点 / 是否锁屏 / 是否亮屏；失败项为 None"""
    rc, out = adb("-s", SERIAL, "shell", 'dumpsys window | grep -E "mCurrentFocus|isKeyguardShowing|mAwake="', timeout=12)
    focus, keyguard, awake = None, None, None
    for line in (out or "").splitlines():
        line = line.strip()
        if "mCurrentFocus=" in line:
            m = re.search(r"mCurrentFocus=Window\{[^}]*\s(u0\s+[^}]+?)\}", line)
            if m:
                focus = " ".join(m.group(1).split())
            elif "mCurrentFocus=null" in line:
                focus = "null"
        if "isKeyguardShowing=" in line:
            keyguard = "isKeyguardShowing=true" in line
        if "mAwake=" in line:
            awake = "mAwake=true" in line
    return focus, keyguard, awake


def wait_foreground(pred, timeout, interval=0.25):
    """轮询直到 pred(focus) 为真；返回 (ok, 用时s, 最后 focus)"""
    t0 = time.time()
    focus = None
    while time.time() - t0 < timeout:
        focus, _, _ = probe_fg_adb()
        if pred(focus or ""):
            return True, time.time() - t0, focus
        time.sleep(interval)
    return False, time.time() - t0, focus


# ============================== service.log ==============================

def log_mark():
    try:
        return os.path.getsize(SERVICE_LOG)
    except OSError:
        return 0


def log_since(mark, max_lines=400):
    try:
        with open(SERVICE_LOG, "rb") as f:
            f.seek(mark)
            data = f.read()
        return data.decode("utf-8", "replace").splitlines()[-max_lines:]
    except OSError:
        return []


def last_connect_time():
    """service.log 里最后一条 'device connected' 的时间戳（epoch 秒）；没有返回 None"""
    try:
        with open(SERVICE_LOG, "rb") as f:
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    ts = None
    for line in lines[-3000:]:
        m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})  device connected: ", line)
        if m:
            try:
                ts = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
            except Exception:
                pass
    return ts


# ============================== 显示器 / dxcam 旁证 ==============================

def display_count():
    """Windows 活动显示器数量（GetSystemMetrics(SM_CMONITORS)）；失败返回 None"""
    try:
        return int(ctypes.windll.user32.GetSystemMetrics(80))
    except Exception:
        return None


def dxcam_output_count():
    """(dxcam 输出数 或 None, 说明)
    dxcam.output_info() 每行一个输出，形如 'Device[0] Output[0]: Res:(1920, 1080) Rot:0 Primary:True'"""
    try:
        import dxcam
    except Exception as e:
        return None, "dxcam 不可用: %r" % (e,)
    try:
        info = dxcam.output_info() or ""
    except Exception as e:
        return None, "dxcam.output_info() 失败: %r" % (e,)
    return len(re.findall(r"Output\[\d+\]", info)), info


def display_snapshot():
    mon = display_count()
    dx, dxnote = dxcam_output_count()
    return mon, dx, dxnote


def snap_str(mon, dx):
    return "显示器数=%s dxcam输出数=%s" % ("?" if mon is None else mon, "?" if dx is None else dx)


def _s(v):
    return "?" if v is None else str(v)


# ============================== MJPEG 流解析 ==============================

class _ChunkedReader(object):
    """Transfer-Encoding: chunked → 普通字节流（只有服务端用了 chunked 才包装）"""

    def __init__(self, sock):
        self.sock = sock
        self.buf = b""
        self.left = 0
        self.skip = 0
        self.eof = False

    def _pull(self):
        c = self.sock.recv(65536)
        if not c:
            self.eof = True
        else:
            self.buf += c

    def recv(self, n):
        while True:
            if self.left > 0:
                if not self.buf:
                    self._pull()
                    if self.eof:
                        return b""
                take = min(self.left, len(self.buf), n)
                out = self.buf[:take]
                self.buf = self.buf[take:]
                self.left -= take
                if self.left == 0:
                    self.skip = 2          # chunk 数据后的 \r\n
                return out
            if self.skip:
                while len(self.buf) < self.skip and not self.eof:
                    self._pull()
                self.buf = self.buf[self.skip:]
                self.skip = 0
                continue
            while b"\r\n" not in self.buf and not self.eof:
                self._pull()
            if b"\r\n" not in self.buf:
                return b""
            line, _, self.buf = self.buf.partition(b"\r\n")
            try:
                size = int(line.split(b";")[0].strip() or b"0", 16)
            except ValueError:
                self.eof = True
                return b""
            if size == 0:
                self.eof = True
                return b""
            self.left = size


class MjpegReader(object):
    """按契约格式解析 multipart/x-mixed-replace; boundary=nexusframe：
        --nexusframe\\r\\nContent-Type: image/jpeg\\r\\nContent-Length: <N>\\r\\n\\r\\n<jpeg>\\r\\n
    """

    def __init__(self, rx, initial=b"", boundary=b"nexusframe"):
        self.rx = rx
        self.buf = initial
        self.boundary = boundary

    def _fill(self):
        chunk = self.rx(65536)
        if not chunk:
            raise EOFError("stream closed")
        self.buf += chunk

    def _need(self, n):
        while len(self.buf) < n:
            self._fill()

    def read_frame(self):
        pat = b"--" + self.boundary
        while True:
            i = self.buf.find(pat)
            if i >= 0:
                break
            keep = len(pat) - 1
            if len(self.buf) > keep:
                self.buf = self.buf[-keep:]
            self._fill()
        self.buf = self.buf[i + len(pat):]
        while b"\r\n\r\n" not in self.buf:
            self._fill()
        head, _, self.buf = self.buf.partition(b"\r\n\r\n")
        n = None
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                try:
                    n = int(line.split(b":", 1)[1].strip())
                except ValueError:
                    n = None
        if n is None or n <= 0:
            raise ValueError("multipart 帧头缺少 Content-Length: %r" % head[:160])
        self._need(n)
        data = self.buf[:n]
        self.buf = self.buf[n:]
        return data


def open_stream(path="/screen.mjpg", timeout_first=8.0):
    """发起 GET 并读完响应头。返回 (sock, code, headers, rest, t_req)"""
    sock = socket.create_connection((HOST, PORT), timeout=4.0)
    sock.settimeout(timeout_first)
    t_req = time.time()
    req = ("GET %s HTTP/1.1\r\nHost: %s:%d\r\nConnection: close\r\nCache-Control: no-cache\r\n\r\n"
           % (path, HOST, PORT)).encode()
    sock.sendall(req)
    buf = b""
    while b"\r\n\r\n" not in buf:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
        if len(buf) > 131072:
            break
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    code = 0
    if lines and lines[0].startswith(b"HTTP/"):
        try:
            code = int(lines[0].split(b" ")[1])
        except Exception:
            code = 0
    headers = {}
    for ln in lines[1:]:
        if b":" in ln:
            k, v = ln.split(b":", 1)
            headers[k.strip().lower().decode("latin1")] = v.strip().decode("latin1")
    return sock, code, headers, rest, t_req


def stream_once(duration, sample_at=None, sampler=None, on_first_frame=None, on_frame=None, path="/screen.mjpg"):
    """读一路 MJPEG 流 duration 秒并统计。返回指标 dict（不抛异常）。"""
    out = {"ok": False, "code": 0, "error": None, "body": "", "headers": {},
           "frames": 0, "bytes": 0, "sizes": [], "jpeg_ok": 0, "first_ts": None, "last_ts": None,
           "changed": 0, "unique": 0, "first_frame_ms": None, "fps": 0.0, "avg_bytes": 0.0, "min_bytes": 0, "max_bytes": 0,
           "span": 0.0, "sample": None, "ended": None, "start_ts": time.time(), "end_ts": None}
    try:
        sock, code, headers, rest, t_req = open_stream(path=path)
    except Exception as e:
        out["ended"] = "connect_error"
        out["error"] = "connect: %r" % (e,)
        out["end_ts"] = time.time()
        return out
    out["code"] = code
    out["headers"] = headers
    if code != 200:
        body = rest
        sock.settimeout(1.5)
        try:
            for _ in range(8):
                c = sock.recv(4096)
                if not c:
                    break
                body += c
                if len(body) > 8192:
                    break
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass
        out["body"] = body.decode("utf-8", "replace")[:400]
        out["ended"] = "http_%d" % code
        out["end_ts"] = time.time()
        out["first_frame_ms"] = (out["end_ts"] - t_req) * 1000.0
        return out

    chunked = "chunked" in headers.get("transfer-encoding", "").lower()
    rx = _ChunkedReader(sock).recv if chunked else sock.recv
    reader = MjpegReader(rx, rest)
    started = time.time()
    end = started + duration
    sampled = False
    prev_h = None
    uniq = set()
    try:
        while True:
            remaining = end - time.time()
            if remaining <= 0:
                out["ended"] = "duration"
                break
            # 采样按时间触发（不依赖新帧到达：采集停摆/静止保活时也要能取到 viewers）
            if sample_at is not None and not sampled and time.time() - started >= sample_at:
                sampled = True
                if sampler is not None:
                    try:
                        out["sample"] = sampler()
                    except Exception as e:
                        out["sample"] = "sampler error: %r" % (e,)
            try:
                # 短超时：无新帧时也能及时醒来采样/到点结束；MjpegReader 可断点续读（缓冲保留）
                sock.settimeout(max(0.05, min(0.25, remaining)))
                data = reader.read_frame()
            except socket.timeout:
                continue
            ts = time.time()
            n = len(data)
            if out["first_ts"] is None:
                out["first_ts"] = ts
                out["first_frame_ms"] = (ts - t_req) * 1000.0
                if on_first_frame is not None:
                    on_first_frame()
            out["frames"] += 1
            out["bytes"] += n
            out["sizes"].append(n)
            out["last_ts"] = ts
            h = hashlib.md5(data).digest()
            if h != prev_h:
                out["changed"] += 1          # 与上一帧内容不同的帧数（服务端"同帧不重复发"时，静止画面 changed 很少）
                prev_h = h
            uniq.add(h)
            if data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9":
                out["jpeg_ok"] += 1
            if on_frame is not None:
                on_frame(n)
    except EOFError:
        out["ended"] = "eof"
    except ValueError as e:
        out["ended"] = "protocol_error"
        out["error"] = str(e)
    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError) as e:
        out["ended"] = "socket_error"
        out["error"] = repr(e)
    finally:
        out["end_ts"] = time.time()
        try:
            sock.close()
        except Exception:
            pass
        sizes = out["sizes"]
        if sizes:
            out["avg_bytes"] = out["bytes"] / float(len(sizes))
            out["min_bytes"] = min(sizes)
            out["max_bytes"] = max(sizes)
        out["unique"] = len(uniq)
        if out["frames"] >= 2 and out["first_ts"] and out["last_ts"] and out["last_ts"] > out["first_ts"]:
            out["span"] = out["last_ts"] - out["first_ts"]
            out["fps"] = (out["frames"] - 1) / out["span"]
        out["ok"] = out["code"] == 200 and out["frames"] > 0
    return out


def get_screen_status(timeout=4.0):
    code, obj, text, ms, err = get_json("/api/screen/status", timeout=timeout)
    return code, obj, text, ms, err


def wait_viewers(target=0, timeout=2.5):
    """轮询 /api/screen/status 直到 viewers == target；返回 (用时s, 最后 viewers)"""
    t0 = time.time()
    v = None
    while True:
        code, obj, _, _, _ = get_screen_status(timeout=2.0)
        if code == 200 and isinstance(obj, dict):
            v = obj.get("viewers")
            if v == target:
                return time.time() - t0, v
        if time.time() - t0 >= timeout:
            return time.time() - t0, v
        time.sleep(0.1)


def current_viewers():
    """读一次 /api/screen/status 的 viewers；失败返回 None"""
    code, obj, _, _, _ = get_screen_status(timeout=2.5)
    if code == 200 and isinstance(obj, dict):
        v = obj.get("viewers")
        return v if isinstance(v, int) else None
    return None


def viewer_baseline(n=3, gap=0.25):
    """开流前测"其它 viewer"的基线（多次采样取最小值，滤掉他人瞬时探针）。
    平板 P1 投屏页在线时会常驻占用 1 路 viewer，所以本脚本的期望值以基线为准：
    流进行中 = 基线+1，断开后 = 回落基线（基线为 0 时即归零）。"""
    vals = []
    for i in range(n):
        v = current_viewers()
        if isinstance(v, int):
            vals.append(v)
        if i < n - 1:
            time.sleep(gap)
    return min(vals) if vals else 0


def wait_viewers_leq(limit, timeout=2.5):
    """轮询直到 viewers <= limit（回落基线/归零）；返回 (用时s, 最后 viewers)"""
    t0 = time.time()
    v = None
    while True:
        cur = current_viewers()
        if isinstance(cur, int):
            v = cur
            if v <= limit:
                return time.time() - t0, v
        if time.time() - t0 >= timeout:
            return time.time() - t0, v
        time.sleep(0.1)


# ============================== 基础检查（只读） ==============================

def check_basic():
    print("\n[A] 服务基础接口 ...", flush=True)
    # A1 /api/ping（带重试：服务可能刚被看门狗拉起/重启）
    ping_ok, ping_detail = False, ""
    for _ in range(6):
        code, obj, text, ms, err = get_json("/api/ping", timeout=3.0)
        if code == 200 and isinstance(obj, dict) and obj.get("ok"):
            ping_ok = True
            ping_detail = "HTTP 200 ok=true, %.1f ms" % ms
            break
        ping_detail = "code=%s err=%s text=%s" % (code, err, _trunc(text, 60))
        time.sleep(0.5)
    add("基础", "GET /api/ping", "PASS" if ping_ok else "FAIL", ping_detail)

    # A2 GET /
    code, hdrs, body, ms, err = http_get_raw("/", timeout=5.0)
    has_nexus = b"nexus" in body.lower()
    ct = hdrs.get("content-type", "")
    ok = code == 200 and has_nexus and "html" in ct.lower()
    add("基础", "GET / 200 且含 NEXUS", "PASS" if ok else "FAIL",
        "HTTP %s, %.0f KB, Content-Type=%s, NEXUS 标记=%s, %.1f ms" % (code, len(body) / 1024.0, ct or "-", "有" if has_nexus else "无", ms))

    # A3 /api/stats（原监控数据面没被破坏）
    code, obj, text, ms, err = get_json("/api/stats", timeout=4.0)
    ok = code == 200 and isinstance(obj, dict) and all(k in obj for k in ("cpu", "mem", "gpu"))
    add("基础", "GET /api/stats（P0 数据面）", "PASS" if ok else "FAIL",
        "HTTP %s, 字段=%s, %.1f ms" % (code, ("cpu/mem/gpu 齐全" if ok else _trunc(text, 80)), ms))

    # A4 /api/screen/status 字段（契约 §2.1）
    required = ("ok", "supported", "driver_installed", "active", "width", "height", "fps", "viewers", "driver", "mode", "error")
    code, obj, text, ms, err = get_screen_status()
    if code == 200 and isinstance(obj, dict):
        missing = [k for k in required if k not in obj]
        add("基础", "GET /api/screen/status 字段齐全", "PASS" if not missing else "FAIL",
            "缺=%s" % (missing if missing else "无"))
        add("基础", "screen status 当前值", "INFO",
            "ok=%s supported=%s driver_installed=%s active=%s %sx%s fps=%s viewers=%s driver=%s mode=%s error=%s" % (
                obj.get("ok"), obj.get("supported"), obj.get("driver_installed"), obj.get("active"),
                obj.get("width"), obj.get("height"), obj.get("fps"), obj.get("viewers"),
                obj.get("driver"), obj.get("mode"), obj.get("error")))
    else:
        add("基础", "GET /api/screen/status 字段齐全", "FAIL",
            "HTTP %s: %s（screen_bridge 未就绪/未实现该接口？）" % (code, _trunc(text or err or "", 90)))
    return code, obj, text, ms, err


def check_adb():
    print("\n[B] adb 通道 ...", flush=True)
    rc, out = adb("devices", timeout=10)
    devs = []
    for line in (out or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == SERIAL:
            devs.append(parts[1])
    ok = rc == 0 and "device" in devs
    add("adb", "adb devices 含 %s device" % SERIAL, "PASS" if ok else "FAIL",
        "rc=%s, %s → %s" % (rc, SERIAL, devs[0] if devs else "未出现"))

    rc, out = adb("-s", SERIAL, "reverse", "--list", timeout=10)
    lines = [l.strip() for l in (out or "").splitlines() if "tcp:8765" in l]
    ok = rc == 0 and bool(lines)
    add("adb", "adb reverse --list 含 tcp:8765", "PASS" if ok else "FAIL",
        "rc=%s, 映射=%s" % (rc, lines[0] if lines else _trunc(out, 80)))


def check_tablet():
    print("\n[C] 平板端 ...", flush=True)
    # 平板自己通过 reverse 隧道访问 PC 服务（端到端验证隧道 + 服务）
    rc, out = adb("-s", SERIAL, "shell", "curl -s -m 6 -o /dev/null -w '%{http_code} %{time_total}' http://127.0.0.1:8765/api/ping", timeout=15)
    parts = (out or "").strip().split()
    ok = rc == 0 and len(parts) >= 1 and parts[0] == "200"
    add("平板", "平板端 curl http://127.0.0.1:8765/api/ping → 200", "PASS" if ok else "FAIL",
        "输出=%s（经 adb reverse 隧道）" % _trunc(out, 80))

    rc, out = adb("-s", SERIAL, "shell", "curl -s -m 8 -o /dev/null -w '%{http_code} %{size_download}' http://127.0.0.1:8765/", timeout=18)
    parts = (out or "").strip().split()
    ok = rc == 0 and len(parts) >= 1 and parts[0] == "200"
    add("平板", "平板端 curl http://127.0.0.1:8765/ → 200", "PASS" if ok else "FAIL",
        "输出=%s（页面字节数）" % _trunc(out, 80))

    focus, keyguard, awake = probe_fg_adb()
    if focus is None:
        add("平板", "平板前台窗口", "WARN", "无法探测（adb shell dumpsys window 失败）")
    elif "com.wb.monitor/" in focus:
        add("平板", "平板前台窗口 = com.wb.monitor", "PASS", "focus=%s, keyguard=%s, awake=%s" % (focus, keyguard, awake))
    else:
        add("平板", "平板前台窗口 = com.wb.monitor", "WARN", "当前前台=%s（用户切到别的 App 或 App 已退出）" % focus)


# ============================== 单路 MJPEG ==============================

def check_stream(duration, status_info):
    print("\n[D] 单路 /screen.mjpg（%.1fs）..." % duration, flush=True)
    code, obj = status_info[0], status_info[1]
    if code != 200 or not isinstance(obj, dict):
        add("副屏流", "单路吞吐", "SKIP", "无法读取 /api/screen/status（HTTP %s），跳过流测试" % code)
        return False
    if not obj.get("supported"):
        add("副屏流", "单路吞吐", "SKIP", "supported=false（error=%s），跳过流测试" % obj.get("error"))
        return False
    if not obj.get("driver_installed"):
        add("副屏流", "单路吞吐", "SKIP", "driver_installed=false（error=%s），跳过流测试" % obj.get("error"))
        return False

    base = viewer_baseline()
    if base >= MAX_VIEWERS:
        add("副屏流", "单路吞吐", "SKIP", "已有 %d 路 viewer 占满 MAX_VIEWERS=%d（平板 P1 投屏/他人测试中），无法再开新流" % (base, MAX_VIEWERS))
        return False

    res = stream_once(duration, sample_at=min(2.0, max(0.8, duration / 3.0)),
                      sampler=lambda: (get_json("/api/screen/status", timeout=3.0)[1] or {}).get("viewers"))
    if res["code"] != 200:
        add("副屏流", "GET /screen.mjpg", "SKIP", "HTTP %s: %s" % (res["code"], _trunc(res["body"].replace("\n", " "), 160)))
        return False

    hdrs = res["headers"]
    ct = hdrs.get("content-type", "")
    cc = hdrs.get("cache-control", "")
    ok_ct = ("multipart/x-mixed-replace" in ct.lower()) and ("boundary=nexusframe" in ct.lower())
    ok_cc = "no-store" in cc.lower()
    add("副屏流", "响应头（multipart/boundary/no-store）", "PASS" if (ok_ct and ok_cc) else "FAIL",
        "Content-Type=%s; Cache-Control=%s; Connection=%s; Transfer-Encoding=%s" % (
            ct or "-", cc or "-", hdrs.get("connection", "-"), hdrs.get("transfer-encoding", "-")))

    frames = res["frames"]
    if frames == 0:
        add("副屏流", "单路吞吐", "FAIL", "%.1fs 内 0 帧：ended=%s error=%s first_frame_ms=%s" % (
            duration, res["ended"], res["error"], _s(res["first_frame_ms"])))
        return False

    fps = res["fps"]
    changed = res["changed"]
    static_ratio = 1.0 - (changed / float(frames)) if frames else 0.0
    if frames < 3:
        st, note = "FAIL", "%.1fs 内仅收到 %d 帧（采集未出帧/保活停摆；fps 无法评估）" % (res["span"] or duration, frames)
    elif fps >= 15.0:
        st, note = "PASS", "动态刷新达标"
    elif fps >= 4.0 and static_ratio >= 0.65:
        # 契约 §2.4：同帧不重复发，内容不变可降频到 5fps 保活 → 静止桌面低 fps 属正常（动态场景目标 ≥15fps）
        st, note = "PASS", "静止画面保活模式（%.0f%% 帧内容与上一帧相同，契约允许 ≤5fps 保活；动态场景要求 ≥15fps）" % (static_ratio * 100)
    elif fps >= 10.0:
        st, note = "WARN", "帧率偏低（10~15fps）"
    else:
        st, note = "FAIL", "帧率 <10fps 且画面在持续变化（不是静止保活）"
    add("副屏流", "单路吞吐（动态 ≥15fps / 静止保活 ≥4fps）", st,
        "帧数=%d fps=%.1f 内容变化帧=%d(唯一帧=%d) 平均帧=%.0fKB 最小/最大=%.0f/%.0fKB 总量=%.2fMB 采样时长=%.2fs → %s" % (
            frames, fps, changed, res["unique"], res["avg_bytes"] / 1024.0, res["min_bytes"] / 1024.0,
            res["max_bytes"] / 1024.0, res["bytes"] / 1048576.0, res["span"], note))
    ff = res["first_frame_ms"]
    if ff is None:
        add("副屏流", "首帧延迟", "FAIL", "未收到首帧")
    else:
        st = "PASS" if ff <= 2000 else ("WARN" if ff <= 4000 else "FAIL")
        add("副屏流", "首帧延迟（≤2000ms）", st, "%.0f ms" % ff)

    jok = res["jpeg_ok"]
    st = "PASS" if jok == frames else ("WARN" if jok >= frames * 0.9 else "FAIL")
    add("副屏流", "JPEG 帧完整（FFD8..FFD9）", st, "%d/%d 帧带完整 SOI+EOI" % (jok, frames))

    samp = res.get("sample")
    v = samp if isinstance(samp, int) else None
    exp = base + 1
    if base == 0:
        label = "流进行中 viewers=1"
    else:
        label = "流进行中 viewers=%d（基线 %d + 本路 1）" % (exp, base)
    if v == exp:
        st, detail = "PASS", "流中采样 viewers=%r（基线 %d，应为 %d）" % (samp, base, exp)
    elif v is not None and v > exp:
        st, detail = "PASS", "流中采样 viewers=%r（基线 %d + 本路 1 = %d；另有其它临时 viewer 同时在线）" % (samp, base, exp)
    else:
        st, detail = "FAIL", "流中采样 viewers=%r（基线 %d，应为 %d）" % (samp, base, exp)
    add("副屏流", label, st, detail)

    add("副屏流", "单路读满时长自然结束", "PASS" if res["ended"] == "duration" else "WARN",
        "ended=%s, 实际持续 %.2fs" % (res["ended"], (res["end_ts"] or 0) - res["start_ts"]))

    waited, v_after = wait_viewers_leq(base, timeout=2.5)
    ok_after = v_after is not None and v_after <= base
    if base == 0:
        label = "断开后 viewers 归零（≤2s）"
        detail = "断开后 %.2fs 归零（viewers=%r）" % (waited, v_after)
    else:
        label = "断开后 viewers 回落基线 %d（≤2s）" % base
        detail = "断开后 %.2fs viewers=%r（基线 %d：平板 P1/他人 viewer 仍在，本路已释放）" % (waited, v_after, base)
    add("副屏流", label, "PASS" if ok_after and waited <= 2.0 else ("WARN" if ok_after else "FAIL"), detail)
    return True


# ============================== 动态场景 fps（--motion-probe） ==============================

def _cursor_pos():
    try:
        from ctypes import wintypes
        pt = wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return (pt.x, pt.y)
    except Exception:
        pass
    return None


def _set_cursor_pos(pos):
    try:
        if pos:
            ctypes.windll.user32.SetCursorPos(int(pos[0]), int(pos[1]))
    except Exception:
        pass


def check_motion(duration=5.0):
    """动态场景：后台线程用 POST /api/input {"t":"move"} 让鼠标光标在虚拟屏上快速移动（只移动不点击），
    同时读 /screen.mjpg，测"内容在变"时的真实帧率（契约：动态场景 ≥15fps；静止桌面允许 ≤5fps 保活）。
    结束后把光标位置还原。仅移动光标、不按下任何按键，不影响桌面内容。"""
    print("\n[D2] 动态场景 fps（光标在虚拟屏移动 %.1fs，只 move 不点击）..." % duration, flush=True)
    base = viewer_baseline()
    if base >= MAX_VIEWERS:
        add("副屏流", "动态场景 fps（光标移动）", "SKIP", "已有 %d 路 viewer 占满 MAX_VIEWERS=%d，无法再开新流" % (base, MAX_VIEWERS))
        return
    # 副屏 idle 时先显式 start（与平板 P1 的 /api/screen/start 相同）：否则 mover 线程先发的 /api/input 会拿到 409 副屏未就绪
    code0, obj0, _, _, _ = get_screen_status()
    if code0 == 200 and isinstance(obj0, dict) and obj0.get("active") is False:
        print("    副屏当前 inactive → 先 POST /api/screen/start 预热（避免 /api/input 在启动期间 409 副屏未就绪）", flush=True)
        post_json("/api/screen/start", timeout=25)
    stop = threading.Event()
    st = {"sent": 0, "ok": 0, "fail": 0, "last_err": None}
    orig = _cursor_pos()

    def mover():
        i = 0
        while not stop.is_set():
            x = 0.10 + 0.80 * ((i % 24) / 23.0)
            y = 0.30 if ((i // 24) % 2 == 0) else 0.70
            code, obj, text, _ = post_json("/api/input", {"t": "move", "x": round(x, 4), "y": y}, timeout=1.5)
            st["sent"] += 1
            if code == 200 and isinstance(obj, dict) and obj.get("ok"):
                st["ok"] += 1
            else:
                st["fail"] += 1
                st["last_err"] = "HTTP %s %s" % (code, _trunc(text, 60))
            i += 1
            stop.wait(0.07)

    th = threading.Thread(target=mover, daemon=True)
    th.start()
    time.sleep(0.15)
    try:
        res = stream_once(duration, sample_at=duration / 2.0,
                          sampler=lambda: (get_json("/api/screen/status", timeout=3.0)[1] or {}).get("viewers"))
    finally:
        stop.set()
        th.join(timeout=2.0)
        _set_cursor_pos(orig)

    frames = res["frames"]
    if st["ok"] == 0 and st["sent"] >= 1:
        # /api/input 注入不可用（典型：宿主机 SendInput 被系统级阻塞，screen_bridge 回 input busy / 超时）
        # → 回退：在虚拟屏上开一个 Tk 动画窗驱动画面变化，同样能测"内容在变"时的动态帧率
        add("副屏流", "input move 注入（驱动画面变化）", "WARN",
            "发送=%d 成功=0 失败=%d 最后错误: %s → /api/input 不可用，回退用虚拟屏 Tk 动画窗驱动动态画面" % (
                st["sent"], st["fail"], st["last_err"] or "-"))
        _check_motion_window(duration, base)
        return
    if res["code"] != 200 or frames < 3:
        add("副屏流", "动态场景 fps（光标移动）", "FAIL",
            "code=%s frames=%d ended=%s error=%s body=%s" % (res["code"], frames, res["ended"], _trunc(res["error"], 50), _trunc(res["body"], 80)))
        return
    fps = res["fps"]
    stv = "PASS" if fps >= 15.0 else ("WARN" if fps >= 10.0 else "FAIL")
    add("副屏流", "动态场景 fps（目标 ≥15fps）", stv,
        "帧数=%d fps=%.1f 内容变化帧=%d(唯一帧=%d) 平均帧=%.0fKB 首帧=%.0fms 采样=%.2fs" % (
            frames, fps, res["changed"], res["unique"], res["avg_bytes"] / 1024.0,
            res["first_frame_ms"] or 0.0, res["span"]))
    add("副屏流", "input move 注入（驱动画面变化）", "PASS" if st["ok"] >= max(1, st["sent"] * 0.8) else "WARN",
        "发送=%d 成功=%d 失败=%d 速率=%.1f/s %s" % (st["sent"], st["ok"], st["fail"], st["ok"] / max(0.001, duration),
                                                   ("最后错误: " + st["last_err"]) if st["last_err"] else ""))
    _motion_after(base)


def _motion_after(base):
    waited, v_after = wait_viewers_leq(base, timeout=2.5)
    ok_after = v_after is not None and v_after <= base
    if base == 0:
        label = "动态测试断开后 viewers 归零"
        detail = "%.2fs 后 viewers=%r" % (waited, v_after)
    else:
        label = "动态测试断开后 viewers 回落基线 %d" % base
        detail = "%.2fs 后 viewers=%r（基线 %d）" % (waited, v_after, base)
    add("副屏流", label, "PASS" if ok_after and waited <= 2.0 else ("WARN" if ok_after else "FAIL"), detail)


def _find_tk_python():
    """找一个能 import tkinter 的 python：优先当前解释器，其次 %LOCALAPPDATA%\\Programs\\Python\\Python3*\\python.exe"""
    cands = [sys.executable]
    base = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Python")
    try:
        for d in sorted(os.listdir(base), reverse=True):
            cands.append(os.path.join(base, d, "python.exe"))
    except Exception:
        pass
    for c in cands:
        if not c or not os.path.isfile(c):
            continue
        try:
            r = subprocess.run([c, "-c", "import tkinter"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=10, creationflags=CREATE_NO_WINDOW)
            if r.returncode == 0:
                return c
        except Exception:
            continue
    return None


def _start_motion_window(rect, seconds):
    """在虚拟屏上起 Tk 动画窗（子进程）；返回 (Popen|None, 说明)"""
    if not rect or len(rect) != 4:
        return None, "拿不到虚拟屏 rect"
    py = _find_tk_python()
    if not py:
        return None, "未找到带 tkinter 的 python（当前解释器无 tkinter，且系统 Python 不可用）"
    script = os.path.join(HERE, "_motion_win.py")
    if not os.path.isfile(script):
        return None, "缺少辅助脚本 tests/_motion_win.py"
    x, y, w, h = [int(v) for v in rect]
    wx, wy, ww, wh = x + 40, y + 40, min(960, max(320, w - 80)), min(600, max(240, h - 80))
    try:
        p = subprocess.Popen([py, script, str(wx), str(wy), str(ww), str(wh), "%.1f" % seconds],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except Exception as e:
        return None, "拉起动画窗失败: %r" % (e,)
    time.sleep(1.0)                      # 等 Tk 建窗 + 首帧绘制
    if p.poll() is not None:
        err = ""
        try:
            err = p.stderr.read().decode("utf-8", "replace")[-140:]
        except Exception:
            pass
        return None, "动画窗提前退出 rc=%s %s" % (p.returncode, err.replace("\n", " "))
    return p, "Tk 动画窗 @ +%d+%d %dx%d（%s）" % (wx, wy, ww, wh, py)


def _check_motion_window(duration, base):
    print("    （回退）虚拟屏上开 Tk 动画窗驱动画面变化 %.1fs ..." % duration, flush=True)
    code, obj, _, _, _ = get_screen_status()
    rect = obj.get("rect") if isinstance(obj, dict) else None
    proc, note = _start_motion_window(rect, duration + 2.0)
    if proc is None:
        add("副屏流", "动态场景 fps（动画窗回退）", "SKIP", note)
        _motion_after(base)
        return
    try:
        res = stream_once(duration, sample_at=duration / 2.0,
                          sampler=lambda: (get_json("/api/screen/status", timeout=3.0)[1] or {}).get("viewers"))
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=4)
        except Exception:
            pass
        try:
            proc.stderr.close()
        except Exception:
            pass
    frames = res["frames"]
    if res["code"] != 200 or frames < 3:
        add("副屏流", "动态场景 fps（动画窗回退）", "FAIL",
            "code=%s frames=%d ended=%s error=%s；%s" % (res["code"], frames, res["ended"], _trunc(res["error"], 50), note))
        _motion_after(base)
        return
    fps = res["fps"]
    changed = res["changed"]
    ratio = changed / float(frames) if frames else 0.0
    if fps >= 15.0:
        stv = "PASS"
    elif fps >= 10.0:
        stv = "WARN"
    else:
        stv = "FAIL"
    add("副屏流", "动态场景 fps（动画窗回退，目标 ≥15fps）", stv,
        "帧数=%d fps=%.1f 内容变化帧=%d(唯一帧=%d, %.0f%% 帧在变) 平均帧=%.0fKB 最大帧=%.0fKB 首帧=%.0fms 采样=%.2fs；%s" % (
            frames, fps, changed, res["unique"], ratio * 100, res["avg_bytes"] / 1024.0,
            res["max_bytes"] / 1024.0, res["first_frame_ms"] or 0.0, res["span"], note))
    _motion_after(base)


# ============================== 并发 2 viewer ==============================

def check_concurrent(cdur):
    print("\n[E] 并发 2 viewer（%.1fs）..." % cdur, flush=True)
    base = viewer_baseline()
    if base >= MAX_VIEWERS:
        add("并发", "2 路并发 viewer", "SKIP", "已有 %d 路 viewer 占满 MAX_VIEWERS=%d（平板 P1 投屏/他人测试中），无法再开新流" % (base, MAX_VIEWERS))
        return False
    if base == 1:
        # 基线已有 1 路常驻（通常是平板 P1 投屏页）：再开 1 路 → 2/2 满载，验证并发上限与释放回落
        print("    （基线 viewers=1：平板 P1 投屏页在线，本轮测 1 路常驻 + 1 路本脚本 = 2/2 满载）", flush=True)
        res = stream_once(cdur, sample_at=cdur / 2.0, sampler=current_viewers)
        if res["code"] != 200 or res["frames"] < 3:
            add("并发", "满载并发（常驻 1 路 + 本路 1 路 = 2/2）", "SKIP" if res["code"] == 503 else "FAIL",
                "本路 HTTP %s frames=%d body=%s" % (res["code"], res["frames"], _trunc(res["body"], 80)))
            return False
        samp = res.get("sample")
        if samp == 2:
            st, detail = "PASS", "本路 HTTP 200 帧数=%d fps=%.1f 平均帧=%.0fKB 流中 viewers=%r（基线 1 + 本路 1 = 2/2 满载）" % (
                res["frames"], res["fps"], res["avg_bytes"] / 1024.0, samp)
        elif isinstance(samp, int) and samp > 2:
            st, detail = "PASS", "本路 HTTP 200 帧数=%d fps=%.1f 流中 viewers=%r（≥2：常驻 1 + 本路 1 + 其它临时 viewer）" % (res["frames"], res["fps"], samp)
        else:
            st, detail = "FAIL", "本路 HTTP 200 帧数=%d fps=%.1f 流中 viewers=%r（基线 1，应为 2）" % (res["frames"], res["fps"], samp)
        add("并发", "满载并发（常驻 1 路 + 本路 1 路 = 2/2）", st, detail)
        waited, v_after = wait_viewers_leq(1, timeout=2.5)
        ok_after = v_after is not None and v_after <= 1
        add("并发", "本路断开后 viewers 回落基线 1（≤2s）", "PASS" if ok_after and waited <= 2.0 else ("WARN" if ok_after else "FAIL"),
            "关闭 socket 后 %.2fs viewers=%r（常驻 1 路仍在，本路名额已释放）" % (waited, v_after))
        add("并发", "A/B 双流（基线 0 时两路各 4s）", "SKIP", "平板 P1 投屏页正占用 1 路 viewer；让平板离开 P1 页或重启服务（平板回默认页）后再跑可验证 A/B 双流")
        return True
    def _run_ab():
        results = {}
        barrier = threading.Barrier(2)

        def worker(key):
            def sampler():
                return (get_json("/api/screen/status", timeout=3.0)[1] or {}).get("viewers")
            barrier.wait(timeout=5)
            results[key] = stream_once(cdur, sample_at=cdur / 2.0, sampler=sampler)

        ts = [threading.Thread(target=worker, args=(k,), daemon=True) for k in ("A", "B")]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=cdur + 15)
        return results.get("A"), results.get("B")

    mark = log_mark()
    a, b = _run_ab()
    if not a or not b or a["code"] != 200 or b["code"] != 200:
        bodies = " ".join((r.get("body") or "") for r in (a, b) if r).lower()
        if 503 in (a["code"] if a else 0, b["code"] if b else 0) and "viewer" in bodies:
            # 可能撞上平板/他人的瞬时探针（开流瞬间占满 2 个名额）→ 等 1.2s 确认基线仍为 0 后重试一次
            print("    （503 viewer limit：可能有瞬时探针占用名额，1.2s 后重试一次）", flush=True)
            time.sleep(1.2)
            if viewer_baseline(2, 0.2) == 0:
                mark = log_mark()
                a, b = _run_ab()
    if not a or not b or a["code"] != 200 or b["code"] != 200:
        code_a = a["code"] if a else "?"
        code_b = b["code"] if b else "?"
        bodies = " ".join((r.get("body") or "") for r in (a, b) if r).lower()
        if 503 in (code_a, code_b) and "viewer" in bodies:
            add("并发", "2 路并发 viewer", "SKIP",
                "503 viewer limit reached（已有其它 viewer 占用 MAX_VIEWERS=2，可能平板 P1 或他人测试中）：A=HTTP %s B=HTTP %s" % (code_a, code_b))
        else:
            add("并发", "2 路并发 viewer", "SKIP" if (200 not in (code_a, code_b)) else "FAIL",
                "A=HTTP %s (%s 帧, %s) B=HTTP %s (%s 帧, %s)" % (
                    code_a, a["frames"] if a else "-", _trunc((a or {}).get("body"), 60),
                    code_b, b["frames"] if b else "-", _trunc((b or {}).get("body"), 60)))
        return False

    for k, r in (("A", a), ("B", b)):
        static_ratio = 1.0 - (r["changed"] / float(r["frames"])) if r["frames"] else 0.0
        if r["fps"] >= 10.0 or (r["fps"] >= 4.0 and static_ratio >= 0.65):
            st = "PASS"
        elif r["fps"] >= 5.0:
            st = "WARN"
        else:
            st = "FAIL"
        add("并发", "viewer %s 帧率（≥10fps，静止保活 ≥4fps）" % k, st,
            "帧数=%d fps=%.1f 内容变化帧=%d 平均帧=%.0fKB ended=%s" % (
                r["frames"], r["fps"], r["changed"], r["avg_bytes"] / 1024.0, r["ended"]))

    seen = [r.get("sample") for r in (a, b)]
    add("并发", "并发中 viewers=2", "PASS" if 2 in seen else "FAIL", "两路各自采样到的 viewers=%r" % (seen,))

    waited, v_after = wait_viewers_leq(0, timeout=3.0)
    add("并发", "2 路断开后 viewers 归零（≤2s）", "PASS" if v_after == 0 and waited <= 2.0 else ("WARN" if v_after == 0 else "FAIL"),
        "关闭 socket 后 %.2fs 归零（viewers=%r）" % (waited, v_after))

    new = log_since(mark)
    rel = [l.strip() for l in new if re.search(r"viewer|mjpg|stream|screen|client|push|采集|stop", l, re.I)]
    if rel:
        add("并发", "测试期间服务日志（节选）", "INFO", " | ".join(x.split("  ", 1)[-1] for x in rel[-4:]))
    return True


# ============================== --replug-sim ==============================

def sim_reverse_replug():
    print("\n[F1] reverse 丢失 → 自动重建 → 补拉 App ...", flush=True)
    mark = log_mark()
    rc, out = adb("-s", SERIAL, "reverse", "--remove", "tcp:8765", timeout=10)
    t0 = time.time()
    rebuilt, at, gone_seen = False, None, False
    while time.time() - t0 < 8.0:
        rc2, lst = adb("-s", SERIAL, "reverse", "--list", timeout=8)
        if rc2 == 0 and "tcp:8765" in (lst or ""):
            rebuilt, at = True, time.time() - t0
            break
        gone_seen = True
        time.sleep(0.12)
    # 服务是 1.5s 轮询：adb 里映射已出现时，monitor_service 的 "reverse mapping re-created" 日志可能晚 ~1.5s 才落盘；
    # 随后的 "reverse re-created: ... -> dashboard relaunch ok/throttled" 还要等 am start 返回（再晚 0.3~0.8s），
    # 所以这里一直等到"补拉结果"那一行出现（或 4s 超时）再判定。
    t_log = time.time()
    while time.time() - t_log < 4.0:
        new = log_since(mark)
        if any(re.search(r"reverse re-created:|relaunch (ok|FAILED|throttled)|relaunch throttled", l) for l in new):
            break
        time.sleep(0.2)
    new = log_since(mark)

    def _rel(pat):
        return [l.strip().split("  ", 1)[-1] for l in new if pat in l]

    rec = _rel("reverse mapping re-created")
    ok_time = rebuilt and at is not None and at <= 4.0
    add("拔插模拟", "reverse --remove 后自动重建（≤2s 预期）", "PASS" if ok_time else "FAIL",
        "重建用时 %.2fs%s；remove rc=%s (%s)；日志: %s" % (
            at if at is not None else -1.0, "" if gone_seen else "（首查已恢复）", rc, _trunc(out, 40),
            rec[-1] if rec else "未见 reverse mapping re-created"))

    # 重建后是否顺带补拉 App（Q11：≥3s 节流；若恰好距上次 am start 不足 3s 会被节流，属正常）
    relaunched = _rel("reverse re-created:") or _rel("relaunch throttled") or _rel("relaunch ok") or _rel("relaunch FAILED")
    focus, keyguard, awake = probe_fg_adb()
    if relaunched:
        add("拔插模拟", "重建后补拉 App（Q11）", "PASS" if any("relaunch ok" in x or "throttled" in x for x in relaunched) else "FAIL",
            "日志: %s；平板当前前台=%s" % (" | ".join(relaunched[-2:]), focus))
    else:
        add("拔插模拟", "重建后补拉 App（Q11）", "WARN", "日志未见 reverse re-created/relaunch 行（可能服务旧代码未重启）；当前前台=%s" % focus)
    add("拔插模拟", "重建后平板前台 = com.wb.monitor", "PASS" if "com.wb.monitor/" in (focus or "") else "WARN",
        "focus=%s keyguard=%s awake=%s" % (focus, keyguard, awake))

    # 重建后的隧道端到端可用
    rc, out = adb("-s", SERIAL, "shell", "curl -s -m 6 -o /dev/null -w '%{http_code}' http://127.0.0.1:8765/api/ping", timeout=15)
    add("拔插模拟", "重建后平板端访问 /api/ping → 200", "PASS" if out.strip().endswith("200") else "FAIL", "输出=%s" % _trunc(out, 60))

    # 正常静默期：不应反复 am start（等 6s 看日志有没有新的 Starting/relaunch/retry）
    mark2 = log_mark()
    time.sleep(6.0)
    new2 = log_since(mark2)
    spam = [l.strip().split("  ", 1)[-1] for l in new2 if re.search(r"dashboard launched|relaunch|dashboard launch retry|Starting:", l)]
    add("拔插模拟", "映射正常时 6s 内不重复 am start", "PASS" if not spam else "FAIL", "新增 am start 相关日志: %s" % (spam[:3] or "无"))
    return rebuilt


def sim_force_stop_fallback():
    print("\n[F2] 前台兜底：force-stop 后窗口期内被补拉 ...", flush=True)
    t_conn = last_connect_time()
    now = time.time()
    if t_conn is None:
        add("拔插模拟", "force-stop 兜底补拉", "SKIP", "service.log 中没有 'device connected' 记录")
        return
    elapsed = now - t_conn
    win_left = FALLBACK_WINDOW - elapsed
    if win_left < 6.5:
        add("拔插模拟", "force-stop 兜底补拉", "SKIP",
            "距最近一次连接已 %.0fs（兜底只在连接后前 %.0fs 内生效且最多补拉一次）；重新插拔或重启服务后 60s 内再跑 --replug-sim" % (elapsed, FALLBACK_WINDOW))
        return
    focus, keyguard, awake = probe_fg_adb()
    if keyguard is not False or awake is not True:
        add("拔插模拟", "force-stop 兜底补拉", "SKIP", "平板锁屏/息屏（keyguard=%s awake=%s），按设计不补拉" % (keyguard, awake))
        return
    if "com.wb.monitor/" not in (focus or ""):
        add("拔插模拟", "force-stop 兜底补拉", "SKIP", "force-stop 前平板前台不是 com.wb.monitor（focus=%s），无法判定是否被补拉" % focus)
        return

    mark = log_mark()
    t0 = time.time()
    rc, out = adb("-s", SERIAL, "shell", "am force-stop com.wb.monitor", timeout=12)
    left = False
    while time.time() - t0 < 2.0:
        f2, _, _ = probe_fg_adb()
        if "com.wb.monitor/" not in (f2 or ""):
            left = True
            break
        time.sleep(0.1)
    if not left:
        add("拔插模拟", "force-stop 兜底补拉", "FAIL", "am force-stop 后 2s 内 App 仍在前台（rc=%s out=%s）" % (rc, _trunc(out, 50)))
        return
    budget = max(6.0, min(11.0, win_left - 1.0))
    ok, dt, f3 = wait_foreground(lambda f: "com.wb.monitor/" in f, timeout=budget, interval=0.3)
    total = time.time() - t0
    new = log_since(mark)
    rel = [l.strip().split("  ", 1)[-1] for l in new if "foreground" in l or "relaunch" in l or "dashboard launched" in l]
    if ok:
        detail = "force-stop 后 %.1fs 被前台兜底补拉回前台；日志: %s" % (total, " | ".join(rel[-2:]) if rel else "无")
    else:
        detail = "force-stop 后 %.1fs 内未回到前台（最后 focus=%s）；日志: %s" % (total, f3, " | ".join(rel[-2:]) if rel else "无")
    add("拔插模拟", "force-stop 兜底补拉（连接后 %ds）" % int(elapsed), "PASS" if ok else "FAIL", detail)


# ============================== --screen-cycles ==============================

def wait_monitor_count(target, timeout=3.0):
    """等 Windows 活动显示器数到达 target（驱动 REMOVE/ADD 后系统拓扑更新有几百 ms 延迟）。
    返回 (ok, 最后观测值, 用时s)；target 为 None 时只做一次采样。"""
    t0 = time.time()
    m = display_count()
    if target is None:
        return True, m, 0.0
    while time.time() - t0 < timeout:
        m = display_count()
        if m == target:
            return True, m, time.time() - t0
        time.sleep(0.1)
    return False, m, time.time() - t0


def sim_screen_cycles():
    print("\n[G] 副屏 start/stop 回环 ...", flush=True)
    mark = log_mark()
    # 归零到 idle 基线
    post_json("/api/screen/stop", timeout=12)
    time.sleep(0.8)
    code, obj, text, _, err = get_screen_status()
    if code != 200 or not isinstance(obj, dict):
        add("副屏回环", "screen start/stop", "SKIP", "无法读取 /api/screen/status（HTTP %s: %s）" % (code, _trunc(text, 60)))
        return
    if not obj.get("supported") or not obj.get("driver_installed"):
        add("副屏回环", "screen start/stop", "SKIP", "supported=%s driver_installed=%s error=%s" % (
            obj.get("supported"), obj.get("driver_installed"), obj.get("error")))
        return
    m_idle, dx_idle, _ = display_snapshot()
    add("副屏回环", "idle 基线", "INFO", "active=%s viewers=%s; %s" % (obj.get("active"), obj.get("viewers"), snap_str(m_idle, dx_idle)))
    if obj.get("active") is not False:
        # stop 没生效就不硬测了
        add("副屏回环", "idle 基线 active=false", "FAIL", "POST /api/screen/stop 后 active=%s" % obj.get("active"))
        return

    # ---- 1) start 幂等（重复 start 不重复加屏） ----
    c1, s1, r1, _ = post_json("/api/screen/start", timeout=15)
    time.sleep(0.3)
    _, m_on1, mon_wait1 = wait_monitor_count((m_idle + 1) if m_idle is not None else None, timeout=2.5)
    dx_on1, _ = dxcam_output_count()
    c2, s2, r2, _ = post_json("/api/screen/start", timeout=15)
    time.sleep(0.6)
    m_on2, dx_on2, _ = display_snapshot()
    ok1 = c1 == 200 and isinstance(s1, dict) and bool(s1.get("ok"))
    ok2 = c2 == 200 and isinstance(s2, dict) and bool(s2.get("ok"))
    add("副屏回环", "POST /api/screen/start → ok=true", "PASS" if (ok1 and ok2) else "FAIL",
        "start#1 HTTP %s ok=%s (%s); start#2 ok=%s (%s)" % (
            c1, s1.get("ok") if isinstance(s1, dict) else None, _trunc(r1, 60),
            s2.get("ok") if isinstance(s2, dict) else None, _trunc(r2, 60)))
    appeared = (m_idle is None) or (m_on1 is not None and m_on1 == m_idle + 1) or (dx_idle is not None and dx_on1 is not None and dx_on1 == dx_idle + 1)
    add("副屏回环", "start 后虚拟屏出现（显示器数 +1）", "PASS" if appeared else "FAIL",
        "%s → %s（显示器数 %.2fs 后到位；mode=%s %sx%s）" % (
            snap_str(m_idle, dx_idle), snap_str(m_on1, dx_on1), mon_wait1,
            (s1 or {}).get("mode") if isinstance(s1, dict) else "?",
            (s1 or {}).get("width") if isinstance(s1, dict) else "?",
            (s1 or {}).get("height") if isinstance(s1, dict) else "?"))
    same = (m_on2 == m_on1) and (dx_on2 == dx_on1 if (dx_on1 is not None and dx_on2 is not None) else True)
    add("副屏回环", "重复 start 幂等（输出数不增、viewers=0）", "PASS" if (same and ok2) else "FAIL",
        "start#1 后 %s → start#2 后 %s; viewers=%s" % (snap_str(m_on1, dx_on1), snap_str(m_on2, dx_on2),
                                                       (s2 or {}).get("viewers") if isinstance(s2, dict) else "?"))

    # ---- 2) 虚拟屏运行中 stop → 流 2~3s 内 EOF/断开，viewers 归零 ----
    out = {}
    prog = {"frames": 0}
    first = threading.Event()

    def reader():
        out.update(stream_once(9.0, on_first_frame=first.set,
                               on_frame=lambda n: prog.__setitem__("frames", prog["frames"] + 1)))

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    first.wait(7.0)                       # 等首帧（相机打开 + 编码，正常 <1s）
    tw = time.time()
    while time.time() - tw < 3.0 and prog["frames"] < 3:   # 再等攒到 3 帧，确保采集真的在跑
        time.sleep(0.05)
    code, st_mid, _, _, _ = get_screen_status()
    v_mid = st_mid.get("viewers") if isinstance(st_mid, dict) else None
    frames_mid = prog["frames"]
    add("副屏回环", "运行中：流已出帧且 viewers=1", "PASS" if (frames_mid >= 1 and v_mid == 1) else "FAIL",
        "已收帧=%d viewers=%s capturing=%s fps_actual=%s" % (
            frames_mid, v_mid, st_mid.get("capturing") if isinstance(st_mid, dict) else "?",
            st_mid.get("fps_actual") if isinstance(st_mid, dict) else "?"))

    t_stop = time.time()
    c_stop, s_stop, r_stop, _ = post_json("/api/screen/stop", timeout=15)
    th.join(timeout=5.0)
    still_alive = th.is_alive()
    t_end = out.get("end_ts") or time.time()
    eof_lat = t_end - t_stop
    ended = out.get("ended")
    ok_stop = (not still_alive) and ended in ("eof", "socket_error") and eof_lat <= 3.5
    add("副屏回环", "运行中 stop → 流 2~3s 内 EOF/断开", "PASS" if ok_stop else "FAIL",
        "stop 后 %.2fs 流%s（已收帧=%s ended=%s error=%s）；stop 响应 ok=%s active=%s" % (
            eof_lat, "断开(EOF)" if ended == "eof" else "结束(%s)" % ended, out.get("frames"), ended,
            _trunc(out.get("error"), 40), (s_stop or {}).get("ok") if isinstance(s_stop, dict) else "?",
            (s_stop or {}).get("active") if isinstance(s_stop, dict) else "?"))

    waited, v_after = wait_viewers(0, timeout=3.0)
    add("副屏回环", "stop 后 viewers 归零", "PASS" if v_after == 0 else "FAIL", "%.2fs 后 viewers=%r" % (waited, v_after))
    code, st_after, _, _, _ = get_screen_status(timeout=3.0)
    active_after = st_after.get("active") if isinstance(st_after, dict) else None
    _, mon_after, mon_wait = wait_monitor_count(m_idle, timeout=3.0)
    dx_after, _ = dxcam_output_count()
    ok_removed = c_stop == 200 and active_after is False and (m_idle is None or mon_after == m_idle)
    add("副屏回环", "stop 后虚拟屏移除（active=false，显示器数恢复）", "PASS" if ok_removed else "FAIL",
        "active=%s viewers=%s; %s → stop 后 %.2fs %s" % (
            active_after, st_after.get("viewers") if isinstance(st_after, dict) else "?",
            snap_str(m_idle, dx_idle), mon_wait, snap_str(mon_after, dx_after)))

    # ---- 3) start/stop ×3 无残留 ----
    cycles = []
    for i in range(3):
        ca, sa, ra, _ = post_json("/api/screen/start", timeout=15)
        time.sleep(0.25)
        _, m_on, _w1 = wait_monitor_count(m_on1, timeout=2.5)
        dx_on, _ = dxcam_output_count()
        cb, sb, rb, _ = post_json("/api/screen/stop", timeout=15)
        time.sleep(0.25)
        _, m_off, _w2 = wait_monitor_count(m_idle, timeout=2.5)
        dx_off, _ = dxcam_output_count()
        cycles.append({"start_ok": ca == 200 and isinstance(sa, dict) and bool(sa.get("ok")),
                       "stop_ok": cb == 200 and isinstance(sb, dict) and sb.get("active") is False,
                       "on": m_on, "off": m_off, "dx_on": dx_on, "dx_off": dx_off})
    cycles_ok = all(c["start_ok"] and c["stop_ok"] and (m_idle is None or c["off"] == m_idle)
                    and (m_idle is None or c["on"] == m_on1) for c in cycles)
    add("副屏回环", "start/stop ×3 无残留（输出数 开/关 一致）", "PASS" if cycles_ok else "FAIL",
        "3 轮 显示器(开/关)=%s dxcam(开/关)=%s ok=%s" % (
            ["%s/%s" % (c["on"], c["off"]) for c in cycles],
            ["%s/%s" % (_s(c["dx_on"]), _s(c["dx_off"])) for c in cycles],
            ["%s%s" % ("S" if c["start_ok"] else "s", "T" if c["stop_ok"] else "t") for c in cycles]))

    code, st_fin, _, _, _ = get_screen_status(timeout=3.0)
    mon_fin, dx_fin, _ = display_snapshot()
    fin_ok = isinstance(st_fin, dict) and st_fin.get("active") is False and st_fin.get("viewers") == 0 and (m_idle is None or mon_fin == m_idle)
    add("副屏回环", "3 轮后最终状态正常无残留", "PASS" if fin_ok else "FAIL",
        "active=%s viewers=%s fps=%s error=%s; %s（idle 基线 %s）" % (
            st_fin.get("active") if isinstance(st_fin, dict) else "?",
            st_fin.get("viewers") if isinstance(st_fin, dict) else "?",
            st_fin.get("fps") if isinstance(st_fin, dict) else "?",
            st_fin.get("error") if isinstance(st_fin, dict) else "?",
            snap_str(mon_fin, dx_fin), snap_str(m_idle, dx_idle)))

    # 回环期间 screen_bridge 不应有新异常（traceback / FATAL / crashed / open camera failed）
    new = log_since(mark)
    bad = [l.strip().split("  ", 1)[-1] for l in new
           if ("screen_bridge.py" in l) or ("[screen]" in l and re.search(r"error|failed|FATAL|crashed|Traceback", l, re.I))]
    add("副屏回环", "回环期间 screen_bridge 无异常日志", "PASS" if not bad else "FAIL",
        "新增异常=%s" % (_trunc(" | ".join(bad[-3:]), 150) if bad else "无"))


# ============================== --adb-bounce ==============================

def sim_adb_bounce():
    print("\n[H] adb kill-server → 服务自愈 ...", flush=True)
    mark = log_mark()
    rc, out = adb("kill-server", timeout=10)
    t0 = time.time()
    time.sleep(2.5)   # 先给常驻服务自己 ensure_adb_server 的机会（此期间脚本不碰 adb.exe）
    ok, at = False, None
    while time.time() - t0 < 18.0:
        rc2, lst = adb("-s", SERIAL, "reverse", "--list", timeout=6)
        if rc2 == 0 and "tcp:8765" in (lst or ""):
            ok, at = True, time.time() - t0
            break
        time.sleep(0.5)
    time.sleep(1.0)
    new = log_since(mark)
    rel = [l.strip().split("  ", 1)[-1] for l in new if re.search(r"adb server|reverse mapping|device (connected|disconnected|absent)|ext device state", l)]
    add("adb 自愈", "adb kill-server → 自动拉起 server + 重建 reverse", "PASS" if ok else "FAIL",
        "%.2fs 后 reverse 恢复；日志: %s" % (at if at is not None else -1.0, _trunc(" | ".join(rel[-5:]), 150)))
    false_lines = [l.strip().split("  ", 1)[-1] for l in new if ("device disconnected" in l) or ("ext device state -> False" in l)]
    add("adb 自愈", "adb server 重启不误报平板断开", "PASS" if not false_lines else "FAIL",
        "误报=%s" % (false_lines[:2] if false_lines else "无"))
    code, obj, _, _, _ = get_json("/api/ping", timeout=3.0)
    add("adb 自愈", "恢复后 /api/ping", "PASS" if code == 200 else "FAIL", "HTTP %s" % code)


# ============================== --reconnect ==============================

def sim_reconnect():
    print("\n[I] adb reconnect 瞬时抖动 ...", flush=True)
    mark = log_mark()
    rc, out = adb("-s", SERIAL, "reconnect", timeout=10)
    t0 = time.time()
    ok, at = False, None
    while time.time() - t0 < 12.0:
        rc2, lst = adb("-s", SERIAL, "reverse", "--list", timeout=6)
        if rc2 == 0 and "tcp:8765" in (lst or ""):
            ok, at = True, time.time() - t0
            break
        time.sleep(0.3)
    time.sleep(4.0)   # 多观察几轮，确认没有延迟误报
    new = log_since(mark)
    false_lines = [l.strip().split("  ", 1)[-1] for l in new if ("device disconnected" in l) or ("ext device state -> False" in l)]
    rel = [l.strip().split("  ", 1)[-1] for l in new if re.search(r"adb states|device absent|back online|jitter|reverse|disconnected|ext device", l)]
    add("抖动模拟", "adb reconnect 后 reverse 恢复且不误报断开", "PASS" if (ok and not false_lines) else "FAIL",
        "%.2fs 后 reverse 恢复；误报=%s；日志: %s" % (at if at is not None else -1.0, false_lines[:2] if false_lines else "无", _trunc(" | ".join(rel[-4:]), 140)))
    focus, _, _ = probe_fg_adb()
    add("抖动模拟", "抖动后平板前台 = com.wb.monitor", "PASS" if "com.wb.monitor/" in (focus or "") else "WARN", "focus=%s" % focus)


# ============================== --watch-replug（配合物理拔插观测） ==============================

def watch_replug(duration=60.0):
    """观测一次真实物理拔插：请操作者在开始后拔出平板（≥6s）再插回。只读轮询 status/显示器数/日志，不做任何注入。"""
    print("\n[J] 拔插观测（%.0fs）：请现在【拔出平板】，等 6~8s 再【插回】... " % duration, flush=True)
    mark = log_mark()
    t0 = time.time()
    timeline = []
    last_key = None
    mon_idle_seen = False
    while time.time() - t0 < duration:
        code, obj, _, _, _ = get_json("/api/screen/status", timeout=2.0)
        m = display_count()
        if code == 200 and isinstance(obj, dict):
            key = (obj.get("active"), obj.get("viewers"), m, obj.get("capturing"))
            if key != last_key:
                last_key = key
                timeline.append((time.time() - t0, "active=%s viewers=%s capturing=%s 显示器数=%s" % (
                    obj.get("active"), obj.get("viewers"), obj.get("capturing"), m)))
                print("    +%5.1fs  %s" % timeline[-1], flush=True)
            if m == 1 and obj.get("active") is False and obj.get("viewers") == 0:
                mon_idle_seen = True
        time.sleep(0.25)
    new = log_since(mark, max_lines=2000)

    def find(pat, start=0):
        for i in range(start, len(new)):
            if pat in new[i]:
                return i
        return -1

    i_disc = find("device disconnected: %s" % SERIAL)
    i_ext_f = find("ext device state -> False", max(0, i_disc))
    i_teardown = find("device disconnected -> teardown", max(0, i_disc))
    i_remove = find("REMOVE display", max(0, i_teardown if i_teardown >= 0 else i_disc))
    i_stopped = find("stopped (ok)", max(0, i_remove))
    i_conn = find("device connected: %s" % SERIAL, max(0, i_disc + 1))
    i_ext_t = find("ext device state -> True", max(0, i_conn))

    add("拔插观测", "拔出 → device disconnected + ext device state -> False", "PASS" if (i_disc >= 0 and i_ext_f >= 0) else "FAIL",
        "日志: %s" % _trunc(" | ".join(l.strip().split("  ", 1)[-1] for l in new[i_disc:i_disc + 3]) if i_disc >= 0 else "未出现 device disconnected（是否拔了又很快插回 <3s 去抖？）", 150))
    add("拔插观测", "on_device(False) → screen_bridge teardown + REMOVE 虚拟屏", "PASS" if (i_teardown >= 0 and i_remove >= 0 and i_stopped >= 0) else "FAIL",
        "日志: %s" % _trunc(" | ".join(l.strip() for l in new[max(0, i_teardown):(i_stopped if i_stopped >= 0 else i_teardown + 1) + 1]) if i_teardown >= 0 else "未见 teardown/REMOVE 日志", 170))
    add("拔插观测", "拔出后虚拟屏消失（active=false, viewers=0, 显示器数=1）", "PASS" if mon_idle_seen else "FAIL",
        "轮询观测到 idle 状态=%s；时间线: %s" % (mon_idle_seen, _trunc(" | ".join("+%.1fs %s" % x for x in timeline), 170)))
    add("拔插观测", "重插 → device connected + 自动拉起 App + on_device(True)", "PASS" if (i_conn >= 0 and i_ext_t >= 0) else "FAIL",
        "日志: %s" % _trunc(" | ".join(l.strip().split("  ", 1)[-1] for l in new[i_conn:i_conn + 2] + new[i_ext_t:i_ext_t + 1]) if i_conn >= 0 else "未出现重插后的 device connected", 160))
    code, obj, _, _, _ = get_screen_status(timeout=3.0)
    m = display_count()
    add("拔插观测", "观测结束时状态（重插后应回到 ok:true, driver_installed:true, 显示器数=1 或 2）", "INFO",
        "ok=%s active=%s viewers=%s driver_installed=%s 显示器数=%s" % (
            (obj or {}).get("ok"), (obj or {}).get("active"), (obj or {}).get("viewers"), (obj or {}).get("driver_installed"), m))


# ============================== 离线自测 Linker 状态机 ==============================

def run_self_test():
    print("\n[S] 离线自测 monitor_service.Linker（不触碰真实设备/服务）...", flush=True)
    import monitor_service as ms

    logs = []
    fake = {"states": {}, "adb_ok": True, "adb_fail": False, "start_ok": True, "starts": [], "shells": [],
            "notify": [], "reverse_state": "ok", "reverse_queue": [], "reverse_calls": 0, "focus": None,
            "keyguard": False, "awake": True, "adb_tries": 0}

    ms.log = lambda m: logs.append(m)
    ms.device_states = lambda: (dict(fake["states"]) if fake["adb_ok"] else None)

    def fake_ensure_adb():
        fake["adb_tries"] += 1
        if fake["adb_fail"]:
            return False
        fake["adb_ok"] = True
        return True

    def fake_ensure_reverse(serial):
        fake["reverse_calls"] += 1
        if fake["reverse_queue"]:
            return fake["reverse_queue"].pop(0)
        return fake["reverse_state"]

    def fake_shell(serial, cmd, timeout=8):
        fake["shells"].append(cmd)
        return b"OKAY", ""

    def fake_start(serial):
        fake["starts"].append(serial)
        if fake["start_ok"]:
            return True, "Starting: Intent { cmp=com.wb.monitor/.MainActivity }"
        return False, "Error: boom"

    ms.ensure_adb_server = fake_ensure_adb
    ms.ensure_reverse = fake_ensure_reverse
    ms.adb_shell = fake_shell
    ms.start_activity = fake_start
    ms.probe_foreground = lambda serial: (fake["focus"], fake["keyguard"], fake["awake"])
    ms.notify_ext_device = lambda c: fake["notify"].append(bool(c))

    clock = [1000.0]
    L = ms.Linker(clock=lambda: clock[0])   # 注入假时钟（自测里 time.time() 不参与状态机计时）

    def tick(dt=0.0):
        clock[0] += dt
        L.tick()

    def since(n):
        return logs[n:]

    def has(pat, since_n=0):
        return any(pat in l for l in logs[since_n:])

    def chk(name, cond, detail=""):
        add("自测", name, "PASS" if cond else "FAIL", detail)

    D = ms.DISCONNECT_DEBOUNCE
    LAUNCHER = "u0 com.miui.home/com.miui.home.launcher.Launcher"
    SER = "165df54d"

    # ---- 1. 插入 ----
    tick(0)
    n0 = len(logs)
    fake["states"] = {SER: "device"}
    tick(0.1)
    chk("S1 插入 → 识别 + 拉起 App",
        len(fake["starts"]) == 1 and SER in L.conns and has("device connected: %s -> dashboard launched" % SER, n0),
        "starts=%d logs=%s" % (len(fake["starts"]), _trunc(logs[n0:n0 + 2], 110)))
    chk("S1 插入 → ensure_reverse + 唤醒 + 解锁 + am start",
        fake["reverse_calls"] >= 1 and any("KEYCODE_WAKEUP" in c for c in fake["shells"])
        and any("dismiss-keyguard" in c for c in fake["shells"]) and len(fake["starts"]) == 1,
        "reverse_calls=%d shells=%r starts=%d" % (fake["reverse_calls"], fake["shells"], len(fake["starts"])))
    chk("S1 插入 → 通知扩展模块 on_device(True)", fake["notify"] == [True], "notify=%r" % (fake["notify"],))

    # ---- 2. 轮询时 reverse 正常 → 不重复 am start ----
    n_starts = len(fake["starts"])
    for _ in range(4):
        fake["reverse_state"] = "ok"
        tick(1.5)
    chk("S2 映射正常的心跳轮询不重复 am start", len(fake["starts"]) == n_starts and not has("relaunch", n0 + 3),
        "6s 内 starts 增量=%d" % (len(fake["starts"]) - n_starts))

    # ---- 3. offline 抖动（< 3s）→ 不误报断开 ----
    fake["states"] = {SER: "offline"}
    n0 = len(logs)
    tick(1.5)
    tick(1.4)
    mid_linked = SER in L.conns
    fake["states"] = {SER: "device"}
    tick(0.1)
    chk("S3 offline 抖动 %.1fs(<%.0fs) → 不误报断开" % (1.4, D),
        mid_linked and SER in L.conns and has("jitter ignored", n0) and (False not in fake["notify"]) and not has("device disconnected", n0),
        "日志: %s" % _trunc(" | ".join(since(n0)), 150))

    # ---- 4. 持续离线 → 去抖后才判定拔出并通知 False ----
    fake["states"] = {}
    n0 = len(logs)
    tick(1.5)
    tick(1.5)
    still = SER in L.conns
    tick(1.6)
    chk("S4 离线 1.5~3.0s 仍不判定断开（去抖）", still, "离线 3.0s 时仍 linked=%s" % still)
    chk("S4 离线 ≥%.0fs → device disconnected + on_device(False)" % D,
        SER not in L.conns and fake["notify"][-1] is False and has("device disconnected: %s" % SER, n0),
        "notify=%r 日志: %s" % (fake["notify"], _trunc([l for l in since(n0) if "disconnected" in l], 100)))

    # ---- 5. 重新插入 → 再次拉起 + 通知 True ----
    n0 = len(logs)
    fake["states"] = {SER: "device"}
    tick(1.5)
    t_conn = clock[0]
    chk("S5 重新插入 → 再次拉起并通知 on_device(True)",
        SER in L.conns and fake["notify"][-1] is True and len(fake["starts"]) == n_starts + 1 and has("device connected", n0),
        "starts=%d notify=%r" % (len(fake["starts"]), fake["notify"]))

    # ---- 6. reverse 丢失重建（Q11）：≥3s 后补拉一次；<3s 节流 ----
    fake["reverse_queue"] = ["recreated"]           # 距上次 start 1.5s < 3s → 节流
    n0 = len(logs)
    tick(1.5)
    chk("S6 reverse 重建但距上次 am start <3s → 节流不拉", len(fake["starts"]) == n_starts + 1 and has("relaunch throttled", n0),
        "starts=%d 日志: %s" % (len(fake["starts"]), _trunc([l for l in since(n0) if "reverse" in l], 120)))
    fake["reverse_queue"] = ["recreated"]           # 再等 3s → 补拉
    n0 = len(logs)
    tick(3.1)
    chk("S6 reverse 重建（≥3s）→ 补拉 App 一次", len(fake["starts"]) == n_starts + 2 and has("relaunch ok", n0),
        "starts=%d 日志: %s" % (len(fake["starts"]), _trunc([l for l in since(n0) if "relaunch" in l], 120)))
    chk("S6 reverse 补拉后前台仍可兜底（last_start_at 已刷新）", L.conns[SER].get("last_start_at") == clock[0], "last_start_at=%s now=%s" % (L.conns[SER].get("last_start_at"), clock[0]))

    # ---- 7. 前台兜底：进 launcher → 连接后 60s 窗口内补拉一次 ----
    base_starts = len(fake["starts"])
    fake["focus"], fake["keyguard"], fake["awake"] = LAUNCHER, False, True
    tick(1.4)                                        # 距上次 start 仅 1.4s < 8s 检查延迟 → 不查
    early = len(fake["starts"])
    tick(6.8)                                        # 距上次 start 8.2s → 检查 → 非前台 → 补拉一次
    chk("S7 连接后 60s 内前台非监控 App → 兜底补拉一次",
        early == base_starts and len(fake["starts"]) == base_starts + 1 and has("foreground fallback relaunch ok"),
        "starts: %d → %d；日志: %s" % (early, len(fake["starts"]), _trunc([l for l in logs if "foreground" in l][-2:], 140)))
    tick(6.0)                                        # 仍非前台，但只补拉一次
    chk("S7 每次连接最多补拉一次（不反复拉起）", len(fake["starts"]) == base_starts + 1, "starts=%d" % len(fake["starts"]))

    # ---- 8. 锁屏不拉；解锁后窗口期内仍可补拉 ----
    fake["states"] = {}
    tick(1.5); tick(3.2)                             # 断开
    fake["states"] = {SER: "device"}
    tick(1.5)                                        # 重新连接（starts+1）
    b2 = len(fake["starts"])
    fake["focus"], fake["keyguard"], fake["awake"] = "u0 NotificationShade", True, True
    n0 = len(logs)
    tick(8.5)
    chk("S8 锁屏/通知栏状态不补拉", len(fake["starts"]) == b2 and has("locked/off", n0), "starts=%d 日志: %s" % (len(fake["starts"]), _trunc([l for l in since(n0) if "foreground" in l], 120)))
    fake["focus"], fake["keyguard"], fake["awake"] = LAUNCHER, False, True
    tick(5.2)
    chk("S8 解锁后仍在窗口期内 → 补拉一次", len(fake["starts"]) == b2 + 1 and has("foreground fallback relaunch ok", n0), "starts=%d" % len(fake["starts"]))

    # ---- 9. 60s 窗口过后不再打扰 ----
    fake["states"] = {}
    tick(1.5); tick(3.2)
    fake["states"] = {SER: "device"}
    tick(1.5)
    b3 = len(fake["starts"])
    n0 = len(logs)
    fake["focus"] = LAUNCHER
    tick(61.0)
    chk("S9 连接超过 60s 后不再兜底拉起", len(fake["starts"]) == b3 and not any("foreground" in l for l in since(n0)),
        "starts=%d 新日志=%s" % (len(fake["starts"]), _trunc(since(n0), 100)))

    # ---- 10. am start 失败 → 自动重试 ----
    fake["states"] = {}
    tick(1.5); tick(3.2)
    fake["start_ok"] = False
    fake["states"] = {SER: "device"}
    n0 = len(logs)
    b_before = len(fake["starts"])
    tick(1.5)
    b4 = len(fake["starts"])
    chk("S10 首次 am start 失败 → 记录 FAILED 并标记未启动",
        has("dashboard launch FAILED", n0) and L.conns[SER]["launch_ok"] is False and b4 == b_before + 1,
        "日志: %s" % _trunc(since(n0), 120))
    fake["start_ok"] = True
    tick(1.5)                                        # 1.5 < 2.5 不重试
    no_retry_yet = len(fake["starts"]) == b4
    tick(1.5)                                        # 3.0 ≥ 2.5 → 重试成功
    chk("S10 am start 失败后自动重试成功", no_retry_yet and len(fake["starts"]) == b4 + 1 and L.conns[SER]["launch_ok"] is True and has("dashboard launch retry 2 ok"),
        "starts=%d tries=%s" % (len(fake["starts"]), L.conns[SER]["launch_tries"]))

    # ---- 11. adb server 短暂失联 → 自动 start-server 恢复，不误报 ----
    n0 = len(logs)
    nb = len(fake["notify"])
    tb = fake["adb_tries"]
    fake["adb_ok"] = False
    tick(1.5)
    chk("S11 adb server 失联 → ensure_adb_server 拉起恢复，不误报断开",
        SER in L.conns and len(fake["notify"]) == nb and fake["adb_tries"] == tb + 1 and has("adb server recovered", n0),
        "adb_tries=%d→%d 日志: %s" % (tb, fake["adb_tries"], _trunc([l for l in since(n0) if "adb" in l], 120)))

    # ---- 12. adb server 长时间失联（拉起也失败）→ 12s 宽限后才按断开处理 ----
    n0 = len(logs)
    nb = len(fake["notify"])
    fake["adb_ok"] = False
    fake["adb_fail"] = True
    tick(1.5)                                        # down_since 起点；距上次 start-server 尝试 1.5s < 15s → 不重试
    tick(5.0)                                        # down = 5s
    tick(5.0)                                        # down = 10s < 12s → 保持
    held = SER in L.conns and len(fake["notify"]) == nb
    delta_at_10 = len(fake["notify"]) - nb
    tick(2.5)                                        # down = 12.5s ≥ 12s → 标记失联超宽限，按"无设备"处理（进入断开去抖）
    tick(1.5)                                        # 去抖 1.5s
    tick(1.6)                                        # 去抖 3.1s ≥ 3s → 判定断开
    chk("S12 adb 失联 <12s 宽限期内保持现状（不误报断开）", held, "失联 10s 时仍 linked=%s, notify 增量=%d" % (held, delta_at_10))
    chk("S12 adb 失联 >12s → 宽限+去抖后视为断开并 on_device(False)",
        SER not in L.conns and fake["notify"][-1] is False and has("treat all devices as disconnected", n0) and has("device disconnected", n0),
        "notify 末尾=%r 日志: %s" % (fake["notify"][-2:], _trunc([l for l in since(n0) if "adb server" in l or "disconnected" in l], 150)))

    # ---- 13. adb 恢复后设备重新接入 ----
    fake["adb_fail"] = False
    fake["adb_ok"] = True
    fake["states"] = {SER: "device"}
    n0 = len(logs)
    tick(1.5)
    chk("S13 adb 恢复后设备重新接入 → 拉起 + on_device(True)",
        SER in L.conns and fake["notify"][-1] is True and has("device connected", n0), "notify=%r" % (fake["notify"],))

    # ---- 14. 拔出后重插（正常路径）恢复 ----
    fake["states"] = {}
    tick(1.5); tick(3.2)
    fake["states"] = {SER: "device"}
    n0 = len(logs)
    tick(1.5)
    chk("S14 拔出后重新插上 → 恢复（拉起 + notify True + reverse 确认）",
        SER in L.conns and fake["notify"][-1] is True and fake["notify"][-2] is False and has("device connected", n0),
        "notify 末尾=%r" % (fake["notify"][-3:],))


# ============================== 入口 ==============================

def main(argv=None):
    ap = argparse.ArgumentParser(description="NEXUS 链路检测（兵部）")
    ap.add_argument("--replug-sim", action="store_true", help="reverse 丢失自动重建 + 重建后补拉 + 前台兜底（force-stop，仅连接后 60s 窗口内有效）")
    ap.add_argument("--screen-cycles", action="store_true", help="副屏 start 幂等 / 运行中 stop → 流断开 / start-stop ×3 无残留")
    ap.add_argument("--adb-bounce", action="store_true", help="adb kill-server → 服务自动拉起 + reverse 重建 + 不误报断开")
    ap.add_argument("--reconnect", action="store_true", help="adb reconnect 瞬时抖动 → 不误报断开")
    ap.add_argument("--all", action="store_true", help="等价于 --replug-sim --screen-cycles --adb-bounce --reconnect")
    ap.add_argument("--watch-replug", nargs="?", const=60.0, default=None, type=float, metavar="SECONDS",
                    help="观测一次真实物理拔插（默认 60s）：请操作者在开始后拔出平板 6~8s 再插回；脚本只读记录 status/显示器数/日志并给出拔插回收结论")
    ap.add_argument("--self-test", action="store_true", help="离线自测 monitor_service.Linker 状态机（不碰真实设备/服务）")
    ap.add_argument("--duration", type=float, default=7.0, help="单路流读取秒数（默认 7.0）")
    ap.add_argument("--concurrent-duration", type=float, default=4.0, help="并发流读取秒数（默认 4.0）")
    ap.add_argument("--motion-probe", action="store_true", help="动态场景 fps：用 POST /api/input move 移动光标（不点击）驱动画面变化后测帧率，结束后还原光标；若 /api/input 不可用则回退为在虚拟屏上开 Tk 动画窗驱动（tests/_motion_win.py）")
    ap.add_argument("--motion-duration", type=float, default=5.0, help="动态场景测量秒数（默认 5.0）")
    ap.add_argument("--skip-stream", action="store_true", help="跳过 MJPEG 吞吐/并发测试")
    args = ap.parse_args(argv)

    if args.all:
        args.replug_sim = args.screen_cycles = args.adb_bounce = args.reconnect = True

    print("=" * 118)
    print("NEXUS 链路检测（兵部 link_check）  %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    print("  BASE=%s  SERIAL=%s  ADB=%s" % (BASE, SERIAL, ADB_EXE))
    print("  SERVICE_LOG=%s" % SERVICE_LOG)
    print("  模式: %s" % ("离线自测（不碰真实设备/服务）" if args.self_test else "实机检测"))
    print("=" * 118)

    if args.self_test:
        _safe("自测", "self-test", run_self_test)
        return print_table()

    status_info = _safe("基础", "check_basic", check_basic) or (0, None, "", 0.0, None)
    _safe("adb", "check_adb", check_adb)
    _safe("平板", "check_tablet", check_tablet)

    stream_ok = False
    if not args.skip_stream:
        stream_ok = bool(_safe("副屏流", "check_stream", check_stream, args.duration, status_info))
        if args.motion_probe:
            if stream_ok:
                _safe("副屏流", "check_motion", check_motion, args.motion_duration)
            else:
                add("副屏流", "动态场景 fps（光标移动）", "SKIP", "单路流未跑通/未就绪")
        if stream_ok:
            _safe("并发", "check_concurrent", check_concurrent, args.concurrent_duration)
        else:
            add("并发", "2 路并发 viewer", "SKIP", "单路流未跑通/未就绪，跳过并发测试")
    else:
        add("副屏流", "单路/并发吞吐", "SKIP", "--skip-stream")

    if args.replug_sim:
        _safe("拔插模拟", "sim_reverse_replug", sim_reverse_replug)
        _safe("拔插模拟", "sim_force_stop_fallback", sim_force_stop_fallback)
    if args.screen_cycles:
        _safe("副屏回环", "sim_screen_cycles", sim_screen_cycles)
    if args.adb_bounce:
        _safe("adb 自愈", "sim_adb_bounce", sim_adb_bounce)
    if args.reconnect:
        _safe("抖动模拟", "sim_reconnect", sim_reconnect)
    if args.watch_replug is not None:
        _safe("拔插观测", "watch_replug", watch_replug, args.watch_replug)

    return print_table()


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
