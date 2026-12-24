# -*- coding: utf-8 -*-
"""按下左键后直接 stop：验证强制释放按键（GetAsyncKeyState）、409/405 返回码。"""
import ctypes
import http.client
import json
import sys
import time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
u = ctypes.windll.user32
u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


def lbutton_down():
    return bool(u.GetAsyncKeyState(0x01) & 0x8000)


def call(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    try:
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers={"Content-Type": "application/json"} if data else {})
        r = c.getresponse()
        return r.status, r.read().decode("utf-8", "replace")
    finally:
        c.close()


print("GET  /api/input        ->", call("GET", "/api/input"))
print("GET  /api/screen/start ->", call("GET", "/api/screen/start"))
print("lbutton down before:", lbutton_down())
print("down @button           ->", call("POST", "/api/input", {"t": "down", "x": 0.2760416666666667, "y": 0.3958333333333333}))
time.sleep(0.15)
print("lbutton down after down:", lbutton_down())
t0 = time.time()
code, txt = call("POST", "/api/screen/stop")
print("stop (button held)     ->", code, txt[:160], "in %.2fs" % (time.time() - t0))
time.sleep(0.15)
print("lbutton down after stop:", lbutton_down())
print("POST /api/input (not active) ->", call("POST", "/api/input", {"t": "tap", "x": 0.5, "y": 0.5}))
print("POST /api/input bad json (not active) ->", call("POST", "/api/input", None)[0], "(no body -> 409 expected)")
