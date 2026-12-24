# -*- coding: utf-8 -*-
"""探测本机当前 user32.SendInput 是否会阻塞（独立进程，带看门狗退出）。
用法: python t_sendinput_probe.py
"""
import ctypes
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import screen_bridge as sb  # noqa: E402

r = {}


def worker(kind, ev):
    t0 = time.time()
    try:
        if kind == "abs_move":
            evs = [sb._mouse_input(1000, 1000, sb.MOUSEEVENTF_MOVE | sb.MOUSEEVENTF_ABSOLUTE | sb.MOUSEEVENTF_VIRTUALDESK)]
        elif kind == "rel_move":
            evs = [sb._mouse_input(0, 0, sb.MOUSEEVENTF_MOVE)]
        else:
            evs = [sb._mouse_input(0, 0, sb.MOUSEEVENTF_MOVE)]  # noop flags 0?
        r[kind] = sb._send_inputs(evs)
    except Exception as e:
        r[kind] = "exc:%r" % (e,)
    r[kind + "_ms"] = (time.time() - t0) * 1000.0


for kind in ("abs_move", "rel_move"):
    th = threading.Thread(target=worker, args=(kind, None), daemon=True)
    th.start()
    th.join(2.5)
    print("%-9s -> %s (%.1f ms)" % (kind, "RETURNED ok=%s in %.0fms" % (r.get(kind), r.get(kind + "_ms", -1)) if not th.is_alive() else "STILL BLOCKED after 2.5s", r.get(kind + "_ms", -1)), flush=True)
    if th.is_alive():
        print("SendInput 当前阻塞 -> 存在系统级输入钩子/输入队列问题（非 screen_bridge 代码）", flush=True)
        sys.stdout.flush()
        os._exit(0)
sys.stdout.flush()
