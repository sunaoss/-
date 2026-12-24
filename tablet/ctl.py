# -*- coding: utf-8 -*-
"""
小米平板控制小工具 (adb 封装)
用法: python ctl.py <命令> [参数...]

坐标统一用平板原始分辨率 1600x2560(竖屏)。
截图会自动压缩成 800x1280 方便查看, 看的时候坐标乘 2 即可。
"""
import subprocess, sys, os, time

ADB = r"C:\Users\ao'ao'ao'ao'ao'\AppData\Local\Android\Sdk\platform-tools\adb.exe"
DIR = os.path.dirname(os.path.abspath(__file__))
SHOT = os.path.join(DIR, "screen.png")


def adb(*args, check=False):
    r = subprocess.run([ADB, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr.strip())
    return r.stdout.strip()


def shot(name="screen.png", width=800):
    """截图并压缩保存, 返回文件路径"""
    tmp = "/sdcard/wb_shot.png"
    adb("shell", "screencap", "-p", tmp)
    local = os.path.join(DIR, "_raw.png")
    adb("pull", tmp, local)
    adb("shell", "rm", tmp)
    from PIL import Image
    im = Image.open(local).convert("RGB")
    w, h = im.size
    nh = int(h * width / w)
    im.resize((width, nh), Image.LANCZOS).save(os.path.join(DIR, name))
    os.remove(local)
    return os.path.join(DIR, name), (w, h)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "shot"
    a = sys.argv[2:]
    if cmd == "shot":
        if a and a[0] == "--wake":
            adb("shell", "input keyevent KEYCODE_WAKEUP")
            time.sleep(0.5)
            a = a[1:]
        p, size = shot(a[0] if a else "screen.png")
        print("OK", p, "original:", size)
    elif cmd == "tap":
        adb("shell", f"input tap {a[0]} {a[1]}")
        print("tapped", a[0], a[1])
    elif cmd == "swipe":
        ms = a[4] if len(a) > 4 else "300"
        adb("shell", f"input swipe {a[0]} {a[1]} {a[2]} {a[3]} {ms}")
        print("swiped")
    elif cmd == "key":
        adb("shell", f"input keyevent {a[0]}")
        print("key", a[0])
    elif cmd == "wake":
        adb("shell", "input keyevent KEYCODE_WAKEUP")
        print("awake")
    elif cmd == "text":
        # adb input text 只支持英文数字和基础符号; 中文需特殊处理
        s = " ".join(a).replace(" ", "%s")
        adb("shell", f"input text {s}")
        print("texted")
    elif cmd == "info":
        print("model:", adb("shell", "getprop ro.product.model"))
        print("android:", adb("shell", "getprop ro.build.version.release"))
        print("size:", adb("shell", "wm size"))
        print("battery:", adb("shell", "dumpsys battery | grep -E 'level|status'"))
        print("focus:", adb("shell", "dumpsys window | grep -E 'mCurrentFocus'"))
    else:
        print("unknown:", cmd)
