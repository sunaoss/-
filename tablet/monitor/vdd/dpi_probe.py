# -*- coding: utf-8 -*-
import ctypes
from ctypes import wintypes

u = ctypes.WinDLL("user32", use_last_error=True)
sh = ctypes.WinDLL("shcore", use_last_error=True)
u.GetSystemMetrics.argtypes = [ctypes.c_int]
u.GetSystemMetrics.restype = ctypes.c_int


def sm():
    return tuple(u.GetSystemMetrics(i) for i in (0, 1, 76, 77, 78, 79, 80))


print("before:", sm())
val = ctypes.c_int(0)
sh.GetProcessDpiAwareness.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
hr = sh.GetProcessDpiAwareness(None, ctypes.byref(val))
print("GetProcessDpiAwareness hr=%08x val=%d" % (hr & 0xffffffff, val.value))
try:
    f = u.SetProcessDpiAwarenessContext
    f.argtypes = [ctypes.c_void_p]
    f.restype = wintypes.BOOL
    r = f(ctypes.c_void_p(-4))
    print("SetProcessDpiAwarenessContext(-4) ->", r, "err", ctypes.get_last_error())
except Exception as e:
    print("no SetProcessDpiAwarenessContext", e)
print("after proc:", sm())
hr = sh.GetProcessDpiAwareness(None, ctypes.byref(val))
print("GetProcessDpiAwareness hr=%08x val=%d" % (hr & 0xffffffff, val.value))
try:
    g = u.SetThreadDpiAwarenessContext
    g.argtypes = [ctypes.c_void_p]
    g.restype = ctypes.c_void_p
    old = g(ctypes.c_void_p(-4))
    print("SetThreadDpiAwarenessContext(-4) ->", old, "err", ctypes.get_last_error())
    print("after thread:", sm())
except Exception as e:
    print("no SetThread", e)
