# -*- coding: utf-8 -*-
"""兵部 link_check 辅助：在虚拟屏上开一个 Tk 动画窗，驱动副屏画面持续变化，用于测"动态场景 fps"。

为什么需要它：`--motion-probe` 首选 `POST /api/input {"t":"move"}` 移动光标驱动画面变化；
但若宿主机的 SendInput 被系统级阻塞（/api/input 返回 input busy / 超时），动态 fps 就没法用输入驱动。
本脚本由 link_check.py 用带 tkinter 的 python（系统 Python，非 WorkBuddy 内置 python）以子进程拉起：
    python _motion_win.py <x> <y> <w> <h> <seconds>
在 (x, y) 处画一个无边框窗，彩色方块高速往返 + 中间大字计数，约 60fps 重绘；到时间或父进程关闭 stdin 即退出。
只画在虚拟屏上，不点击、不注入输入、不改主屏任何设置。
"""
import math
import sys
import time

try:
    import tkinter as tk
except Exception as e:  # pragma: no cover
    sys.stderr.write("tkinter unavailable: %r\n" % (e,))
    sys.exit(3)


def main():
    if len(sys.argv) < 6:
        sys.stderr.write("usage: _motion_win.py x y w h seconds\n")
        return 2
    x, y, w, h = (int(float(sys.argv[i])) for i in range(1, 5))
    secs = float(sys.argv[5])
    root = tk.Tk()
    root.title("NEXUS-MOTION")
    root.overrideredirect(True)
    root.geometry("%dx%d+%d+%d" % (w, h, x, y))
    canvas = tk.Canvas(root, width=w, height=h, bg="#0d1117", highlightthickness=0)
    canvas.pack()
    colors = ["#e74c3c", "#2ecc71", "#3498db", "#f1c40f", "#9b59b6", "#1abc9c"]
    items = [canvas.create_rectangle(0, 0, 150, 96, fill=c, outline="") for c in colors]
    txt = canvas.create_text(w // 2, h // 2, text="", fill="#ffffff", font=("Consolas", 30, "bold"))
    bar = canvas.create_rectangle(0, h - 26, 0, h, fill="#ffffff", outline="")
    t0 = time.time()

    def tick():
        el = time.time() - t0
        if el >= secs:
            root.destroy()
            return
        for i, it in enumerate(items):
            px = (el * (420 + 55 * i) + i * 310) % (w + 150) - 150
            py = h * 0.5 + (h * 0.33) * math.sin(el * (2.4 + 0.6 * i) + i * 1.1) - 48
            canvas.coords(it, px, py, px + 150, py + 96)
        canvas.coords(bar, 0, h - 26, w * ((el % 1.0)), h)
        canvas.itemconfigure(txt, text="MOTION %05d  %.2fs" % (int(el * 100) % 100000, el))
        root.after(15, tick)

    root.after(10, tick)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
