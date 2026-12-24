# -*- coding: utf-8 -*-
"""pc_agent 的 HTTP 路由扩展层（由 pc_agent / monitor_service 调用）

约定：每个扩展模块（screen_bridge.py / app_center.py）实现：
    handle_get(h, path, qs) -> bool      # True 表示已处理（含流式响应，需自行写完）
    handle_post(h, path, qs, body) -> bool
    on_device(connected: bool) -> None   # 可选：平板连接/断开回调
其中 h 是 BaseHTTPRequestHandler 实例，可用 h._send(code, bytes, ctype) / h._json(obj)。
模块导入失败/未创建时自动忽略，不影响原有监控接口。
"""
import importlib
import sys
import time
import traceback
from urllib.parse import parse_qs

_MODULE_NAMES = ("screen_bridge", "app_launcher", "weather_api", "selftest_feed")
_modules = {}
_failed_at = {}          # 导入失败时间：失败不永久缓存，10 秒后可重试（方便热更新/排查）


def _get_modules():
    now = time.time()
    for name in _MODULE_NAMES:
        m = _modules.get(name)
        if m is None:
            if now - _failed_at.get(name, 0.0) < 10.0:
                continue
            try:
                m = importlib.import_module(name)
            except ModuleNotFoundError as e:
                if getattr(e, "name", "") != name:
                    print("[pc_ext] import %s failed:\n%s" % (name, traceback.format_exc()),
                          file=sys.stderr, flush=True)
                _failed_at[name] = now
                continue
            except Exception:
                print("[pc_ext] import %s failed:\n%s" % (name, traceback.format_exc()),
                      file=sys.stderr, flush=True)
                _failed_at[name] = now
                continue
            _modules[name] = m
        yield name, m


def read_body(h, limit=262144):
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except Exception:
        n = 0
    if n <= 0:
        return b""
    try:
        return h.rfile.read(min(n, limit))
    except Exception:
        return b""


def handle_get(h, path, qs):
    q = parse_qs(qs or "")
    for name, m in _get_modules():
        fn = getattr(m, "handle_get", None)
        if fn is None:
            continue
        try:
            if fn(h, path, q):
                return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return True
        except Exception:
            print("[pc_ext] %s GET %s error:\n%s" % (name, path, traceback.format_exc()),
                  file=sys.stderr, flush=True)
            try:
                h._send(500, b'{"ok":false,"error":"internal"}', "application/json")
            except Exception:
                pass
            return True
    return False


def handle_post(h, path, qs, body):
    q = parse_qs(qs or "")
    for name, m in _get_modules():
        fn = getattr(m, "handle_post", None)
        if fn is None:
            continue
        try:
            if fn(h, path, q, body):
                return True
        except Exception:
            print("[pc_ext] %s POST %s error:\n%s" % (name, path, traceback.format_exc()),
                  file=sys.stderr, flush=True)
            try:
                h._send(500, b'{"ok":false,"error":"internal"}', "application/json")
            except Exception:
                pass
            return True
    return False


def notify_device(connected):
    """平板连接状态变化（monitor_service 调用）"""
    for name, m in _get_modules():
        fn = getattr(m, "on_device", None)
        if fn is None:
            continue
        try:
            fn(bool(connected))
        except Exception:
            print("[pc_ext] %s on_device error:\n%s" % (name, traceback.format_exc()),
                  file=sys.stderr, flush=True)
