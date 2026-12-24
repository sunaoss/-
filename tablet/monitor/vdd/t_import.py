# -*- coding: utf-8 -*-
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import screen_bridge as sb  # noqa: E402

print("status(S2 expected):", sb._status_view())
print("dpi:", sb._ensure_dpi_aware(), "metrics:", [sb._user32.GetSystemMetrics(i) for i in (0, 1, 76, 77, 78, 79, 80)])
print("snapshot:", sb._snapshot())
import ctypes
print("sizeof INPUT", ctypes.sizeof(sb.INPUT), "MOUSEINPUT", ctypes.sizeof(sb.MOUSEINPUT), "DEVMODEW", ctypes.sizeof(sb.DEVMODEW), "DISPLAY_DEVICEW", ctypes.sizeof(sb.DISPLAY_DEVICEW))
print("threads:", [t.name for t in __import__("threading").enumerate()])
