# -*- coding: utf-8 -*-
"""后台启动 NEXUS 监控服务（脱离当前终端，无窗口常驻）
与 run_hidden.vbs 等效：python.exe + CREATE_NO_WINDOW（隐藏控制台）"""
import os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(os.path.dirname(sys.executable), "python.exe")
TARGET = os.path.join(HERE, "watchdog_loop.py")   # 看门狗会再拉起 monitor_service.py

BASE = 0x00000200 | 0x08000000            # NEW_PROCESS_GROUP | CREATE_NO_WINDOW
BREAKAWAY = 0x01000000                     # 尝试脱离父任务，失败就去掉

for flags in (BASE | BREAKAWAY, BASE):
    try:
        subprocess.Popen([PY, TARGET], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags, close_fds=True)
        print("started (flags=0x%x)" % flags)
        break
    except OSError as e:
        print("retry:", e)
