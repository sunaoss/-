# -*- coding: utf-8 -*-
"""在虚拟屏（1920,0,1920x1200）上开一个动态 Tk 窗口：动画（制造画面变化）+ 记录鼠标事件到 click.log。
用法: python dyn_window.py [x] [y] [w] [h]
"""
import os
import sys
import time
import tkinter as tk

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "click.log")
x = int(sys.argv[1]) if len(sys.argv) > 1 else 1920
y = int(sys.argv[2]) if len(sys.argv) > 2 else 0
W = int(sys.argv[3]) if len(sys.argv) > 3 else 900
H = int(sys.argv[4]) if len(sys.argv) > 4 else 650


def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("%.3f %s\n" % (time.time(), msg))


root = tk.Tk()
root.title("NEXUS-SCREEN-TEST")
root.geometry("%dx%d+%d+%d" % (W, H, x, y))
root.attributes("-topmost", True)
canvas = tk.Canvas(root, bg="#102030", highlightthickness=0)
canvas.pack(fill="both", expand=True)
btn = tk.Button(root, text="CLICK-ME", font=("Arial", 20, "bold"), bg="#35e6ff", fg="#02060c",
                activebackground="#ff4dd8")
btn.place(relx=0.5, rely=0.5, anchor="center", width=300, height=110)
btn.bind("<Button-1>", lambda e: log("LEFT_BUTTON btn x=%d y=%d" % (e.x_root, e.y_root)))
root.bind_all("<Button-1>", lambda e: log("LEFT_ANY x=%d y=%d" % (e.x_root, e.y_root)), add="+")
root.bind_all("<Button-3>", lambda e: log("RIGHT x=%d y=%d" % (e.x_root, e.y_root)), add="+")
root.bind_all("<B1-Motion>", lambda e: log("DRAG x=%d y=%d" % (e.x_root, e.y_root)), add="+")
root.bind_all("<MouseWheel>", lambda e: log("WHEEL delta=%d x=%d y=%d" % (e.delta, e.x_root, e.y_root)), add="+")

state = {"i": 0, "t": time.time()}
bar = canvas.create_rectangle(20, 20, 120, 60, fill="#ff4dd8", outline="")
txt = canvas.create_text(30, 100, anchor="nw", fill="#35e6ff", font=("Consolas", 18), text="frame 0")


def tick():
    state["i"] += 1
    i = state["i"]
    # 移动色块 + 进度条 + 文字，制造明显画面变化（~30fps）
    xx = 20 + (i * 14) % (W - 160)
    canvas.coords(bar, xx, 20, xx + 120, 60)
    canvas.coords(txt, 30, 100)
    canvas.itemconfigure(txt, text="frame %d  t=%.2f" % (i, time.time() - state["t"]))
    canvas.itemconfigure(bar, fill=["#ff4dd8", "#35e6ff", "#9dff4d", "#ffb347"][i % 4])
    root.after(33, tick)


log("START x=%d y=%d w=%d h=%d" % (x, y, W, H))
tick()
root.mainloop()
