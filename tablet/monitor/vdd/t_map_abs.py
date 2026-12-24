# -*- coding: utf-8 -*-
"""在虚拟屏 active 时打印 _map_to_abs 对边界/越界归一化坐标的映射结果（供 QA 核对）。"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import screen_bridge as sb  # noqa: E402

sb._ensure_dpi_aware()
u = sb._user32
print("SM_X/Y/CX/CY_VIRTUALSCREEN =", u.GetSystemMetrics(76), u.GetSystemMetrics(77),
      u.GetSystemMetrics(78), u.GetSystemMetrics(79), "| monitors_union =", sb._monitors_union())
rect = (1920, 0, 1920, 1200)
for fx, fy in ((0, 0), (1, 1), (0.5, 0.5), (-3, -3), (9, 9), (0.2760416666666667, 0.3958333333333333)):
    m = sb._map_to_abs(rect, fx, fy)
    if m is None:
        print("(%s, %s) -> None" % (fx, fy))
        continue
    mx, my, px, py = m
    print("(%s, %s) -> px,py=(%d,%d) in_virt_rect=%s on_primary=%s abs=(%d,%d)" % (
        fx, fy, px, py, (1920 <= px <= 3839 and 0 <= py <= 1199), px < 1920, mx, my))
sys.stdout.flush()
