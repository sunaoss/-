# -*- coding: utf-8 -*-
"""POST /api/input 注入与返回码测试 + GetCursorPos 命中校验。
按钮中心: 虚拟屏坐标 (2450, 475) -> 归一化 (0.27604, 0.39583)
"""
import ctypes
import http.client
import json
import sys
import time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception as e:
    print("dpi ctx:", e)


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def cursor():
    p = POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return (p.x, p.y)


def post(path, body, raw=False, timeout=10):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        data = body if raw else json.dumps(body).encode("utf-8")
        c.request("POST", path, body=data, headers={"Content-Type": "application/json"})
        r = c.getresponse()
        txt = r.read().decode("utf-8", "replace")
        return r.status, txt
    finally:
        c.close()


def send(label, body, raw=False, show_cursor=True):
    code, txt = post("/api/input", body, raw=raw)
    cur = cursor() if show_cursor else None
    print("%-34s -> %s %s | cursor=%s" % (label, code, txt[:90], cur))
    return code, txt


print("cursor before:", cursor())
BX, BY = 0.2760416666666667, 0.3958333333333333
send("down left @button", {"t": "down", "x": BX, "y": BY, "button": "left"})
send("move -> (0.35,0.45)", {"t": "move", "x": 0.35, "y": 0.45})
send("move -> (0.40,0.50)", {"t": "move", "x": 0.40, "y": 0.50})
send("up left @(0.40,0.50)", {"t": "up", "x": 0.40, "y": 0.50, "button": "left"})
send("tap left @button", {"t": "tap", "x": BX, "y": BY})
send("tap right @(0.30,0.40)", {"t": "tap", "x": 0.30, "y": 0.40, "button": "right"})
send("wheel dy=-120 @button", {"t": "wheel", "x": BX, "y": BY, "dy": -120})
send("wheel dy=5000(clamp 1200)", {"t": "wheel", "x": BX, "y": BY, "dy": 5000})
send("move -> (0,0) clamp lo", {"t": "move", "x": 0, "y": 0})
send("move -> (1,1) clamp hi", {"t": "move", "x": 1, "y": 1})
send("move x=-1 clamp->0", {"t": "move", "x": -1, "y": 0.5})
print("--- 非法参数（期望 400 / 413）---")
send("tap x='0.5' (str)", {"t": "tap", "x": "0.5", "y": 0.5})
send("t='foo'", {"t": "foo", "x": 0.5, "y": 0.5})
send("button='middle'", {"t": "tap", "x": 0.5, "y": 0.5, "button": "middle"})
send("wheel dy='abc'", {"t": "wheel", "x": 0.5, "y": 0.5, "dy": "abc"})
send("wheel dy=12.5 (float)", {"t": "wheel", "x": 0.5, "y": 0.5, "dy": 12.5})
send("bad json", b"{not json", raw=True, show_cursor=False)
send("x=Infinity(raw)", b'{"t":"tap","x":Infinity,"y":0.5}', raw=True, show_cursor=False)
big = json.dumps({"t": "move", "x": 0.5, "y": 0.5, "pad": "x" * 4200}).encode()
send("body 4260B > 4096", big, raw=True, show_cursor=False)
send("array json", b"[1,2,3]", raw=True, show_cursor=False)
print("cursor end:", cursor())
time.sleep(0.3)
