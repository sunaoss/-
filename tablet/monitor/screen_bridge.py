# -*- coding: utf-8 -*-
"""NEXUS 副屏桥（工部）：Parsec VDD 虚拟显示器 + dxcam 采集推流 + SendInput 鼠标注入。

对外接口（由 pc_ext.py 调用；见 docs/CONTRACT.md §2 与 docs/SPEC.md §4）：
  GET  /api/screen/status  -> 200 JSON（S0~S6 状态表，永不 500）
  POST /api/screen/start   -> 200 JSON，幂等；ok = 已就绪(active)
  POST /api/screen/stop    -> 200 JSON，幂等；ok:true active:false + status
  GET  /screen.mjpg        -> multipart/x-mixed-replace; boundary=nexusframe
  POST /api/input          -> {"t":"tap|down|move|up|wheel", x,y, button?, dy?}
  GET  /api/screen/quality -> 200 JSON（当前清晰度档位、帧参数、码率）
  POST /api/screen/quality -> {"mode":"auto|high|mid|low"}；非法值 400，body 超限 413
  on_device(connected)     -> 平板断开: 非阻塞触发拆除（断流 + REMOVE + 停心跳 + 释放句柄）

status 字段口径（SPEC §4.5）：
  supported        平台能力：Win10 1903+ x64 -> true（与驱动是否安装无关）
  driver_installed 实测：能否 CreateFile 打开 Parsec VDD 设备接口
  active           实测：本服务已 ADD 成功 >=1 块虚拟屏且采集/推流管线运行中（0 viewer 待命仍 true）
  ok               API/驱动可用 = supported && (driver_installed || 调试回退)；与 active 无关
                   （/api/screen/start 的 ok 例外：表示"已就绪" = active）
  fps              目标帧率：active 时 TARGET_FPS(25)，否则 0
  fps_actual       追加字段：最近 <=5s 实际出帧均值（静态桌面 ~10 保活帧，无帧 0）
  capturing        追加字段：当前是否正在出帧（有 viewer 且相机正常）
  rect             追加字段：[x, y, w, h] 虚拟屏在虚拟桌面的像素矩形（实测；未激活 null）
  position_ok      追加字段：虚拟屏位于主屏右侧且主屏未变（未激活 null）
  quality_mode     追加字段：用户选定的清晰度模式 auto|high|mid|low（默认 high）
  quality_tier     追加字段：实际生效档位（auto 时自适应；固定模式恒等于 mode）
  frame_w/frame_h  追加字段：最近一帧实际编码尺寸（未出帧 0）
  jpeg_q           追加字段：最近一帧实际 JPEG 质量（未出帧 0）
  cursor_drawn     追加字段：最近一帧是否叠加了鼠标光标
  kbps             追加字段：最近 5s 推流码率（kbit/s，按已发布字节计）
  fallback         追加字段：仅在 NEXUS_SCREEN_FALLBACK=1 调试时 true（采主屏）
  error            正常 null；S1 "虚拟显示驱动未安装"；S5/S6 中文原因；stop 后清空

清晰度档位（quality_mode）：
  high = 1920x1200（与虚拟屏 1:1）+ JPEG q80，单帧预算 640KB（默认）
  mid  = 1600x1000 q72，预算 240KB；low = 1280x800 q60，预算 165KB
  auto = 先 high；连续 3 帧超体积/编码耗时预算降一档，平均余量充足（体积<55%预算且耗时<50%预算）再升一档
  high 档预算说明：预算由 400KB 放宽到 640KB（QUALITY_PRESETS["high"]["budget"] = 640*1024）。
    真机虚拟屏（1920x1200，WorkBuddy 窗口 + 任务栏 + 壁纸）high 档实测 414~423KB/帧，
    400KB 预算会被逐帧临时降回 mid（1600x1000 q72，约 199KB），用户看到的就不是"清晰"档；
    放宽后 high 档真正按 1920x1200 q80 出帧，真机实测：连续移动光标 3s（73 次 move）
    fps_actual=22、kbps=74227（约 74 Mbit/s，USB adb reverse 承载正常）、静止保活 10fps、
    cursor_drawn=true；服务已于 22:07:00 重启加载该预算（655360）。请勿把预算改回 400KB。

实现要点：
  * 模块顶层不打开设备、不起线程；重活全部懒启动。
  * ADD 后必须 SetDisplayConfig(SDC_APPLY|SDC_TOPOLOGY_EXTEND=0x84) 才会把虚拟屏挂到桌面，
    随后 ChangeDisplaySettingsEx 仅对虚拟屏设模式/位置（flags=0，不写注册表）；主屏只读比对，
    任何主屏变化立即 REMOVE 回滚。
  * 心跳线程每 80ms IOCTL_UPDATE（停发 ~1s 驱动自动移除虚拟屏 → 进程崩溃自愈）。
  * dxcam 0.3.0 的 DXFactory 是单例且只在构造时枚举 DXGI：每次 start 重建单例以重新枚举，
    按虚拟屏 GDI 设备名（形如 DISPLAY15 的 \\\\.\\ 设备路径）匹配输出，绝不硬编码 device/output 下标，也不落到主屏。
  * viewers==0 时暂停抓帧并释放相机；首个 viewer 到达后自动重开相机，出帧后立即推流。
  * DXGI 桌面复制不含鼠标指针：每帧用 GetCursorInfo/GetIconInfo/GetDIBits 取光标并按 alpha 合成进帧
    （仅光标可见且落在虚拟屏 rect 内才画；热点对齐；dxcam 帧为 BGR，光标位图取 BGRA）。
  * 内容变化 / 光标位置变化 / 刚发生输入注入 -> 立即编码出新帧；内容不变时每 0.10s 重发上一帧保活。
  * 所有异常写 stderr（monitor_service 已重定向到 service.log，前缀 [screen]）。
"""
import atexit
import collections
import ctypes
import json
import math
import os
import queue
import select
import socket
import sys
import threading
import time
import traceback
from ctypes import wintypes

import vdd_ctl

IS_WINDOWS = sys.platform == "win32"
_LOG_PREFIX = "[screen] "

# ---------------- 常量 ----------------
DRIVER_NAME = "parsec-vdd"
MAX_BODY = 4096
RATE_LIMIT_PER_SEC = 200
# 输入注入看门狗：SendInput 交给常驻单 worker 线程执行；HTTP 请求最多等 INJECT_TIMEOUT 秒，
# 超时/worker 忙一律回 200 {"ok":false,"error":"input busy"}，绝不把请求线程、teardown、心跳拖死。
INJECT_TIMEOUT = 0.30          # 单次 /api/input 等待注入 worker 回执的硬上限（秒）
INJECT_HANG_S = 0.50           # 单批 SendInput 耗时超过它视为输入通道卡过：worker 恢复后补发 up 复位
INJECT_QUEUE_MAX = 16          # 注入队列上限（正常情况下最多 1 条在队，满了说明 worker 卡住）
INJECT_WORKER_IDLE_S = 5.0     # 注入 worker 空闲超过该秒数自行退出（不留常驻线程）；teardown 时则排空即退
STICKY_TIMEOUT = 30.0          # 粘键兜底：按下后 30s 无输入强制 up
PING_INTERVAL = 0.08           # 驱动要求 <100ms 一次 keepalive
KEEPALIVE_DUP = 0.10           # 内容不变时 ~10fps 重发上一帧保活（鼠标移动/注入另有强制出帧）
TARGET_FPS = 25                # 动态目标帧率（内容变化 / 光标移动 / 刚注入时按此节奏出帧）
TARGET_INTERVAL = 1.0 / TARGET_FPS
ENC_BUDGET_MS = TARGET_INTERVAL * 1000.0   # 单帧编码预算（ms）：超过即"编码跟不上"，auto 档自动降档而不是掉帧
FORCE_AFTER_INPUT_S = 0.25     # 刚发生过输入注入后的这段时间内强制发布新帧（不等变化检测）
# ---------------- 清晰度档位 ----------------
# high = 1920x1200（与虚拟屏 1:1）+ JPEG q80：平板 2560x1600 上清晰度优先
# mid  = 1600x1000 q72；low = 1280x800 q60
# auto = 先 high，超帧体积预算或编码耗时预算时降档，余量充足再升档
QUALITY_ORDER = ("high", "mid", "low")
QUALITY_PRESETS = {
    # 实测虚拟屏真实桌面内容 high 档约 414KB/帧（1600x1000 q72 约 199KB、1280x800 q60 约 108KB），
    # 400KB 预算会被逐帧临时降档，故放宽到 640KB，保证"清晰"档真正按 1920x1200 出帧。
    "high": {"w": 1920, "h": 1200, "q": 80, "budget": 640 * 1024},
    "mid": {"w": 1600, "h": 1000, "q": 72, "budget": 240 * 1024},
    "low": {"w": 1280, "h": 800, "q": 60, "budget": 165 * 1024},
}
QUALITY_MODES = ("auto",) + QUALITY_ORDER
DEFAULT_QUALITY_MODE = "high"
MAX_VIEWERS = 2
FRAME_STALE_AGE = 1.5          # viewer 不推超过该秒数的旧帧（防新 viewer 立刻收到过期画面）
OPEN_FAIL_LIMIT = 5.0          # 相机持续打不开超过该秒数 -> 自动拆除并收敛状态
# 画面变化检测：按步长 CHANGE_STEP 稀疏采样原帧（1920x1200 -> 480x300，零成本视图，
# 实测比 cv2.resize(160x100, INTER_AREA) 每 tick 省 ~9ms），单通道差 > CHANGE_DIFF 的采样点数
# >= CHANGE_PIXELS 视为有变化。DXGI 不含鼠标指针，光标移动由 _cursor_key 强制出帧覆盖。
# 静态桌面 dxcam 返回完全相同的像素（差值 0），阈值取小值也不会误报。
CHANGE_STEP = 4
CHANGE_DIFF = 10
CHANGE_PIXELS = 2
MODE_CANDIDATES = ((1920, 1200), (2560, 1600), (1920, 1080))
PREFERRED_HZ = 60

INPUT_TYPES = ("tap", "down", "move", "up", "wheel")

CURSOR_SHOWING = 0x00000001      # GetCursorInfo().flags：光标当前可见

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

ENUM_CURRENT_SETTINGS = 0xFFFFFFFF
DISPLAY_DEVICE_ACTIVE = 0x1
DISPLAY_DEVICE_PRIMARY = 0x4

DM_POSITION = 0x20
DM_PELSWIDTH = 0x80000
DM_PELSHEIGHT = 0x100000
DM_DISPLAYFREQUENCY = 0x400000

SDC_TOPOLOGY_EXTEND = 0x4
SDC_APPLY = 0x80
SDC_ALLOW_CHANGES = 0x400

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

_ULONG_PTR = ctypes.c_size_t


def _log(msg):
    try:
        ts = time.strftime("%H:%M:%S") + ".%03d" % (int(time.time() * 1000) % 1000)
        print(_LOG_PREFIX + ts + " " + str(msg), file=sys.stderr, flush=True)
    except Exception:
        pass


# =====================================================================================
# Win32 结构 / 函数原型
# =====================================================================================
if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shcore = None
    try:
        _shcore = ctypes.WinDLL("shcore", use_last_error=True)
    except Exception:
        _shcore = None
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    _kernel32.SetThreadExecutionState.restype = wintypes.DWORD

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
                    ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
                    ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]

    class DEVMODEW(ctypes.Structure):
        _fields_ = [
            ("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
            ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
            ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
            ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long),
            ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
            ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
            ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
            ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
            ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
            ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
            ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
            ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD),
            ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
            ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
            ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD)]

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                    ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    _LPARAM = ctypes.c_ssize_t
    _MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE,
                                          ctypes.POINTER(RECT), _LPARAM)

    _user32.EnumDisplayDevicesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                            ctypes.POINTER(DISPLAY_DEVICEW), wintypes.DWORD]
    _user32.EnumDisplayDevicesW.restype = wintypes.BOOL
    _user32.EnumDisplaySettingsExW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                               ctypes.POINTER(DEVMODEW), wintypes.DWORD]
    _user32.EnumDisplaySettingsExW.restype = wintypes.BOOL
    _user32.ChangeDisplaySettingsExW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(DEVMODEW),
                                                 wintypes.HWND, wintypes.DWORD, ctypes.c_void_p]
    _user32.ChangeDisplaySettingsExW.restype = ctypes.c_long
    _user32.SetDisplayConfig.argtypes = [wintypes.UINT, ctypes.c_void_p, wintypes.UINT,
                                         ctypes.c_void_p, wintypes.UINT]
    _user32.SetDisplayConfig.restype = ctypes.c_long
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
    _user32.GetMonitorInfoW.restype = wintypes.BOOL
    _user32.EnumDisplayMonitors.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                                            _MONITORENUMPROC, _LPARAM]
    _user32.EnumDisplayMonitors.restype = wintypes.BOOL
    _user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
    _user32.SendInput.restype = wintypes.UINT
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL

    # ---- 光标叠加（DXGI 桌面复制不含鼠标指针，必须服务端自己画）----
    class CURSORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("hCursor", wintypes.HANDLE), ("ptScreenPos", POINT)]

    class ICONINFO(ctypes.Structure):
        _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD),
                    ("yHotspot", wintypes.DWORD), ("hbmMask", wintypes.HANDLE),
                    ("hbmColor", wintypes.HANDLE)]

    class BITMAP(ctypes.Structure):
        _fields_ = [("bmType", wintypes.LONG), ("bmWidth", wintypes.LONG),
                    ("bmHeight", wintypes.LONG), ("bmWidthBytes", wintypes.LONG),
                    ("bmPlanes", wintypes.WORD), ("bmBitsPixel", wintypes.WORD),
                    ("bmBits", ctypes.c_void_p)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long),
                    ("biHeight", ctypes.c_long), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _user32.GetCursorInfo.argtypes = [ctypes.POINTER(CURSORINFO)]
    _user32.GetCursorInfo.restype = wintypes.BOOL
    _user32.GetIconInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(ICONINFO)]
    _user32.GetIconInfo.restype = wintypes.BOOL
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
    _gdi32.GetObjectW.restype = ctypes.c_int
    _gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HANDLE, wintypes.UINT, wintypes.UINT,
                                 ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT]
    _gdi32.GetDIBits.restype = ctypes.c_int
    _gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    _gdi32.DeleteObject.restype = wintypes.BOOL

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", _ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


# =====================================================================================
# DPI 感知（进程级一次；SPEC §2 约束 1 / R1）
# =====================================================================================
_dpi_lock = threading.Lock()
_dpi_state = {"done": False, "mode": None}


def _ensure_dpi_aware():
    """声明 Per-Monitor-V2 DPI 感知。本机 125% 缩放：不声明时 SM_* 读到 1536x864（逻辑像素）。"""
    if not IS_WINDOWS:
        return "n/a"
    if _dpi_state["done"]:
        return _dpi_state["mode"]
    with _dpi_lock:
        if _dpi_state["done"]:
            return _dpi_state["mode"]
        mode = None
        try:
            fn = getattr(_user32, "SetProcessDpiAwarenessContext", None)
            if fn is not None:
                fn.argtypes = [ctypes.c_void_p]
                fn.restype = wintypes.BOOL
                # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
                if fn(ctypes.c_void_p(-4)):
                    mode = "per-monitor-v2"
        except Exception as e:
            _log("SetProcessDpiAwarenessContext failed: %r" % (e,))
        if mode is None and _shcore is not None:
            try:
                _shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
                _shcore.SetProcessDpiAwareness.restype = ctypes.c_long
                hr = _shcore.SetProcessDpiAwareness(2)    # PROCESS_PER_MONITOR_DPI_AWARE
                if hr in (0, 0x80070005):                 # S_OK 或 E_ACCESSDENIED(已设置过)
                    mode = "per-monitor" if hr == 0 else "already-set"
            except Exception as e:
                _log("SetProcessDpiAwareness failed: %r" % (e,))
        if mode is None:
            try:
                if _user32.SetProcessDPIAware():
                    mode = "system-aware"
            except Exception as e:
                _log("SetProcessDPIAware failed: %r" % (e,))
        # 线程级兜底：确保当前线程按物理像素读取
        try:
            fn2 = getattr(_user32, "SetThreadDpiAwarenessContext", None)
            if fn2 is not None:
                fn2.argtypes = [ctypes.c_void_p]
                fn2.restype = ctypes.c_void_p
                fn2(ctypes.c_void_p(-4))
        except Exception:
            pass
        mode = mode or "unknown"
        _dpi_state["done"] = True
        _dpi_state["mode"] = mode
        try:
            _log("dpi awareness: %s (primary=%sx%s virtual=%sx%s)" % (
                mode, _user32.GetSystemMetrics(0), _user32.GetSystemMetrics(1),
                _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
        except Exception:
            pass
        return mode


# =====================================================================================
# 显示设备 / 模式 / 拓扑
# =====================================================================================
def _display_devices():
    """EnumDisplayDevicesW 枚举全部显示适配器条目（含未激活的 Parsec/GameViewer 槽位）。"""
    out = []
    i = 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        if not _user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        out.append({"name": dd.DeviceName, "string": dd.DeviceString,
                    "flags": int(dd.StateFlags), "id": dd.DeviceID})
        i += 1
    return out


def _display_mode(devname):
    """某显示设备当前模式（实测）；无则 None。"""
    if not devname:
        return None
    dm = DEVMODEW()
    dm.dmSize = ctypes.sizeof(DEVMODEW)
    if not _user32.EnumDisplaySettingsExW(devname, ENUM_CURRENT_SETTINGS, ctypes.byref(dm), 0):
        return None
    return {"w": int(dm.dmPelsWidth), "h": int(dm.dmPelsHeight), "hz": int(dm.dmDisplayFrequency),
            "bpp": int(dm.dmBitsPerPel), "x": int(dm.dmPositionX), "y": int(dm.dmPositionY),
            "orient": int(dm.dmDisplayOrientation)}


def _list_modes(devname):
    """设备支持的模式集合 {(w, h, hz)}。"""
    modes = set()
    for i in range(0, 512):
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not _user32.EnumDisplaySettingsExW(devname, i, ctypes.byref(dm), 0):
            break
        modes.add((int(dm.dmPelsWidth), int(dm.dmPelsHeight), int(dm.dmDisplayFrequency)))
    return modes


def _pick_hz(modes, w, h, want):
    hzs = sorted(hz for (mw, mh, hz) in modes if mw == w and mh == h and hz > 0)
    if not hzs:
        return None
    if want in hzs:
        return want
    return min(hzs, key=lambda v: (abs(v - want), v))


def _monitors():
    """EnumDisplayMonitors + GetMonitorInfoW -> [{'rect':(l,t,r,b),'primary':bool}]"""
    res = []

    def cb(hmon, hdc, lprc, lparam):
        try:
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcMonitor
                res.append({"rect": (int(r.left), int(r.top), int(r.right), int(r.bottom)),
                            "primary": bool(mi.dwFlags & 1)})
            elif lprc:
                r = lprc.contents
                res.append({"rect": (int(r.left), int(r.top), int(r.right), int(r.bottom)),
                            "primary": False})
        except Exception:
            pass
        return True

    _user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(cb), 0)
    return res


def _monitors_union():
    ms = _monitors()
    if not ms:
        return None
    l = min(m["rect"][0] for m in ms)
    t = min(m["rect"][1] for m in ms)
    r = max(m["rect"][2] for m in ms)
    b = max(m["rect"][3] for m in ms)
    return (l, t, r, b)


def _snapshot():
    """当前显示拓扑快照（主屏保护/定位用）。"""
    devs = _display_devices()
    mons = _monitors()
    prim_mon = next((m for m in mons if m["primary"]), mons[0] if mons else None)
    prim_dev = None
    for d in devs:
        if (d["flags"] & DISPLAY_DEVICE_PRIMARY) and (d["flags"] & DISPLAY_DEVICE_ACTIVE):
            prim_dev = d["name"]
            break
    parsec_active = sorted(d["name"].upper() for d in devs
                           if "parsec" in (d["string"] or "").lower() and (d["flags"] & DISPLAY_DEVICE_ACTIVE))
    return {
        "monitors": [(m["rect"], m["primary"]) for m in mons],
        "primary_rect": prim_mon["rect"] if prim_mon else None,
        "primary_dev": prim_dev,
        "primary_mode": _display_mode(prim_dev) if prim_dev else None,
        "parsec_active": parsec_active,
    }


def _primary_mode_same(a, b):
    if not a or not b:
        return False
    for k in ("w", "h", "bpp", "x", "y", "orient"):
        if a.get(k) != b.get(k):
            return False
    return True


def _primary_same(base, cur):
    return (cur.get("primary_dev") == base.get("primary_dev")
            and cur.get("primary_rect") == base.get("primary_rect")
            and _primary_mode_same(base.get("primary_mode"), cur.get("primary_mode")))


def _find_new_virtual_device(base):
    """SDC 扩屏后新激活的 Parsec 显示设备名（如 \\.\\DISPLAY15）；未出现返回 None。"""
    for d in _display_devices():
        if "parsec" not in (d["string"] or "").lower():
            continue
        if not (d["flags"] & DISPLAY_DEVICE_ACTIVE):
            continue
        if d["name"].upper() in base["parsec_active"]:
            continue
        if _display_mode(d["name"]) is not None:
            return d["name"]
    # 兜底：名字与基线冲突（极少数情况下取基线时旧虚拟屏尚未拆净）。若桌面显示器数量确实
    # 比基线多，则取当前 Parsec 且已有有效模式的设备；最终仍由 _verify_state 严格校验。
    try:
        mons = _monitors()
        if len(mons) > len(base["monitors"]):
            for d in _display_devices():
                if ("parsec" in (d["string"] or "").lower()) and (d["flags"] & DISPLAY_DEVICE_ACTIVE) \
                        and _display_mode(d["name"]) is not None:
                    return d["name"]
    except Exception:
        pass
    return None


def _wait_parsec_gone(timeout=1.5):
    """等待 OS 枚举中不再有 ACTIVE 的 Parsec 显示设备（REMOVE 后 PnP 拆除是异步的）。

    返回消失耗时(ms)；超时仍有残留返回 None。用于 stop 返回前确认单输出已恢复，
    以及 start 取基线前避免把尚未拆净的旧虚拟屏算进基线。
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if not _snapshot()["parsec_active"]:
                return (time.time() - t0) * 1000.0
        except Exception:
            return (time.time() - t0) * 1000.0
        time.sleep(0.04)
    return None


def _change_display_mode(devname, w, h, hz, x, y):
    """仅对 devname 设模式与位置（flags=0：动态切换，不写注册表）。返回 DISP_CHANGE_* 码。"""
    dm = DEVMODEW()
    dm.dmSize = ctypes.sizeof(DEVMODEW)
    if not _user32.EnumDisplaySettingsExW(devname, ENUM_CURRENT_SETTINGS, ctypes.byref(dm), 0):
        return -100
    dm.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY | DM_POSITION
    dm.dmPelsWidth = int(w)
    dm.dmPelsHeight = int(h)
    dm.dmDisplayFrequency = int(hz)
    dm.dmPositionX = int(x)
    dm.dmPositionY = int(y)
    return int(_user32.ChangeDisplaySettingsExW(devname, ctypes.byref(dm), None, 0, None))


def _verify_state(base, cur, virt, w, h, tx, ty):
    """核对：主屏未变；恰好多出 1 块非主屏显示器，矩形 == (tx,ty,tx+w,ty+h) 且在主屏右侧；虚拟屏模式一致。"""
    if cur["primary_dev"] != base["primary_dev"]:
        return False, "primary device changed: %r -> %r" % (base["primary_dev"], cur["primary_dev"])
    if cur["primary_rect"] != base["primary_rect"]:
        return False, "primary rect changed: %r -> %r" % (base["primary_rect"], cur["primary_rect"])
    if not _primary_mode_same(base["primary_mode"], cur["primary_mode"]):
        return False, "primary mode changed: %r -> %r" % (base["primary_mode"], cur["primary_mode"])
    base_mons = base["monitors"]
    cur_mons = cur["monitors"]
    if len(cur_mons) != len(base_mons) + 1:
        return False, "monitor count %d (expected %d)" % (len(cur_mons), len(base_mons) + 1)
    for m in base_mons:
        if m not in cur_mons:
            return False, "baseline monitor missing/changed: %r" % (m,)
    new_mons = [m for m in cur_mons if m not in base_mons]
    if len(new_mons) != 1:
        return False, "new monitor ambiguous: %r" % (new_mons,)
    if new_mons[0][1]:
        return False, "new monitor is primary"
    expect = (tx, ty, tx + w, ty + h)
    if new_mons[0][0] != expect:
        return False, "new monitor rect %r != expected %r" % (new_mons[0][0], expect)
    pr = base["primary_rect"]
    if not (pr and tx >= pr[2] and ty == pr[1]):
        return False, "new monitor not right of primary"
    vm = _display_mode(virt)
    if vm is None:
        return False, "virtual display has no current mode"
    if (vm["w"], vm["h"]) != (w, h):
        return False, "virtual mode %dx%d != %dx%d" % (vm["w"], vm["h"], w, h)
    if vm["x"] != tx or vm["y"] != ty:
        return False, "virtual position %d,%d != %d,%d" % (vm["x"], vm["y"], tx, ty)
    return True, None


def _activate_virtual_display(base):
    """SetDisplayConfig(SDC_APPLY|SDC_TOPOLOGY_EXTEND) 扩展桌面到新 ADD 的虚拟屏并返回其设备名。"""
    for attempt in range(4):
        rc = int(_user32.SetDisplayConfig(0, None, 0, None, SDC_APPLY | SDC_TOPOLOGY_EXTEND))
        if rc != 0:
            _log("SetDisplayConfig(EXTEND|APPLY) attempt %d -> %d" % (attempt + 1, rc))
            rc2 = int(_user32.SetDisplayConfig(0, None, 0, None,
                                               SDC_APPLY | SDC_TOPOLOGY_EXTEND | SDC_ALLOW_CHANGES))
            if rc2 != 0:
                _log("SetDisplayConfig(EXTEND|APPLY|ALLOW_CHANGES) -> %d" % rc2)
        t_end = time.time() + 1.2
        while time.time() < t_end:
            dev = _find_new_virtual_device(base)
            if dev is not None:
                return dev
            time.sleep(0.05)
        time.sleep(0.15)
    return None


def _wait_settled(base, virt, w, h, tx, ty, timeout=2.6):
    t_end = time.time() + timeout
    last_why = None
    while time.time() < t_end:
        cur = _snapshot()
        ok, why = _verify_state(base, cur, virt, w, h, tx, ty)
        if ok:
            vm = _display_mode(virt)
            return {"devname": virt, "x": vm["x"], "y": vm["y"], "w": vm["w"], "h": vm["h"],
                    "hz": vm["hz"]}
        last_why = why
        if why and (why.startswith("primary") or "primary" in why and "missing" not in why):
            # 主屏被改动：不再等，交给上层立即回滚
            break
        time.sleep(0.08)
    if last_why:
        _log("topology check not settled: %s" % last_why)
    return None


# =====================================================================================
# 输入注入（SendInput）
# =====================================================================================
_input_lock = threading.Lock()      # 只保护 _pressed/_input_state/_inj_busy 等小字段；
                                    # **绝不在持锁时调用 SendInput**（SendInput 可能被系统级输入钩子无限阻塞）
_pressed = {"left": False, "right": False}
_input_state = {"ts": 0.0, "rate": collections.deque(), "dropped": 0, "coord_warned": False,
                "busy": 0, "busy_log_t": 0.0}
_inj_queue = queue.Queue(maxsize=INJECT_QUEUE_MAX)
_inj_thread = None
_inj_busy = False                   # worker 正在执行或队列非空（受 _input_lock 保护）
_inj_retire = False                 # teardown 时置位：worker 排空队列后退出（受 _input_lock 保护）


class _InjDone(object):
    __slots__ = ("ev", "ok")

    def __init__(self):
        self.ev = threading.Event()
        self.ok = False


def _mouse_input(dx, dy, flags, data=0):
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi.dx = int(dx)
    inp.mi.dy = int(dy)
    inp.mi.mouseData = int(data) & 0xFFFFFFFF
    inp.mi.dwFlags = int(flags)
    inp.mi.time = 0
    inp.mi.dwExtraInfo = 0
    return inp


def _send_inputs(events):
    """真正调用 user32.SendInput。只在注入 worker 线程里调用（可能被系统卡住，绝不放在请求/拆除线程）。"""
    if not events:
        return True
    try:
        n = len(events)
        arr = (INPUT * n)(*events)
        sent = int(_user32.SendInput(n, ctypes.byref(arr), ctypes.sizeof(INPUT)))
        if sent != n:
            _log("SendInput sent %d/%d err=%d" % (sent, n, ctypes.get_last_error()))
            return False
        return True
    except Exception as e:
        _log("SendInput exception: %r" % (e,))
        return False


def _inject_worker():
    """按入队顺序串行执行 SendInput（保证 move/down/up 顺序）的 worker。

    * 看门狗隔离：SendInput 若被系统级钩子卡住，只卡住本线程；请求线程最多等 INJECT_TIMEOUT。
    * 卡死复位：某批 SendInput 实际阻塞超过 INJECT_HANG_S 才返回，说明期间输入通道异常 ->
      补发左右键 up 并清 _pressed，避免卡住期间被拒绝的 up 造成粘键。
    * 不常驻：队列空闲超 INJECT_WORKER_IDLE_S 退出；teardown 置 _inj_retire 后队列排空即退出。
    """
    global _inj_busy, _inj_thread, _inj_retire
    while True:
        try:
            evs, done = _inj_queue.get(timeout=INJECT_WORKER_IDLE_S)
        except queue.Empty:
            with _input_lock:
                if _inj_queue.empty() and not _inj_busy:
                    _inj_retire = False
                    if _inj_thread is threading.current_thread():
                        _inj_thread = None
                    return
            continue
        except Exception as e:
            _log("inject worker get error: %r" % (e,))
            time.sleep(0.05)
            continue
        if evs is None:                      # teardown 的退役唤醒哨兵
            with _input_lock:
                if _inj_queue.empty():
                    _inj_busy = False        # 哨兵之后已无真实事件：worker 空闲
                if _inj_retire and _inj_queue.empty() and not _inj_busy:
                    _inj_retire = False
                    if _inj_thread is threading.current_thread():
                        _inj_thread = None
                    return
            continue
        t0 = time.monotonic()
        try:
            ok = _send_inputs(evs)
        except Exception as e:
            _log("inject worker error: %r" % (e,))
            ok = False
        took = time.monotonic() - t0
        if done is not None:
            done.ok = ok
            done.ev.set()
        if took > INJECT_HANG_S:
            try:
                with _input_lock:
                    _pressed["left"] = False
                    _pressed["right"] = False
                    _input_state["busy"] += 1
                    nbusy = _input_state["busy"]
                _log("SendInput blocked %.0f ms -> input channel reset #%d (release both buttons)" % (
                    took * 1000.0, nbusy))
                _send_inputs([_mouse_input(0, 0, MOUSEEVENTF_LEFTUP),
                              _mouse_input(0, 0, MOUSEEVENTF_RIGHTUP)])
            except Exception as e:
                _log("inject worker reset error: %r" % (e,))
        with _input_lock:
            if _inj_queue.empty():
                _inj_busy = False
                if _inj_retire:
                    _inj_retire = False
                    if _inj_thread is threading.current_thread():
                        _inj_thread = None
                    return


def _ensure_inj_worker_locked():
    """调用方必须持有 _input_lock。确保注入 worker 存活（不在时新建）。"""
    global _inj_thread, _inj_retire
    if _inj_thread is not None and _inj_thread.is_alive():
        _inj_retire = False
        return True
    _inj_retire = False
    try:
        t = threading.Thread(target=_inject_worker, name="screen-input", daemon=True)
        t.start()
        _inj_thread = t
    except Exception as e:
        _log("inject worker start failed: %r" % (e,))
        _inj_thread = None
    return _inj_thread is not None


def _enqueue_inputs(evs, deadline=None):
    """提交一批 SendInput 事件给注入 worker（保序）。返回 (accepted, acked, err)：
      accepted 已入队（入队即按序执行）；acked 是否在 deadline 前拿到执行结果；err 文案或 None
    deadline=None：只入队不等结果（拆除/粘键兜底，调用方永不阻塞）。
    带 deadline：worker 正忙（上一条还在执行/排队）-> 立即拒绝 (False, False, "input busy")，不堆积；
                已入队但 deadline 内未执行完 -> (True, False, "input busy")（事件仍在队列里，恢复后按序执行）。
    """
    global _inj_busy
    if not evs:
        return True, True, None
    busy_log = False
    with _input_lock:
        if not _ensure_inj_worker_locked():
            return False, False, "input inject failed"
        if deadline is not None and _inj_busy:
            now = time.time()
            if now - _input_state["busy_log_t"] >= 5.0:
                _input_state["busy_log_t"] = now
                busy_log = True
            else:
                return False, False, "input busy"
        else:
            _inj_busy = True
    if busy_log:
        _log("input busy: inject worker occupied, request rejected")
        return False, False, "input busy"
    if deadline is None:
        try:
            _inj_queue.put_nowait((evs, None))
        except queue.Full:
            with _input_lock:
                if _inj_queue.empty():
                    _inj_busy = False
            _log("inject queue full, release dropped")
            return False, False, "input busy"
        return True, None, None
    done = _InjDone()
    try:
        _inj_queue.put_nowait((evs, done))
    except queue.Full:
        with _input_lock:
            if _inj_queue.empty():
                _inj_busy = False
        return False, False, "input busy"
    remain = deadline - time.monotonic()
    if remain > 0 and done.ev.wait(remain):
        if done.ok:
            return True, True, None
        return True, False, "input inject failed"
    return True, False, "input busy"


def _release_all_pressed(reason):
    """强制释放所有仍处于按下状态的鼠标键（不移动光标）。

    拆除 / 粘键兜底调用：快路径判空；取锁带超时；只把 up 事件交给注入 worker，不直接调 SendInput。
    因此即使 SendInput 被系统卡死，teardown 也绝不会阻塞在输入锁或 SendInput 上。
    """
    if not (_pressed["left"] or _pressed["right"]):
        return
    if not _input_lock.acquire(timeout=0.2):
        _log("release pressed (%s): input lock busy, skipped" % reason)
        return
    try:
        keys = [b for b in ("left", "right") if _pressed[b]]
        for b in keys:
            _pressed[b] = False
    finally:
        _input_lock.release()
    if not keys:
        return
    evs = [_mouse_input(0, 0, MOUSEEVENTF_LEFTUP if b == "left" else MOUSEEVENTF_RIGHTUP) for b in keys]
    acc, _acked, err = _enqueue_inputs(evs, None)
    _log("released pressed button(s) %s (%s) queued=%s%s" % (keys, reason, acc, "" if acc else " err=%s" % err))


def _sticky_check():
    """粘键兜底：任一键按下且 30s 无输入 -> 强制 up。由 keepalive 线程每秒调用（非阻塞）。"""
    if not (_pressed["left"] or _pressed["right"]):
        return
    if time.time() - _input_state["ts"] > STICKY_TIMEOUT:
        _log("sticky button timeout (>%ds without input), forcing release" % int(STICKY_TIMEOUT))
        _release_all_pressed("sticky-timeout")


def _map_to_abs(rect, fx, fy):
    """虚拟屏归一化坐标 -> 像素 -> 虚拟桌面绝对坐标 0..65535。返回 (mx,my,px,py) 或 None。"""
    _ensure_dpi_aware()
    l, t, w, h = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
    if w <= 0 or h <= 0:
        return None
    px = int(round(l + fx * w))
    py = int(round(t + fy * h))
    px = max(l, min(l + w - 1, px))
    py = max(t, min(t + h - 1, py))
    vx = int(_user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(_user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = int(_user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = int(_user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    if vw <= 1 or vh <= 1:
        return None
    # DPI 自检：系统报告的虚拟桌面包围盒必须等于枚举到的显示器并集（未声明 DPI 感知时 125% 缩放会不一致）
    union = _monitors_union()
    if union is None or union != (vx, vy, vx + vw, vy + vh):
        if not _input_state["coord_warned"]:
            _input_state["coord_warned"] = True
            _log("coordinate space mismatch: metrics=(%d,%d,%d,%d) union=%r" % (vx, vy, vw, vh, union))
        return None
    mx = int(round((px - vx) * 65535.0 / (vw - 1)))
    my = int(round((py - vy) * 65535.0 / (vh - 1)))
    mx = max(0, min(65535, mx))
    my = max(0, min(65535, my))
    return mx, my, px, py


def _inject(t, fx, fy, btn, dy, rect):
    """构造 SendInput 事件并交给注入 worker；整个请求最多等 INJECT_TIMEOUT。
    返回 (ok, error_or_None)。不持 _input_lock 调用 SendInput（只做极短暂临界区更新 _pressed）。
    错误文案：超时/worker 忙 -> "input busy"；SendInput 返回 0 / worker 起不来 -> "input inject failed"。
    """
    m = _map_to_abs(rect, fx, fy)
    if m is None:
        return False, "coordinate space mismatch"
    mx, my, px, py = m
    base = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    dn_flag = MOUSEEVENTF_LEFTDOWN if btn == "left" else MOUSEEVENTF_RIGHTDOWN
    up_flag = MOUSEEVENTF_LEFTUP if btn == "left" else MOUSEEVENTF_RIGHTUP
    deadline = time.monotonic() + INJECT_TIMEOUT

    def ev_move():
        return _mouse_input(mx, my, base)

    def ev_down():
        return _mouse_input(mx, my, base | dn_flag)

    def ev_up():
        return _mouse_input(mx, my, base | up_flag)

    def set_pressed(v):
        with _input_lock:
            _pressed[btn] = bool(v)

    def cur_pressed():
        return bool(_pressed[btn])

    try:
        if t == "tap":
            acc, acked, err = _enqueue_inputs([ev_move()], deadline)
            if not acc:
                return False, err
            if acked is False:
                return False, err          # move 未在预算内完成（超时/失败）：不再入队 down/up
            time.sleep(0.01)
            acc, acked, err = _enqueue_inputs([ev_down()], deadline)
            if acc:
                set_pressed(acked is not False)   # 超时=已入队稍后执行，先按"按下"记，交给 up/粘键兜底
            if not acc:
                return False, err
            time.sleep(0.015)
            acc, acked, err = _enqueue_inputs([ev_up()], deadline)
            if acc:
                set_pressed(False)
                return (True, None) if acked else (False, err or "input busy")
            return False, err
        if t == "down":
            evs = [ev_move()]
            if cur_pressed():
                evs.append(ev_up())        # 已是按下状态：先补 up 再 down，防重复 down 粘键
            evs.append(ev_down())
            acc, acked, err = _enqueue_inputs(evs, deadline)
            if not acc:
                return False, err
            set_pressed(acked is not False)
            return (True, None) if acked else (False, err or "input busy")
        if t == "move":
            acc, acked, err = _enqueue_inputs([ev_move()], deadline)
            if acc and acked:
                return True, None
            return False, err or "input busy"
        if t == "up":
            acc, acked, err = _enqueue_inputs([ev_move(), ev_up()], deadline)
            if not acc:
                return False, err
            set_pressed(False)             # 幂等：无论此前是否按下都发 up
            return (True, None) if acked else (False, err or "input busy")
        if t == "wheel":
            acc, acked, err = _enqueue_inputs([ev_move()], deadline)
            if not acc:
                return False, err
            if acked is False:
                return False, err
            if dy == 0:
                return True, None
            data = ctypes.c_uint32(dy & 0xFFFFFFFF).value
            acc, acked, err = _enqueue_inputs([_mouse_input(mx, my, MOUSEEVENTF_WHEEL, data)], deadline)
            if acc and acked:
                return True, None
            return False, err or "input busy"
    except Exception as e:
        _log("inject error t=%s: %r" % (t, e))
        return False, "input inject failed"
    return False, "unknown input type"


def _is_finite_number(v):
    if isinstance(v, bool):
        return False
    if not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(float(v))
    except Exception:
        return False


# =====================================================================================
# 状态与帧缓冲
# =====================================================================================
_life_lock = threading.RLock()      # 串行化 start/stop/自动拆除（可能阻塞几秒）
_st_lock = threading.Lock()         # 保护 _state（只做短临界区）
_frame_cond = threading.Condition() # 保护 _frame + viewers 计数

_state = {
    "active": False, "error": None, "width": 0, "height": 0, "hz": 0, "mode": None,
    "rect": None, "position_ok": None, "fallback": False,
}
_frame = {
    "seq": 0, "jpeg": None, "ts": 0.0, "viewers": 0, "stream_gen": 0,
    "events": collections.deque(), "capturing": False, "cap_start": 0.0,
}

# 生命周期私有状态（仅在持有 _life_lock 的线程里读写；心跳/采集线程只读自己那份引用）
_handle = None
_indices = []
_hb_stop = None
_hb_thread = None
_hb_dev = [None]                    # 心跳线程据此复查虚拟屏是否仍在 OS 中
_cap_stop = None
_cap_thread = None
_teardown_pending = False           # 受 _st_lock 保护
_dx_lock = threading.Lock()
_dx_factory = None
_probe_cache = {"t": 0.0, "v": False}
_platform_cache = {"v": None}
_supported_logged = {"v": False}


def _fallback_enabled():
    return os.environ.get("NEXUS_SCREEN_FALLBACK", "") == "1"


def _platform_supported():
    if _platform_cache["v"] is not None:
        return _platform_cache["v"]
    ok = False
    try:
        if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
            v = sys.getwindowsversion()
            ok = (v.major > 10) or (v.major == 10 and v.build >= 18362)
    except Exception:
        ok = False
    _platform_cache["v"] = bool(ok)
    return ok


def _is_active():
    with _st_lock:
        return bool(_state["active"])


def _probe_driver_cached():
    """轻量探测驱动是否可用（可打开 VDD 设备接口）。缓存 1s，避免高频 status 反复开句柄。"""
    now = time.time()
    if now - _probe_cache["t"] < 1.0:
        return _probe_cache["v"]
    inst = False
    try:
        inst, _ver = vdd_ctl.probe()
    except Exception:
        inst = False
    _probe_cache["t"] = now
    _probe_cache["v"] = bool(inst)
    return _probe_cache["v"]


def _reap_dead_capture():
    """自愈：若 active 但采集线程已不在（异常退出/被意外结束），非阻塞触发后台拆除让状态真实收敛。
    判定使用的 (active, _cap_thread) 必须在同一把 _st_lock 下读取，避免读到半更新快照；
    _begin_session 保证先 start 采集线程、后在 _st_lock 内发布 active=True。"""
    try:
        with _st_lock:
            active = bool(_state["active"])
            pending = _teardown_pending
            ct = _cap_thread
        if not active or pending:
            return
        if ct is None or not ct.is_alive():
            _log("capture thread is not alive while active -> trigger teardown")
            _spawn_teardown("采集线程异常退出，已移除副屏", clear_error=False)
    except Exception as e:
        _log("reap dead capture error: %r" % (e,))


def _status_view():
    """构造 /api/screen/status 响应（不抛异常、不获取 _life_lock）。"""
    _reap_dead_capture()
    supported = _platform_supported()
    with _st_lock:
        st = dict(_state)
    active = bool(st["active"])
    if active and not st["fallback"]:
        drv = True
    else:
        drv = _probe_driver_cached() if supported else False
    with _frame_cond:
        viewers = int(_frame["viewers"])
        capturing = bool(_frame["capturing"]) and viewers > 0
        events = list(_frame["events"])
        cap_start = float(_frame["cap_start"] or 0.0)
    now = time.time()
    with _q_lock:
        q_mode = _qstate["mode"]
        q_tier = _qstate["tier"] if q_mode == "auto" else q_mode
        q_last = dict(_qstate["last"])
        kbps = _quality_kbps_locked(now)
    fps = TARGET_FPS if active else 0
    fps_actual = 0
    if active and viewers > 0 and events:
        ev = [t for t in events if now - t <= 5.0]
        if ev:
            span = now - cap_start if cap_start > 0 else 5.0
            span = max(0.5, min(5.0, span))
            fps_actual = int(round(len(ev) / span))
    if not supported:
        ok, err = False, "当前系统不支持虚拟显示器"
    elif not drv and not (st["fallback"] and active):
        ok, err = False, "虚拟显示驱动未安装"
    else:
        ok, err = True, (None if active else st["error"])
    return {
        "ok": bool(ok),
        "supported": bool(supported),
        "driver_installed": bool(drv),
        "active": active,
        "width": int(st["width"]) if active else 0,
        "height": int(st["height"]) if active else 0,
        "fps": int(fps),
        "viewers": viewers,
        "driver": DRIVER_NAME if drv else None,
        "mode": st["mode"] if active else None,
        "error": err,
        # ---- 追加只读字段（SPEC §4.5 / Q3，均只增不改）----
        "rect": st["rect"] if active else None,
        "position_ok": st["position_ok"] if active else None,
        "capturing": bool(capturing),
        "fps_actual": int(fps_actual),
        # ---- 清晰度档位 / 最近一帧参数 / 码率（前端用）----
        "quality_mode": q_mode,
        "quality_tier": q_tier,
        "frame_w": int(q_last.get("w") or 0),
        "frame_h": int(q_last.get("h") or 0),
        "jpeg_q": int(q_last.get("q") or 0),
        "cursor_drawn": bool(q_last.get("drawn")),
        "kbps": int(kbps),
        "fallback": bool(st["fallback"]),
        "ts": round(now, 3),
    }


def _internal_error_view():
    return {"ok": False, "supported": _platform_supported(), "driver_installed": False,
            "active": False, "width": 0, "height": 0, "fps": 0, "viewers": 0, "driver": None,
            "mode": None, "error": "内部错误", "rect": None, "position_ok": None,
            "capturing": False, "fps_actual": 0, "quality_mode": DEFAULT_QUALITY_MODE,
            "quality_tier": DEFAULT_QUALITY_MODE, "frame_w": 0, "frame_h": 0, "jpeg_q": 0,
            "cursor_drawn": False, "kbps": 0,
            "fallback": False, "ts": round(time.time(), 3)}


# =====================================================================================
# 采集 / 编码 / 推流
# =====================================================================================
def _publish(jpeg, now):
    """发布最新 JPEG（seq+1）并唤醒所有 viewer；没有 viewer 时丢弃。"""
    with _frame_cond:
        if _frame["viewers"] <= 0:
            return
        _frame["seq"] += 1
        _frame["jpeg"] = jpeg
        _frame["ts"] = now
        ev = _frame["events"]
        ev.append(now)
        while ev and now - ev[0] > 5.0:
            ev.popleft()
        _frame_cond.notify_all()


def _acquire_factory(refresh=False):
    """取 dxcam DXFactory；refresh/首次时丢弃旧单例并重新枚举 DXGI 适配器与输出。

    dxcam 0.3.0 的 DXFactory 是 Singleton 且只在 __init__ 里枚举一次，拓扑变化（ADD/REMOVE 虚拟屏）
    后必须重建，否则看不到新输出。
    """
    global _dx_factory
    import dxcam
    with _dx_lock:
        if refresh or _dx_factory is None:
            if _dx_factory is not None:
                try:
                    _dx_factory.clean_up()
                except Exception:
                    pass
                _dx_factory = None
            try:
                dxcam.Singleton._instances.pop(dxcam.DXFactory, None)
            except Exception as e:
                _log("dxcam singleton pop failed: %r" % (e,))
            _dx_factory = dxcam.DXFactory()
        return _dx_factory


def _release_factory():
    global _dx_factory
    try:
        import dxcam
    except Exception:
        _dx_factory = None
        return
    with _dx_lock:
        if _dx_factory is not None:
            try:
                _dx_factory.clean_up()
            except Exception:
                pass
            _dx_factory = None
        try:
            dxcam.Singleton._instances.pop(dxcam.DXFactory, None)
        except Exception:
            pass


def _close_cam(cam):
    if cam is None:
        return
    try:
        cam.release()
    except Exception as e:
        _log("camera release error: %r" % (e,))


def _outputs_summary(fac):
    out = []
    try:
        for i, outs in enumerate(fac.outputs):
            out.append((i, [str(getattr(o, "devicename", "?")) for o in outs]))
    except Exception:
        pass
    return out


def _find_output(fac, devname):
    """在已枚举的 DXFactory 里按 GDI 设备名精确匹配输出，返回 (device_idx, output_idx, primary)。"""
    di = oi = -1
    prim = (-1, -1)
    for i, outs in enumerate(fac.outputs):
        for j, o in enumerate(outs):
            dn = str(getattr(o, "devicename", "") or "")
            md = fac.output_metadata.get(dn)
            is_prim = bool(md[1]) if (md and len(md) > 1) else False
            if dn and dn.lower() == devname.lower():
                return i, j, prim if prim[0] >= 0 else ((i, j) if is_prim else (-1, -1))
            if is_prim and prim[0] < 0:
                prim = (i, j)
    return -1, -1, prim


def _open_camera(devname, attempts=4, gap=0.25):
    """在 DXGI 输出里按设备名匹配虚拟屏输出并创建相机。返回 (cam, dev_idx, out_idx, err)。

    每次重试都重建 DXFactory 重新枚举 DXGI（拓扑刚变化时枚举可能滞后），绝不回落到主屏。
    """
    last = None
    for attempt in range(attempts):
        if attempt > 0:
            time.sleep(gap)
        try:
            fac = _acquire_factory(refresh=(attempt > 0))
        except Exception as e:
            last = "DXFactory init failed: %r" % (e,)
            continue
        with _dx_lock:
            di, oi, prim = _find_output(fac, devname)
            if di < 0 and _fallback_enabled() and prim[0] >= 0:
                di, oi = prim
                _log("WARNING NEXUS_SCREEN_FALLBACK=1: capturing PRIMARY output instead of %s" % devname)
            if di < 0:
                last = "virtual output %s not in DXGI outputs %s" % (devname, _outputs_summary(fac))
                continue
            try:
                cam = fac.create(device_idx=di, output_idx=oi, output_color="BGR")
            except Exception as e:
                last = "camera create failed: %r" % (e,)
                continue
            if cam is None:
                last = "camera create returned None (device_idx=%d output_idx=%d)" % (di, oi)
                continue
            return cam, di, oi, None
    return None, -1, -1, last


def _fatal_capture(msg):
    """采集持续失败：触发后台拆除（REMOVE + 停心跳 + 关句柄），并记 error。"""
    _log("FATAL capture: %s" % msg)
    _spawn_teardown(msg, clear_error=False)


# =====================================================================================
# 清晰度档位（quality_mode）+ kbps 统计
# =====================================================================================
_q_lock = threading.Lock()
_qstate = {
    "mode": DEFAULT_QUALITY_MODE,     # 用户选择：auto|high|mid|low
    "tier": DEFAULT_QUALITY_MODE,     # 实际生效档位（auto 时自适应；固定模式恒等于 mode）
    "last": {"w": 0, "h": 0, "q": 0, "drawn": False},   # 最近一帧实际编码参数
    "bytes": collections.deque(),     # (ts, nbytes) 最近 5s，用于 kbps
    "over": 0, "n": 0, "size_sum": 0, "enc_sum": 0.0, "adapt_t": time.time(),
}


def _quality_mode():
    with _q_lock:
        return _qstate["mode"]


def _quality_tier():
    with _q_lock:
        return _qstate["tier"] if _qstate["mode"] == "auto" else _qstate["mode"]


def _set_quality_mode(mode):
    """设置清晰度模式；非法值返回 False。切到 auto 时从 high 起步重新自适应。"""
    if not isinstance(mode, str) or mode not in QUALITY_MODES:
        return False
    with _q_lock:
        _qstate["mode"] = mode
        _qstate["tier"] = "high" if mode == "auto" else mode
        _qstate.update({"over": 0, "n": 0, "size_sum": 0, "enc_sum": 0.0, "adapt_t": time.time()})
    _log("quality mode -> %s (tier=%s)" % (mode, "high" if mode == "auto" else mode))
    return True


def _reset_quality_stats():
    """stop/拆除时清空"最近一帧"参数与 kbps 窗口，避免 status 假报旧帧信息。"""
    try:
        with _q_lock:
            _qstate["last"] = {"w": 0, "h": 0, "q": 0, "drawn": False}
            _qstate["bytes"].clear()
            _qstate.update({"over": 0, "n": 0, "size_sum": 0, "enc_sum": 0.0, "adapt_t": time.time()})
    except Exception:
        pass


def _note_bytes(now, nbytes):
    try:
        with _q_lock:
            b = _qstate["bytes"]
            b.append((now, int(nbytes)))
            while b and now - b[0][0] > 5.0:
                b.popleft()
    except Exception:
        pass


def _note_frame(now, nbytes, w, h, q, drawn):
    try:
        with _q_lock:
            _qstate["last"] = {"w": int(w), "h": int(h), "q": int(q), "drawn": bool(drawn)}
        _note_bytes(now, nbytes)
    except Exception:
        pass


def _quality_kbps_locked(now):
    b = _qstate["bytes"]
    while b and now - b[0][0] > 5.0:
        b.popleft()
    if not b:
        return 0
    span = max(0.5, now - b[0][0])
    total = sum(n for _t, n in b)
    return int(round(total * 8.0 / 1000.0 / span))


def _quality_view():
    """GET/POST /api/screen/quality 的响应体（永不抛异常）。"""
    try:
        now = time.time()
        with _q_lock:
            mode = _qstate["mode"]
            tier = _qstate["tier"] if mode == "auto" else mode
            last = dict(_qstate["last"])
            kbps = _quality_kbps_locked(now)
        p = QUALITY_PRESETS.get(tier, QUALITY_PRESETS["high"])
        return {
            "ok": True,
            "mode": mode,
            "tier": tier,
            "available": list(QUALITY_MODES),
            "frame_w": int(last.get("w") or 0),
            "frame_h": int(last.get("h") or 0),
            "jpeg_q": int(last.get("q") or 0),
            "cursor_drawn": bool(last.get("drawn")),
            "kbps": int(kbps),
            "budget_bytes": int(p["budget"]),
            "target_fps": int(TARGET_FPS),
            "keepalive_fps": int(round(1.0 / KEEPALIVE_DUP)),
            "presets": {k: dict(v) for k, v in QUALITY_PRESETS.items()},
        }
    except Exception as e:
        _log("quality view error: %r" % (e,))
        return {"ok": False, "error": "internal error", "mode": DEFAULT_QUALITY_MODE}


def _auto_adapt(now, nbytes, enc_ms, tier):
    """auto 档自适应：连续 3 帧超体积预算或超编码耗时预算 -> 降一档；
    连续 ~8s 平均体积 <55% 预算且平均编码耗时 <50% 预算 -> 升一档。失败不影响主流程。"""
    try:
        budget = QUALITY_PRESETS[tier]["budget"]
        over = (nbytes > budget) or (enc_ms > ENC_BUDGET_MS)
        with _q_lock:
            if over:
                _qstate["over"] += 1
                if _qstate["over"] >= 3:
                    i = QUALITY_ORDER.index(tier)
                    if i + 1 < len(QUALITY_ORDER):
                        _qstate["tier"] = QUALITY_ORDER[i + 1]
                        _log("quality auto: tier %s -> %s (size=%.0fKB enc=%.0fms budget=%.0fKB)" % (
                            tier, _qstate["tier"], nbytes / 1024.0, enc_ms, budget / 1024.0))
                    # 降档后重新累计，避免把降档前的重帧带进后续的升档评估
                    _qstate.update({"over": 0, "n": 0, "size_sum": 0, "enc_sum": 0.0, "adapt_t": now})
                    return
            else:
                _qstate["over"] = 0
            _qstate["n"] += 1
            _qstate["size_sum"] += int(nbytes)
            _qstate["enc_sum"] += float(enc_ms)
            if now - _qstate["adapt_t"] >= 8.0 and _qstate["n"] >= 20:
                avg_size = _qstate["size_sum"] / float(_qstate["n"])
                avg_enc = _qstate["enc_sum"] / float(_qstate["n"])
                cur = _qstate["tier"]
                if avg_size < budget * 0.55 and avg_enc < ENC_BUDGET_MS * 0.5:
                    i = QUALITY_ORDER.index(cur)
                    if i > 0:
                        _qstate["tier"] = QUALITY_ORDER[i - 1]
                        _log("quality auto: tier %s -> %s (avg %.0fKB / %.0fms)" % (
                            cur, _qstate["tier"], avg_size / 1024.0, avg_enc))
                _qstate.update({"n": 0, "size_sum": 0, "enc_sum": 0.0, "adapt_t": now})
    except Exception as e:
        _log("quality auto adapt error: %r" % (e,))


# =====================================================================================
# 光标叠加（DXGI 桌面复制不含鼠标指针 -> 每帧按 GetCursorInfo/GetIconInfo/GetDIBits 合成）
# =====================================================================================
_cursor_cache = {}                 # hcursor(int) -> {"t","rgba","hx","hy"}；60s 刷新
_cursor_cache_lock = threading.Lock()
_cursor_warned = {"v": False}


def _cursor_info():
    """GetCursorInfo -> (visible, x, y, hcursor_int)；取不到返回 None。
    进程已声明 Per-Monitor-V2 DPI 感知，返回的是物理像素（与虚拟屏 rect 同一坐标系）。"""
    if not IS_WINDOWS:
        return None
    try:
        ci = CURSORINFO()
        ci.cbSize = ctypes.sizeof(CURSORINFO)
        if not _user32.GetCursorInfo(ctypes.byref(ci)):
            return None
        return (bool(int(ci.flags) & CURSOR_SHOWING), int(ci.ptScreenPos.x), int(ci.ptScreenPos.y),
                int(ci.hCursor or 0))
    except Exception as e:
        if not _cursor_warned["v"]:
            _cursor_warned["v"] = True
            _log("GetCursorInfo failed: %r" % (e,))
        return None


def _read_dib(hdc, hbmp, w, h, bits):
    """GetDIBits 读位图（自下而上原始行）为 numpy uint8 数组，形状 (h, 行字节数)；失败 None。"""
    w = int(w)
    h = int(h)
    if w <= 0 or h <= 0:
        return None
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = h              # 正数 = 自下而上 DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = int(bits)
    bmi.bmiHeader.biCompression = 0         # BI_RGB
    row = ((w * int(bits) + 31) // 32) * 4
    buf = ctypes.create_string_buffer(row * h)
    got = _gdi32.GetDIBits(hdc, hbmp, 0, h, buf, ctypes.byref(bmi), 0)   # DIB_RGB_COLORS
    if got != h:
        return None
    import numpy as np
    return np.frombuffer(buf.raw, dtype=np.uint8).reshape(h, row)


def _cursor_bitmap(hcursor):
    """取光标位图为 BGRA ndarray(H,W,4) + 热点 (hx, hy)；失败返回 None。按句柄缓存 60s。"""
    if not IS_WINDOWS or not hcursor:
        return None
    now = time.time()
    with _cursor_cache_lock:
        ent = _cursor_cache.get(hcursor)
        if ent and now - ent["t"] < 60.0:
            return ent["rgba"], ent["hx"], ent["hy"]
    rgba = None
    hx = hy = 0
    hdc = None
    ii = None
    try:
        import numpy as np
        ii = ICONINFO()
        if not _user32.GetIconInfo(wintypes.HANDLE(hcursor), ctypes.byref(ii)):
            return None
        hx, hy = int(ii.xHotspot), int(ii.yHotspot)
        hdc = _user32.GetDC(None)

        def dims(hb):
            if not hb:
                return 0, 0, 0
            bm = BITMAP()
            if _gdi32.GetObjectW(hb, ctypes.sizeof(BITMAP), ctypes.byref(bm)) != ctypes.sizeof(BITMAP):
                return 0, 0, 0
            return int(bm.bmWidth), int(bm.bmHeight), int(bm.bmBitsPixel)

        def mask_bits(hb, mw, mh):
            raw = _read_dib(hdc, hb, mw, mh, 1)
            if raw is None:
                return None
            return np.unpackbits(raw[:, : (mw + 7) // 8], axis=1)[:, :mw][::-1]   # 自上而下

        cw, ch, cbpp = dims(ii.hbmColor)
        mw, mh, _mbpp = dims(ii.hbmMask)
        if cw > 0 and ch > 0 and cbpp >= 32:
            raw = _read_dib(hdc, ii.hbmColor, cw, ch, 32)
            if raw is not None:
                rgba = np.ascontiguousarray(raw.reshape(ch, cw, 4)[::-1])     # BGRA，自上而下
                if int(rgba[..., 3].max()) == 0 and mw > 0 and mh > 0:
                    # 颜色位图没有有效 alpha：回退用 AND 掩码推导透明度
                    andb = mask_bits(ii.hbmMask, mw, mh)
                    if andb is not None:
                        hh = min(ch, andb.shape[0])
                        ww = min(cw, andb.shape[1])
                        a = np.zeros((ch, cw), dtype=np.uint8)
                        a[:hh, :ww] = np.where(andb[:hh, :ww] == 1, 0, 255)
                        rgba[..., 3] = a
        elif mw > 0 and mh > 0:
            # 单色光标：hbmMask = AND 掩码(上半) + XOR 掩码(下半)，高度为实际高度两倍
            bits = mask_bits(ii.hbmMask, mw, mh)
            if bits is not None:
                h2 = mh // 2
                andb = bits[:h2]
                xorb = bits[h2:h2 * 2]
                rgba = np.zeros((h2, mw, 4), dtype=np.uint8)
                opaque = (andb == 0)
                white = opaque & (xorb == 1)
                v = np.where(white, 255, 0).astype(np.uint8)
                rgba[..., 0] = v
                rgba[..., 1] = v
                rgba[..., 2] = v
                rgba[..., 3] = np.where(opaque, 255, 0).astype(np.uint8)
    except Exception as e:
        if not _cursor_warned["v"]:
            _cursor_warned["v"] = True
            _log("cursor bitmap failed: %r" % (e,))
        rgba = None
    finally:
        try:
            if ii is not None:
                if ii.hbmColor:
                    _gdi32.DeleteObject(ii.hbmColor)      # GetIconInfo 返回的是副本，必须自己释放
                if ii.hbmMask:
                    _gdi32.DeleteObject(ii.hbmMask)
        except Exception:
            pass
        try:
            if hdc is not None:
                _user32.ReleaseDC(None, hdc)
        except Exception:
            pass
    if rgba is None:
        return None
    with _cursor_cache_lock:
        if len(_cursor_cache) > 16:
            _cursor_cache.clear()
        _cursor_cache[hcursor] = {"t": now, "rgba": rgba, "hx": hx, "hy": hy}
    return rgba, hx, hy


def _cursor_bitmap_scaled(hcursor, sx, sy):
    """按 (sx, sy) 缩放后的光标 BGRA 与热点；缩放≈1 时直接返回原图。"""
    base = _cursor_bitmap(hcursor)
    if base is None:
        return None
    rgba, hx, hy = base
    if abs(sx - 1.0) < 1e-3 and abs(sy - 1.0) < 1e-3:
        return rgba, hx, hy
    try:
        import cv2
        import numpy as np
        h, w = rgba.shape[:2]
        nw = max(1, int(round(w * sx)))
        nh = max(1, int(round(h * sy)))
        if (nw, nh) == (w, h):
            return rgba, hx, hy
        a = rgba[..., 3].astype(np.float32) / 255.0
        prem = rgba[..., :3].astype(np.float32) * a[..., None]       # 预乘后再缩放，避免边缘发黑
        prem_s = cv2.resize(prem, (nw, nh), interpolation=cv2.INTER_AREA)
        a_s = cv2.resize(a, (nw, nh), interpolation=cv2.INTER_AREA)
        out = np.zeros((nh, nw, 4), dtype=np.uint8)
        nz = a_s > 1e-4
        for c in range(3):
            out[..., c] = np.where(nz, np.clip(prem_s[..., c] / np.maximum(a_s, 1e-4), 0, 255), 0).astype(np.uint8)
        out[..., 3] = np.clip(a_s * 255.0, 0, 255).astype(np.uint8)
        return out, int(round(hx * sx)), int(round(hy * sy))
    except Exception as e:
        if not _cursor_warned["v"]:
            _cursor_warned["v"] = True
            _log("cursor scale failed: %r" % (e,))
        return rgba, int(round(hx * sx)), int(round(hy * sy))


def _overlay_cursor(img, rgba, x, y):
    """把 BGRA 光标按 alpha 合成到 BGR 图像 img（原地）。返回是否真的画了像素。"""
    try:
        import numpy as np
        x = int(x)
        y = int(y)
        ih, iw = img.shape[:2]
        ch, cw = rgba.shape[:2]
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(iw, x + cw)
        y1 = min(ih, y + ch)
        if x1 <= x0 or y1 <= y0:
            return False
        sub = rgba[y0 - y:y1 - y, x0 - x:x1 - x]
        a = sub[..., 3:4].astype(np.uint16)
        if not int(a.max()):
            return False
        dst = img[y0:y1, x0:x1].astype(np.uint16)
        out = (dst * (255 - a) + sub[..., :3].astype(np.uint16) * a + 127) // 255
        img[y0:y1, x0:x1] = out.astype(np.uint8)
        return True
    except Exception as e:
        if not _cursor_warned["v"]:
            _cursor_warned["v"] = True
            _log("cursor overlay failed: %r" % (e,))
        return False


def _cursor_key(cur, rect):
    """光标是否"可见且落在虚拟屏 rect 内"；是则返回 (x, y, hcursor) 作为变化签名，否则 None。"""
    if cur is None or rect is None or not cur[0]:
        return None
    try:
        rx, ry, rw, rh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
    except Exception:
        return None
    px, py = int(cur[1]), int(cur[2])
    if rx <= px < rx + rw and ry <= py < ry + rh:
        return (px, py, int(cur[3]))
    return None


def _draw_cursor(img, cur, rect, src_w, src_h):
    """把光标画进（已缩放的）BGR 帧 img。cur=_cursor_info() 结果；rect=虚拟屏 [x,y,w,h]。
    仅当光标可见且落在虚拟屏 rect 内才画；主屏/不可见不画。返回是否画出像素。"""
    key = _cursor_key(cur, rect)
    if key is None:
        return False
    px, py, hcur = key
    if not hcur:
        return False
    ih, iw = img.shape[:2]
    if src_w <= 0 or src_h <= 0 or iw <= 0 or ih <= 0:
        return False
    sx = iw / float(src_w)
    sy = ih / float(src_h)
    bm = _cursor_bitmap_scaled(hcur, sx, sy)
    if bm is None:
        return False
    rgba, hx, hy = bm
    x = int(round((px - int(rect[0])) * sx)) - int(hx)
    y = int(round((py - int(rect[1])) * sy)) - int(hy)
    return _overlay_cursor(img, rgba, x, y)


def _draw_cursor_restore(img, cur, rect, src_w, src_h):
    """与 _draw_cursor 语义完全相同，但改写 img 之前先保存将被覆盖的矩形，便于调用方事后还原。

    用途（改动 2）：采集循环只做一次全帧拷贝，副本同时充当 last_frame（必须保持"未叠光标"的干净帧）
    与本帧编码输入；编码时原地叠光标，编码后用这里返回的 restore 把矩形还原，
    这样下一帧"光标移动但桌面无新帧"再复用 last_frame 时不会叠出上一帧的光标残影。
    返回 (drawn, restore)；restore 为 (x0, y0, x1, y1, saved_patch) 或 None（未改写任何像素）。"""
    key = _cursor_key(cur, rect)
    if key is None:
        return False, None
    px, py, hcur = key
    if not hcur:
        return False, None
    ih, iw = img.shape[:2]
    if src_w <= 0 or src_h <= 0 or iw <= 0 or ih <= 0:
        return False, None
    sx = iw / float(src_w)
    sy = ih / float(src_h)
    bm = _cursor_bitmap_scaled(hcur, sx, sy)
    if bm is None:
        return False, None
    rgba, hx, hy = bm
    x = int(round((px - int(rect[0])) * sx)) - int(hx)
    y = int(round((py - int(rect[1])) * sy)) - int(hy)
    # 与 _overlay_cursor 内部裁剪口径完全一致：只有这块矩形会被改写
    ch, cw = rgba.shape[:2]
    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(iw, x + cw)
    y1 = min(ih, y + ch)
    if x1 <= x0 or y1 <= y0:
        return False, None                      # 光标完全在画面外：_overlay_cursor 也不会写
    saved = img[y0:y1, x0:x1].copy()
    drawn = _overlay_cursor(img, rgba, x, y)
    return drawn, (x0, y0, x1, y1, saved)


def _restore_cursor_patch(img, restore):
    """把 _draw_cursor_restore 保存的矩形还原回 img（失败只吞异常，不影响出帧）。"""
    if restore is None:
        return
    try:
        x0, y0, x1, y1, saved = restore
        img[y0:y1, x0:x1] = saved
    except Exception:
        pass


# =====================================================================================
# 帧编码（按档位缩放 + 叠加光标）
# =====================================================================================
def _fit_size(w0, h0, tw, th):
    """按目标尺寸等比缩放（不超过目标）；原图更小则不放大。"""
    w0, h0, tw, th = int(w0), int(h0), int(tw), int(th)
    if w0 <= tw and h0 <= th:
        return w0, h0
    s = min(tw / float(w0), th / float(h0))
    return max(16, int(round(w0 * s))), max(16, int(round(h0 * s)))


def _encode_tier(frame, tier, cur=None, rect=None, owned=False, keep_clean=False):
    """按档位编码一帧（含光标叠加）。frame 为 dxcam BGR 帧（默认只读，不得原地修改）。

    owned=True：调用方保证 frame 是它自己的私有副本（不是 dxcam 内部复用缓冲），允许原地叠光标，
        从而不必再拷一次 6.9MB 全帧（改动 2：把采集循环的 last_frame 拷贝与编码前的拷贝合并为一次）。
    keep_clean=True：编码结束后把光标叠过的那块矩形还原，使该副本回到"未叠光标"的干净状态，
        供下一帧"光标移动但桌面无新帧"复用（避免光标残影）。仅在 owned=True 时有意义。
    返回 (jpeg_bytes, w, h, q, cursor_drawn) 或 None。"""
    import cv2
    p = QUALITY_PRESETS[tier]
    h0, w0 = frame.shape[:2]
    tw, th = _fit_size(w0, h0, p["w"], p["h"])
    same = (tw, th) == (int(w0), int(h0))
    # 光标是否可能画：不可见 / 不在虚拟屏 rect 内 -> 不需要可写副本，直接读 frame 编码（零拷贝）
    key = _cursor_key(cur, rect) if cur is not None else None
    may_draw = bool(key) and bool(key[2])
    restore = None
    if same:
        if not may_draw:
            img = frame                # 只读编码：零拷贝，cv2.imencode 不改输入
        elif owned:
            img = frame                # 调用方私有副本：原地叠光标，不再拷一次
        else:
            img = frame.copy()         # 需要可写：绝不污染 dxcam 内部缓冲/缓存帧
    else:
        # 缩放比 >=0.5 用 INTER_LINEAR（实测与 INTER_AREA 体积差 <1.5%，但 CPU 从 51ms 降到 12.5ms/帧）；
        # 更强的缩小（<0.5）仍用 INTER_AREA 防混叠。resize 本身就产出新数组，无需再 copy。
        s = min(tw / float(w0), th / float(h0))
        interp = cv2.INTER_LINEAR if s >= 0.5 else cv2.INTER_AREA
        img = cv2.resize(frame, (tw, th), interpolation=interp)
    drawn = False
    ok = False
    buf = None
    try:
        if may_draw:
            if same and owned and keep_clean:
                drawn, restore = _draw_cursor_restore(img, cur, rect, int(w0), int(h0))
            else:
                drawn = _draw_cursor(img, cur, rect, int(w0), int(h0))
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(p["q"])])
    finally:
        # 无论编码成功与否都要还原：保证私有副本回到"未叠光标"状态，last_frame 可继续复用
        if restore is not None:
            _restore_cursor_patch(img, restore)
    if not ok:
        return None
    return buf.tobytes(), tw, th, int(p["q"]), bool(drawn)


def _encode_for_publish(frame, cur, rect, tier, owned=False, keep_clean=False):
    """按档位编码一帧；单帧超档位体积预算时降一档重编码取较小者（不改变用户选定的 mode）。
    owned/keep_clean 语义同 _encode_tier（见其 docstring）。
    返回 (jpeg, tier, w, h, q, cursor_drawn, enc_ms) 或 None。"""
    t0 = time.perf_counter()
    res = _encode_tier(frame, tier, cur, rect, owned=owned, keep_clean=keep_clean)
    if res is not None and len(res[0]) > QUALITY_PRESETS[tier]["budget"]:
        i = QUALITY_ORDER.index(tier)
        if i + 1 < len(QUALITY_ORDER):
            res2 = _encode_tier(frame, QUALITY_ORDER[i + 1], cur, rect, owned=owned, keep_clean=keep_clean)
            if res2 is not None and len(res2[0]) < len(res[0]):
                res = res2
                tier = QUALITY_ORDER[i + 1]
    enc_ms = (time.perf_counter() - t0) * 1000.0
    if res is None:
        return None
    jpeg, fw, fh, fq, drawn = res
    return jpeg, tier, fw, fh, fq, drawn, enc_ms



def _capture_loop(stop_evt, devname, rect=None):
    """采集/编码线程：viewers==0 时不开相机、不抓帧；有 viewer 才打开相机并按 TARGET_FPS 抓帧。

    内容变化 -> 按清晰度档位缩放 + JPEG(q80/72/60) + 叠加鼠标光标 -> 发布新帧（超档位体积预算时降一档重编码）；
    内容不变 -> 每 KEEPALIVE_DUP(0.10s, ~10fps) 重发上一帧保活；
    光标位置变化 / 刚发生过输入注入 -> 强制发布新帧（不等变化检测，鼠标移动不会卡在保活帧率）：
        桌面无新帧时用上一帧的私有副本 last_frame 补画光标后出帧（不依赖也不修改 dxcam 内部缓冲/缓存）；
    编码跟不上（单帧 > ENC_BUDGET_MS）时 auto 档自动降档而不是掉帧；
    相机打不开/抓帧失败持续 >5s -> 后台拆除（REMOVE + 停心跳 + 记 error），状态真实收敛。
    非 stop 原因退出（异常/致命失败）时，finally 里兜底触发拆除，绝不让 status 假活。
    rect: 虚拟屏在虚拟桌面的 [x, y, w, h]（光标叠加/坐标换算用）；None 时取 _state["rect"]。
    """
    cam = None
    dev_idx = out_idx = -1
    last_small = None
    last_jpeg = None
    last_pub = 0.0
    err_since = 0.0
    open_fail_since = 0.0
    last_open_log = 0.0
    last_sticky = 0.0
    last_cur_key = None            # 上一帧画光标时用的 (x, y, hcursor)；没画为 None
    last_tier = None               # 上一帧实际档位与参数 (tier, w, h, q, drawn)
    last_frame = None              # 最近一帧的私有副本：光标移动但桌面无变化时补画光标强制出帧
    if rect is None:
        try:
            with _st_lock:
                rect = _state["rect"]
        except Exception:
            rect = None
    cv2 = None
    np = None
    # 诊断计数（每 ~5s 在有 viewer 时汇总打印一次，便于核对实际出帧/编码耗时）
    stat = {"t0": 0.0, "ticks": 0, "new": 0, "changed": 0, "forced": 0, "pub": 0,
            "enc_ms": 0.0, "frames": 0, "chg": 0}
    _log("capture thread started (dev=%s rect=%s)" % (devname, rect))
    try:
        while not stop_evt.is_set():
            with _frame_cond:
                viewers = int(_frame["viewers"])
                if viewers <= 0:
                    _frame["capturing"] = False
                    # 没人看时不保留旧帧：避免下一个 viewer 一上来就收到过期画面
                    _frame["jpeg"] = None
                    _frame["seq"] = 0
                    _frame["ts"] = 0.0
            if viewers <= 0:
                if cam is not None:
                    _close_cam(cam)
                    cam = None
                    _log("camera released (no viewers)")
                    with _frame_cond:
                        _frame["jpeg"] = None
                        _frame["seq"] = 0
                        _frame["ts"] = 0.0
                        _frame["events"].clear()
                        _frame_cond.notify_all()
                last_small = None
                last_jpeg = None
                last_pub = 0.0
                last_cur_key = None
                last_tier = None
                last_frame = None
                err_since = 0.0
                open_fail_since = 0.0
                stat.update({"t0": 0.0, "ticks": 0, "new": 0, "changed": 0, "forced": 0, "pub": 0,
                             "enc_ms": 0.0, "frames": 0, "chg": 0})
                with _frame_cond:
                    if int(_frame["viewers"]) <= 0 and not stop_evt.is_set():
                        _frame_cond.wait(0.25)
                continue

            now = time.time()
            if now - last_sticky >= 1.0:
                last_sticky = now
                try:
                    _sticky_check()
                except Exception:
                    pass

            if cam is None:
                cam, dev_idx, out_idx, err = _open_camera(devname)
                if cam is None:
                    now2 = time.time()
                    if open_fail_since == 0.0:
                        open_fail_since = now2
                    if now2 - last_open_log >= 2.0:
                        last_open_log = now2
                        try:
                            in_os = any(str(d.get("name", "")).lower() == devname.lower()
                                        for d in _display_devices())
                        except Exception:
                            in_os = None
                        _log("open camera failed: %s (virtual display present in OS: %s)" % (err, in_os))
                    if now2 - open_fail_since > OPEN_FAIL_LIMIT:
                        _fatal_capture("虚拟屏无法采集（相机打不开），已移除副屏")
                        return
                    stop_evt.wait(0.25)
                    continue
                open_fail_since = 0.0
                err_since = 0.0
                last_small = None
                last_jpeg = None
                last_pub = 0.0
                last_cur_key = None
                last_tier = None
                last_frame = None
                with _frame_cond:
                    _frame["capturing"] = True
                    _frame["cap_start"] = time.time()
                    _frame["events"].clear()
                    _frame["jpeg"] = None
                    _frame["ts"] = 0.0
                stat.update({"t0": time.time(), "ticks": 0, "new": 0, "changed": 0, "forced": 0, "pub": 0,
                             "enc_ms": 0.0, "frames": 0, "chg": 0})
                _log("camera opened: dev=%s device_idx=%d output_idx=%d" % (devname, dev_idx, out_idx))

            tick_start = time.perf_counter()
            frame = None
            grab_ok = False
            try:
                if cv2 is None:
                    import cv2 as _cv2
                    import numpy as _np
                    cv2, np = _cv2, _np
                    try:
                        # 单线程足够满足 25fps（实测 high/mid/low 编码 8.7~12.2ms/帧），
                        # 避免 cv2 内部多线程把多核 CPU 空转打满（INTER_AREA 多线程时 CPU 可达 400%+ 单核）。
                        cv2.setNumThreads(1)
                        _log("cv2 threads -> 1")
                    except Exception as e:
                        _log("cv2.setNumThreads failed: %r" % (e,))
                frame = cam.grab(copy=False, new_frame_only=True)
                grab_ok = True
                err_since = 0.0
            except Exception as e:
                if err_since == 0.0:
                    err_since = time.time()
                    _log("grab error: %r" % (e,))
                if time.time() - err_since > 5.0:
                    _fatal_capture("采集持续失败，已移除副屏")
                    return

            now = time.time()
            published = False
            stat["ticks"] += 1
            cur = _cursor_info()
            cur_key = _cursor_key(cur, rect)
            inject_recent = (now - _input_state["ts"]) <= FORCE_AFTER_INPUT_S
            force = (cur_key != last_cur_key) or inject_recent
            src = None
            src_owned = False               # src 是否为"可安全原地叠光标"的私有副本
            small = None
            if frame is not None and grab_ok:
                stat["new"] += 1
                try:
                    # 唯一一次全帧拷贝：这份私有副本同时充当 last_frame（光标移动但桌面无新帧时补画光标）
                    # 与本帧编码输入。编码时原地叠光标、编码后还原该矩形（keep_clean），
                    # 因此副本始终保持"未叠光标"的干净状态，下一次 force 复用不会叠出残影。
                    # 绝不把 dxcam 的 frame 直接交给编码器原地修改（它的内部缓冲会被下次 grab 覆写）。
                    base = frame.copy()
                    last_frame = base
                    small = np.ascontiguousarray(frame[::CHANGE_STEP, ::CHANGE_STEP])
                    chg_n = 0
                    if last_small is None:
                        changed = True
                    else:
                        # 逐通道取最大值归并：与 max(axis=2) 数学上严格等价（灰度化是加权平均，
                        # 会把"仅单通道变化"稀释到阈值以下而漏检，故不用 cvtColor）。
                        d = cv2.absdiff(small, last_small)
                        m = cv2.max(cv2.max(d[..., 0], d[..., 1]), d[..., 2])
                        chg_n = int(cv2.countNonZero(
                            cv2.threshold(m, CHANGE_DIFF, 255, cv2.THRESH_BINARY)[1]))
                        changed = chg_n >= CHANGE_PIXELS
                    stat["chg"] = max(stat.get("chg", 0), chg_n)
                    if changed or force:
                        src = base
                        src_owned = True
                except Exception as e:
                    if err_since == 0.0:
                        err_since = time.time()
                        _log("frame process error: %r" % (e,))
                    if time.time() - err_since > 5.0:
                        _fatal_capture("采集持续失败，已移除副屏")
                        return
            elif force and last_frame is not None:
                # 桌面无变化（DXGI 无新帧）但光标动了 / 刚注入：用上一帧私有副本补画光标后强制出帧
                # last_frame 始终是"未叠光标"的干净副本（编码后已还原光标矩形），可反复复用不串帧
                src = last_frame
                src_owned = True
                stat["forced"] += 1

            if src is not None:
                try:
                    mode = _quality_mode()
                    tier = _quality_tier()
                    # src_owned=True -> 编码器原地叠光标不再拷一次全帧；keep_clean=True -> 叠完还原，
                    # 保证 last_frame 回到干净状态（改动 2：每帧全帧拷贝从 2 次降为 1 次）
                    r = _encode_for_publish(src, cur, rect, tier, owned=src_owned, keep_clean=src_owned)
                    if r is not None:
                        jpeg, tier, fw, fh, fq, drawn, enc_ms = r
                        stat["enc_ms"] += enc_ms
                        stat["frames"] += 1
                        if small is not None:
                            last_small = small
                            stat["changed"] += 1
                        last_jpeg = jpeg
                        last_cur_key = cur_key
                        last_tier = (tier, fw, fh, fq, drawn)
                        _publish(jpeg, now)
                        _note_frame(now, len(jpeg), fw, fh, fq, drawn)
                        if mode == "auto":
                            _auto_adapt(now, len(jpeg), enc_ms, tier)
                        last_pub = now
                        published = True
                    else:
                        _log("jpeg encode returned False")
                except Exception as e:
                    if err_since == 0.0:
                        err_since = time.time()
                        _log("frame process error: %r" % (e,))
                    if time.time() - err_since > 5.0:
                        _fatal_capture("采集持续失败，已移除副屏")
                        return

            if not published and last_jpeg is not None and (now - last_pub) >= KEEPALIVE_DUP:
                _publish(last_jpeg, now)      # 内容不变：重发上一帧（~10fps 保活）
                _note_bytes(now, len(last_jpeg))
                last_pub = now
                published = True
            if published:
                stat["pub"] += 1

            if stat["t0"] and time.time() - stat["t0"] >= 5.0:
                span = max(0.2, time.time() - stat["t0"])
                _log("cap stat %.1fs: ticks=%d new=%d changed=%d forced=%d chg_px_max=%d pub=%d (%.1f fps) enc_avg=%.0fms size=%sKB tier=%s q=%s cursor=%s" % (
                    span, stat["ticks"], stat["new"], stat["changed"], stat.get("forced", 0),
                    stat.get("chg", 0), stat["pub"],
                    stat["pub"] / span,
                    (stat["enc_ms"] / stat["frames"]) if stat["frames"] else 0.0,
                    (len(last_jpeg) // 1024) if last_jpeg else 0,
                    (last_tier[0] if last_tier else "-"),
                    (last_tier[3] if last_tier else "-"),
                    (last_tier[4] if last_tier else "-")))
                stat.update({"t0": time.time(), "ticks": 0, "new": 0, "changed": 0, "forced": 0, "pub": 0,
                             "enc_ms": 0.0, "frames": 0, "chg": 0})

            elapsed = time.perf_counter() - tick_start
            remain = TARGET_INTERVAL - elapsed
            if remain > 0:
                stop_evt.wait(remain)
    except Exception:
        _log("capture loop crashed:\n" + traceback.format_exc())
    finally:
        _close_cam(cam)
        try:
            _release_factory()
        except Exception:
            pass
        with _frame_cond:
            _frame["capturing"] = False
            _frame["cap_start"] = 0.0
            _frame["seq"] = 0
            _frame["jpeg"] = None
            _frame["ts"] = 0.0
            _frame["events"].clear()
            _frame_cond.notify_all()
        _log("capture thread exit")
        if not stop_evt.is_set():
            # 非 stop/teardown 引起的退出（异常或连续采集失败）：兜底触发拆除，状态收敛不假活
            _spawn_teardown("采集异常退出，已移除副屏", clear_error=False)


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
_awake_state = {"on": False, "err_logged": False}


def _keep_display_awake():
    """副屏激活期间阻止显示器/系统空闲休眠（仅 keepalive 线程调用）。
    SetThreadExecutionState 按线程生效；任何失败只记一次日志，绝不影响主流程。"""
    try:
        rc = _kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_DISPLAY_REQUIRED | ES_SYSTEM_REQUIRED)
        if not rc:
            raise ctypes.WinError(ctypes.get_last_error())
        if not _awake_state["on"]:
            _awake_state["on"] = True
            _log("display keep-awake ON (ES_CONTINUOUS|ES_DISPLAY_REQUIRED|ES_SYSTEM_REQUIRED)")
    except Exception as e:
        if not _awake_state["err_logged"]:
            _awake_state["err_logged"] = True
            _log("display keep-awake unavailable (ignored): %r" % (e,))


def _release_display_awake():
    """还原执行状态为 ES_CONTINUOUS（清除防休眠请求）；失败只记一次日志，不影响主流程。"""
    try:
        rc = _kernel32.SetThreadExecutionState(ES_CONTINUOUS)
        if not rc:
            raise ctypes.WinError(ctypes.get_last_error())
        if _awake_state["on"]:
            _awake_state["on"] = False
            _log("display keep-awake OFF (execution state restored to ES_CONTINUOUS)")
    except Exception as e:
        if not _awake_state["err_logged"]:
            _awake_state["err_logged"] = True
            _log("display keep-awake release failed (ignored): %r" % (e,))


def _heartbeat_loop(h, stop_evt, dev_ref=None):
    """VDD keepalive：每 80ms PING；连续 10 次失败（~1s）→ 自动拆除。同时每秒检查粘键超时；
    若虚拟屏已从 OS 消失（曾出现过、之后连续 3s 枚举不到）→ 自动拆除并记 error，避免 status 假活。
    副屏激活期间持续请求显示器/系统保持唤醒（防止用户显示器超时休眠致副屏黑屏），线程退出时还原。
    dev_ref: 单元素列表 [设备名或 None]，激活成功后由 start 线程写入。"""
    fails = 0
    last_sticky = 0.0
    pings = 0
    last_alive_log = time.time()
    seen = False
    missing = 0
    try:
        while not stop_evt.wait(PING_INTERVAL):
            try:
                _keep_display_awake()
            except Exception:
                pass
            try:
                ok = vdd_ctl.update(h)
            except Exception:
                ok = False
            if ok:
                pings += 1
                if fails:
                    _log("keepalive recovered after %d failure(s)" % fails)
                fails = 0
            else:
                fails += 1
                if fails in (1, 5, 10):
                    _log("keepalive ping failed x%d" % fails)
                if fails >= 10:
                    _log("keepalive failed %d times in a row -> auto teardown" % fails)
                    _spawn_teardown("虚拟显示心跳失败，已移除副屏", clear_error=False)
                    return
            now = time.time()
            if now - last_sticky >= 1.0:
                last_sticky = now
                try:
                    _sticky_check()
                except Exception:
                    pass
                try:
                    devname = dev_ref[0] if dev_ref else None
                except Exception:
                    devname = None
                if devname:
                    try:
                        present = _display_mode(devname) is not None
                    except Exception:
                        present = True
                    if present:
                        seen = True
                        missing = 0
                    elif seen:
                        missing += 1
                        _log("virtual display %s missing in OS (%d/3)" % (devname, missing))
                        if missing >= 3:
                            _spawn_teardown("虚拟屏已从系统消失，已移除副屏", clear_error=False)
                            return
                if now - last_alive_log >= 30.0:
                    last_alive_log = now
                    _log("keepalive alive: pings=%d fails=%d" % (pings, fails))
    finally:
        try:
            _release_display_awake()
        except Exception:
            pass


# =====================================================================================
# 生命周期：start / stop / teardown
# =====================================================================================
def _signal_disconnect():
    """立即让所有进行中的 /screen.mjpg viewer 退出循环（读端随之 EOF）。"""
    with _frame_cond:
        _frame["stream_gen"] += 1
        _frame_cond.notify_all()


def _spawn_teardown(error_msg, clear_error):
    """后台拆除（非阻塞）；重复调用只会有一次生效。"""
    global _teardown_pending
    with _st_lock:
        if _teardown_pending:
            return False
        _teardown_pending = True
    try:
        t = threading.Thread(target=_teardown_task, args=(error_msg, clear_error),
                             name="screen-teardown", daemon=True)
        t.start()
    except Exception:
        with _st_lock:
            _teardown_pending = False
        raise
    return True


def _teardown_task(error_msg, clear_error):
    global _teardown_pending
    try:
        _signal_disconnect()
        with _life_lock:
            _stop_locked(error=error_msg, clear_error=clear_error)
    except Exception:
        _log("teardown task error:\n" + traceback.format_exc())
    finally:
        with _st_lock:
            _teardown_pending = False


def _wait_teardown(timeout=12.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with _st_lock:
            if not _teardown_pending:
                return
        time.sleep(0.02)


def _stop_locked(error=None, clear_error=True):
    """停止采集/流、释放按键、REMOVE 本服务添加的虚拟屏、停心跳、关句柄。调用方须持有 _life_lock。"""
    global _handle, _indices, _hb_stop, _hb_thread, _cap_stop, _cap_thread, _inj_retire
    with _st_lock:
        was_active = bool(_state["active"]) or (_handle is not None)
        _state["active"] = False
    # 1) 断开 viewer + 通知采集线程退出
    _signal_disconnect()
    cap_stop = _cap_stop
    if cap_stop is not None:
        cap_stop.set()
    with _frame_cond:
        _frame_cond.notify_all()
    ct = _cap_thread
    cap_alive = False
    if ct is not None and ct.is_alive() and ct is not threading.current_thread():
        ct.join(timeout=3.0)
        if ct.is_alive():
            cap_alive = True
    if cap_alive:
        # 改动 3：join 超时说明采集线程未收敛，它仍持有 dxcam 相机与 _frame 引用。
        # 绝不能在这里置 None —— 那会掩盖资源泄漏，并让下一次 start 起的新采集线程与它
        # 并发写 _frame、抢相机。保留引用 + 明确告警，让调用方（start/stop）知道线程未死。
        # kind= 区分"仍在循环里等唤醒（可再等/强杀）"与"卡在外部调用完全无响应（必须拒绝）"。
        _log("warning: capture thread still alive after 3s join; keeping _cap_thread reference "
             "(thread still holds camera/_frame; a new session must not start until it exits); kind=%s"
             % _classify_stuck_capture(ct))
    else:
        _cap_thread = None
        _cap_stop = None
    # 2) 强制释放可能按下的鼠标键（只入队 up 事件，非阻塞；SendInput 卡死也不影响拆除）
    try:
        _release_all_pressed("teardown")
    except Exception as e:
        _log("release pressed error: %r" % (e,))
    try:
        with _input_lock:
            _inj_retire = True            # 让注入 worker 把队列（含上面的 up）排空后自行退出，不留常驻线程
        try:
            _inj_queue.put_nowait((None, None))   # 退役哨兵：唤醒正在等队列的 worker 立即检查
        except queue.Full:
            pass                          # 队列满说明仍有活要干，worker 排空后自己会检查 _inj_retire
    except Exception:
        pass
    # 3) REMOVE 本服务添加的虚拟屏（心跳仍在跑，避免驱动看门狗干扰）
    #    先清掉心跳线程复查用的设备名：接下来虚拟屏消失是本次主动 REMOVE 的预期结果，不必报 missing
    try:
        _hb_dev[0] = None
    except Exception:
        pass
    h = _handle
    pending_idx = list(_indices)
    temp_h = None
    if pending_idx and h is None:
        # 残留自愈：句柄已关但仍有本服务 ADD 过、未确认 REMOVE 的索引（如上次拆除被打断）。
        # 临时打开设备把残留虚拟屏 REMOVE 掉，避免 active=false 却多一块屏。
        try:
            temp_h = vdd_ctl.open_device()
        except Exception as e:
            _log("stale index cleanup open_device failed: %r" % (e,))
        if temp_h is not None:
            h = temp_h
            _log("cleaning up %d stale virtual display index(es): %s" % (len(pending_idx), pending_idx))
    removed_any = False
    still_left = []
    for idx in pending_idx:
        ok = False
        if h is not None:
            try:
                ok = vdd_ctl.remove_display(h, idx)
            except Exception as e:
                _log("remove(%s) exception: %r" % (idx, e))
        removed_any = removed_any or bool(ok)
        if not ok:
            still_left.append(idx)
        _log("REMOVE display index=%s -> %s" % (idx, ok))
    _indices = still_left                     # 仅保留未确认移除的索引，下次 stop/start 重试
    if temp_h is not None:
        try:
            vdd_ctl.close_device(temp_h)
        except Exception:
            pass
    if removed_any:
        # REMOVE 后 OS 的 PnP 拆除是异步的：等虚拟屏从枚举里消失再返回，
        # 保证 stop 返回时已是单输出，且紧接着的 start 能取到干净基线。
        ms = _wait_parsec_gone(1.5)
        _log("virtual display gone from OS: %s" % (("%.0f ms" % ms) if ms is not None else "TIMEOUT 1.5s"))
    # 4) 停心跳
    hb_stop = _hb_stop
    hb_thread = _hb_thread
    if hb_stop is not None:
        hb_stop.set()
    _hb_stop = None
    _hb_thread = None
    if hb_thread is not None and hb_thread.is_alive() and hb_thread is not threading.current_thread():
        hb_thread.join(timeout=1.5)
        if hb_thread.is_alive():
            _log("warning: heartbeat thread still alive after 1.5s join")
    # 4b) 还原执行状态：清除副屏激活期间的显示/系统常亮请求（心跳线程退出时已还原一次，这里兜底）
    try:
        _release_display_awake()
    except Exception:
        pass
    # 5) 关闭驱动句柄（只关 _handle 本身；临时句柄 temp_h 已在上面单独关闭，避免二次 CloseHandle）
    if _handle is not None:
        try:
            vdd_ctl.close_device(_handle)
        except Exception:
            pass
        _handle = None
    # 6) 清帧缓冲与状态
    with _frame_cond:
        _frame["seq"] = 0
        _frame["jpeg"] = None
        _frame["ts"] = 0.0
        _frame["events"].clear()
        _frame["capturing"] = False
        _frame["cap_start"] = 0.0
        _frame_cond.notify_all()
    try:
        _reset_quality_stats()          # 清"最近一帧"参数与 kbps 窗口，避免 status 假报旧帧信息
    except Exception:
        pass
    with _st_lock:
        _state.update({"active": False, "width": 0, "height": 0, "hz": 0, "mode": None,
                       "rect": None, "position_ok": None, "fallback": False})
        if error is not None:
            _state["error"] = error
        elif clear_error:
            _state["error"] = None
    if was_active:
        _log("stopped (%s)" % (error or "ok"))


def _activate_and_configure(base):
    """SDC 扩屏 + 仅对虚拟屏设模式/位置（1920x1200@60 → 2560x1600@60 → 1920x1080@60）+ 主屏保护校验。

    返回 (info_dict, error_msg)；成功时 info = {devname,x,y,w,h,hz}，失败时 info None。
    """
    virt = _activate_virtual_display(base)
    if virt is None:
        cur = _snapshot()
        if not _primary_same(base, cur):
            return None, "虚拟屏已回滚：主屏状态发生变化"
        return None, "虚拟屏已回滚：无法将虚拟屏扩展到桌面"
    _log("virtual display activated: %s" % virt)
    modes = _list_modes(virt)
    _log("virtual display modes: %d (has 1920x1200@60=%s, 2560x1600@60=%s, 1920x1080@60=%s)" % (
        len(modes), (1920, 1200, 60) in modes, (2560, 1600, 60) in modes, (1920, 1080, 60) in modes))
    pr = base["primary_rect"]
    tx, ty = int(pr[2]), int(pr[1])        # 主屏右侧、与主屏顶对齐
    for (w, h) in MODE_CANDIDATES:
        hz = _pick_hz(modes, w, h, PREFERRED_HZ)
        if hz is None:
            _log("candidate %dx%d not advertised by VDD, skip" % (w, h))
            continue
        # 仅对虚拟屏调用 ChangeDisplaySettingsEx（flags=0，动态生效不写注册表）
        rc = _change_display_mode(virt, w, h, hz, tx, ty)
        _log("ChangeDisplaySettingsEx(%s, %dx%d@%d at %d,%d) -> %d" % (virt, w, h, hz, tx, ty, rc))
        if rc != 0:
            continue
        info = _wait_settled(base, virt, w, h, tx, ty)
        if info is not None:
            return info, None
        cur = _snapshot()
        if not _primary_same(base, cur):
            return None, "虚拟屏已回滚：主屏状态发生变化"
    return None, "虚拟屏已回滚：虚拟屏模式/位置设置失败"


def _start_fallback_locked():
    """仅调试：NEXUS_SCREEN_FALLBACK=1 且无驱动时，采集主屏（status.fallback=true）。"""
    base = _snapshot()
    if not base["primary_rect"] or not base["primary_mode"]:
        with _st_lock:
            _state["error"] = "虚拟显示驱动未安装"
        return False
    l, t, r, b = base["primary_rect"]
    m = base["primary_mode"]
    info = {"devname": base["primary_dev"], "x": l, "y": t, "w": r - l, "h": b - t, "hz": m["hz"] or 60}
    _log("WARNING NEXUS_SCREEN_FALLBACK=1: no driver, capturing PRIMARY display %s (%dx%d)" % (
        info["devname"], info["w"], info["h"]))
    return _begin_session(info, fallback=True)


def _begin_session(info, fallback=False):
    """启动采集线程并发布 active 状态（调用方持有 _life_lock）。

    顺序很关键：先创建并 start 采集线程，最后才在 _st_lock 内发布 active=True。
    反之（先置 active=True 再 start）会留下一个窗口：并发的 /api/screen/status 调
    _reap_dead_capture 看到 active=True 而 _cap_thread 尚未 start（is_alive()==False），
    误判“采集线程异常退出”并触发 teardown，把刚启动的会话拆掉（实测 21:27:45 首次 start 被拆）。
    """
    global _cap_stop, _cap_thread
    with _frame_cond:
        _frame["stream_gen"] += 1
        _frame["seq"] = 0
        _frame["jpeg"] = None
        _frame["events"].clear()
        _frame["capturing"] = False
        _frame["cap_start"] = 0.0
        _frame_cond.notify_all()
    _cap_stop = threading.Event()
    ct = threading.Thread(target=_capture_loop,
                          args=(_cap_stop, info["devname"],
                                [int(info["x"]), int(info["y"]), int(info["w"]), int(info["h"])]),
                          name="screen-cap", daemon=True)
    _cap_thread = ct
    ct.start()
    with _st_lock:
        _state.update({
            "active": True, "error": None,
            "width": int(info["w"]), "height": int(info["h"]), "hz": int(info["hz"]),
            "mode": "%dx%d@%d" % (info["w"], info["h"], info["hz"]),
            "rect": [int(info["x"]), int(info["y"]), int(info["w"]), int(info["h"])],
            "position_ok": True, "fallback": bool(fallback),
        })
    _log("started: mode=%dx%d@%d rect=%s dev=%s fallback=%s" % (
        info["w"], info["h"], info["hz"], [info["x"], info["y"], info["w"], info["h"]],
        info["devname"], fallback))
    return True


def _start_locked():
    """调用方持有 _life_lock。成功返回 True；失败在 _state['error'] 写明原因。"""
    global _handle, _indices, _hb_stop, _hb_thread, _hb_dev
    _ensure_dpi_aware()
    with _st_lock:
        _state["error"] = None
    if not _platform_supported():
        with _st_lock:
            _state["error"] = "当前系统不支持虚拟显示器"
        return False
    h = None
    try:
        h = vdd_ctl.open_device()
    except Exception as e:
        _log("open_device error: %r" % (e,))
    if h is None:
        if _fallback_enabled():
            return _start_fallback_locked()
        with _st_lock:
            _state["error"] = "虚拟显示驱动未安装"
        _log("start refused: driver not installed")
        return False
    _handle = h
    _indices = []
    try:
        ver = vdd_ctl.get_version(h)
        _log("driver opened (version raw=%s)" % (ver,))
    except Exception:
        pass

    # ---- 基线快照（主屏保护）----
    _ensure_dpi_aware()
    base = _snapshot()
    if base["parsec_active"]:
        # 防御：上一次 REMOVE 后 OS 拆除虚拟屏是异步的，基线里若还带着旧虚拟屏，
        # 后续 _verify_state/_find_new_virtual_device 会把新屏误判。等它消失（最多 2s）后重取基线。
        _log("baseline sees lingering parsec display(s) %s -> wait for OS removal" % base["parsec_active"])
        t0 = time.time()
        while time.time() - t0 < 2.0:
            time.sleep(0.05)
            base = _snapshot()
            if not base["parsec_active"]:
                break
        _log("baseline re-taken after %.0f ms: monitors=%s parsec_active=%s" % (
            (time.time() - t0) * 1000.0, base["monitors"], base["parsec_active"]))
    if not base["primary_rect"] or not base["primary_dev"]:
        _stop_locked(error="虚拟屏启动失败：未找到主屏", clear_error=False)
        return False
    _log("baseline: primary=%s rect=%s mode=%s monitors=%s parsec_active=%s" % (
        base["primary_dev"], base["primary_rect"], base["primary_mode"], base["monitors"],
        base["parsec_active"]))

    # ---- 心跳线程先起（ADD 后需 <100ms 续命）；_hb_dev 在激活成功后填入设备名 ----
    _hb_dev = [None]
    _hb_stop = threading.Event()
    _hb_thread = threading.Thread(target=_heartbeat_loop, args=(h, _hb_stop, _hb_dev),
                                  name="screen-hb", daemon=True)
    _hb_thread.start()

    # ---- ADD 一块虚拟屏 ----
    idx = None
    t_add = time.time()
    try:
        idx = vdd_ctl.add_display(h)
    except Exception as e:
        _log("add_display exception: %r" % (e,))
    if idx is None:
        _log("ADD failed (%.0f ms)" % ((time.time() - t_add) * 1000.0))
        _stop_locked(error="虚拟显示器添加失败", clear_error=False)
        return False
    _indices.append(idx)
    _log("ADD ok: index=%d (%.0f ms)" % (idx, (time.time() - t_add) * 1000.0))

    # ---- 激活 + 设模式 + 校验（仅虚拟屏）----
    info, err = _activate_and_configure(base)
    if info is None:
        _log("configure failed: %s -> rollback" % err)
        _stop_locked(error=err or "虚拟屏已回滚", clear_error=False)
        return False

    # ---- 最终复核：主屏未变、虚拟屏在右侧 ----
    cur = _snapshot()
    ok, why = _verify_state(base, cur, info["devname"], info["w"], info["h"], info["x"], info["y"])
    if not ok:
        _log("final verify failed: %s -> rollback" % why)
        _stop_locked(error="虚拟屏已回滚：主屏状态发生变化", clear_error=False)
        return False
    _hb_dev[0] = info["devname"]            # 心跳线程开始复查虚拟屏在 OS 中是否仍存在
    return _begin_session(info, fallback=False)


def _classify_stuck_capture(ct):
    """只读诊断：区分 join 超时后的两种失败，便于不同处置。

    - "signalled-waiting"：线程已收到停止信号，只是还阻塞在 Event.wait / Condition.wait 上
      （循环还在、没退出）——属于"仍在运行但已收到信号"，可以再等一轮或强杀。
    - "unresponsive-external"：线程卡在 dxcam grab / ctypes 等外部或原生调用里，
      停止信号对它无效——属于"完全无响应"，必须拒绝启动。
    - "unknown"：取不到线程栈（线程刚退出 / 非 CPython 实现）——按最坏情况处理。

    仅用于日志，不参与任何判定；任何异常都吞掉，绝不影响回收/启动流程。"""
    try:
        import sys as _sys
        fr = _sys._current_frames().get(getattr(ct, "ident", None))
        if fr is None:
            return "unknown(no-frame)"
        names = []
        f = fr
        depth = 0
        while f is not None and depth < 16:
            names.append(f.f_code.co_name)
            f = f.f_back
            depth += 1
        top = names[0] if names else "?"
        in_loop = "_capture_loop" in names
        if in_loop and ("wait" in names[:3] or top in ("wait", "acquire")):
            return "signalled-waiting(top=%s,in_capture_loop=True)" % top
        if any(n in ("grab", "_grab", "process", "_process_staging_frame",
                     "_call_function", "_process_staging_frame_into") for n in names):
            return "unresponsive-external(top=%s)" % top
        return "unknown(top=%s,in_capture_loop=%s)" % (top, in_loop)
    except Exception:
        return "unknown(classify-error)"


def _reap_stale_capture(timeout=3.0):
    """给"上次拆除时 join 超时仍存活"的采集线程第二次回收机会。

    改动 3 配套：_stop_locked 超时会保留 _cap_thread 引用。若此时直接拒绝 start，
    那些"只是退出慢了一点点"的线程会让用户看到"副屏启动失败"，而实际再等几百毫秒就能成功。
    故这里重发停止信号 + 唤醒条件变量 + 再 join 一次；只有仍未收敛才返回 False 让调用方拒绝。
    返回 True 表示旧线程已退出且引用已清（可安全起新会话）。"""
    global _cap_stop, _cap_thread
    ct = _cap_thread
    if ct is None or not ct.is_alive():
        _cap_thread = None
        _cap_stop = None
        return True
    if ct is threading.current_thread():
        return False                      # 自己就是采集线程：不能 join 自己，交给调用方拒绝
    stop_evt = _cap_stop
    if stop_evt is not None:
        stop_evt.set()                    # 幂等：_stop_locked 已 set 过，这里再保险一次
    with _frame_cond:
        _frame_cond.notify_all()          # 采集线程可能正阻塞在 _frame_cond.wait / stop_evt.wait
    _log("reaping stale capture thread (name=%s): re-signalled stop, joining up to %.1fs"
         % (ct.name, timeout))
    ct.join(timeout=timeout)
    if ct.is_alive():
        # 区分两种失败：仍在循环里等唤醒（可再等/强杀） vs 卡在外部调用完全无响应（必须拒绝）
        _log("warning: stale capture thread still alive after extra %.1fs join; kind=%s; "
             "start will be refused to avoid concurrent camera/_frame access"
             % (timeout, _classify_stuck_capture(ct)))
        return False
    _log("stale capture thread reaped (exited on second join)")
    _cap_thread = None
    _cap_stop = None
    return True


def start():
    """/api/screen/start 实现：幂等。已 active 则直接返回。"""
    _ensure_dpi_aware()
    _wait_teardown()
    with _life_lock:
        if _is_active() and _cap_thread is not None and _cap_thread.is_alive():
            return True
        # 清理任何残留（上次失败/半启动状态）
        if _handle is not None or _indices or _hb_thread is not None or _cap_thread is not None:
            _stop_locked(error=None, clear_error=True)
        # 改动 3 配套：上次拆除时采集线程 join 超时仍存活 -> _stop_locked 保留了它的引用。
        # 先再给一次回收机会（重发停止信号 + 再 join），只有回收失败才拒绝启动；
        # 绝不直接起一个新采集线程（会与旧线程并发写 _frame、抢同一台 dxcam 相机）。
        if _cap_thread is not None and not _reap_stale_capture():
            _log("start refused: previous capture thread still alive (name=%s) even after reaping attempt; "
                 "not starting a new session to avoid concurrent camera/_frame access"
                 % _cap_thread.name)
            with _st_lock:
                _state["error"] = "上一次采集线程未退出，暂不能启动副屏"
            return False
        try:
            return _start_locked()
        except Exception:
            _log("start crashed:\n" + traceback.format_exc())
            try:
                _stop_locked(error="虚拟屏启动异常", clear_error=False)
            except Exception:
                pass
            return False


def stop():
    """/api/screen/stop 实现：同步、幂等。只 REMOVE 本服务自己 ADD 的虚拟屏。"""
    _wait_teardown()
    with _life_lock:
        try:
            _stop_locked(error=None, clear_error=True)
        except Exception:
            _log("stop error:\n" + traceback.format_exc())
    return True


def on_device(connected):
    """monitor_service 回调。断开时非阻塞：立即断开 mjpeg、后台线程完成 REMOVE/停心跳/关句柄。"""
    try:
        if connected:
            return
        _signal_disconnect()
        with _st_lock:
            busy = bool(_state["active"]) or _handle is not None or _hb_thread is not None or _cap_thread is not None
        if busy:
            _log("device disconnected -> teardown")
            _spawn_teardown(None, clear_error=True)
    except Exception as e:
        _log("on_device error: %r" % (e,))


def _atexit_handler():
    try:
        if _handle is not None or _indices or _state.get("active"):
            _signal_disconnect()
            _stop_locked(error=None, clear_error=True)
    except Exception:
        pass


atexit.register(_atexit_handler)


# =====================================================================================
# HTTP 处理
# =====================================================================================
def _send_json(h, code, obj):
    try:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        h._send(int(code), body, "application/json; charset=utf-8")
    except Exception:
        pass


def _peer_closed(sock):
    """非阻塞探测对端是否已关闭：select 可读且 MSG_PEEK 返回 b''（收到 FIN）。不消费数据。"""
    try:
        r, _, _ = select.select([sock], [], [], 0)
        if not r:
            return False
        try:
            d = sock.recv(1, socket.MSG_PEEK)
        except (BlockingIOError, InterruptedError, socket.timeout):
            return False
        return d == b""
    except (OSError, ValueError):
        return True


def _serve_mjpeg(h):
    """/screen.mjpg：multipart/x-mixed-replace 推流。全程 try/except/finally 兜底，绝不向外抛。

    viewers 计数在 finally 里只减一次；等待新帧期间每 0.25s 用 select+MSG_PEEK 探测对端关闭，
    客户端断开后 ~0.25s 内退出并归还名额；不推超过 FRAME_STALE_AGE 的旧帧。
    """
    registered = False
    gen = 0
    try:
        if not _is_active():
            try:
                start()
            except Exception as e:
                _log("mjpeg implicit start error: %r" % (e,))
        st = _status_view()
        if not st["active"]:
            _send_json(h, 503, {"ok": False, "error": st.get("error") or "副屏未就绪"})
            return
        with _frame_cond:
            cur_viewers = int(_frame["viewers"])
            if cur_viewers < MAX_VIEWERS:
                _frame["viewers"] = cur_viewers + 1
                registered = True
                gen = _frame["stream_gen"]
                _frame_cond.notify_all()          # 唤醒采集线程 / 通知有新 viewer
        if not registered:
            _send_json(h, 503, {"ok": False, "error": "viewer limit reached",
                                "viewers": cur_viewers, "max_viewers": MAX_VIEWERS})
            return
        _log("mjpeg viewer +1 (viewers=%d)" % (cur_viewers + 1))
        h.send_response(200)
        h.send_header("Content-Type", "multipart/x-mixed-replace; boundary=nexusframe")
        h.send_header("Cache-Control", "no-store, max-age=0")
        h.send_header("Pragma", "no-cache")
        h.send_header("Connection", "close")
        h.end_headers()
        h.close_connection = True
        try:
            h.connection.settimeout(2.0)      # 写超时 2s：慢客户端不永久占线程
        except Exception:
            pass
        last_seq = -1
        while True:
            with _frame_cond:
                if _frame["stream_gen"] != gen or not _is_active():
                    break
                seq = _frame["seq"]
                data = _frame["jpeg"]
                ts = float(_frame["ts"] or 0.0)
                if seq == last_seq or data is None or (time.time() - ts) > FRAME_STALE_AGE:
                    _frame_cond.wait(0.25)    # 分片等待：既能被新帧立即唤醒，也能及时探测断连
                    seq = None
            if seq is None:
                if _peer_closed(h.connection):
                    _log("mjpeg viewer closed by peer (detected while waiting)")
                    break
                continue
            last_seq = seq
            head = ("--nexusframe\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
                    % len(data)).encode("ascii")
            # 改动 4：分次写出，不再把 400KB+ 的 JPEG 与头尾拼成一个新 bytes
            # （原先每帧一次 400KB 分配 + memcpy，22fps 下约 14MB/s 垃圾）。
            # 写出的字节序列与原先完全一致：boundary 头 + JPEG + CRLF，平板端解析不受影响。
            h.wfile.write(head)
            h.wfile.write(data)
            h.wfile.write(b"\r\n")
            h.wfile.flush()
            if _peer_closed(h.connection):
                _log("mjpeg viewer closed by peer (detected after write)")
                break
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError,
            socket.timeout):
        pass                                   # 客户端断开：正常退出
    except OSError as e:
        _log("mjpeg write/connection closed: %r" % (e,))
    except Exception:
        _log("mjpeg handler error: " + traceback.format_exc().strip().replace("\n", " | "))
    finally:
        if registered:
            with _frame_cond:
                _frame["viewers"] = max(0, int(_frame["viewers"]) - 1)
                left = int(_frame["viewers"])
                _frame_cond.notify_all()
            _log("mjpeg viewer -1 (viewers=%d)" % left)
        try:
            h.close_connection = True
        except Exception:
            pass


def _handle_input(h, body):
    """/api/input 处理：返回码表见 SPEC §4.4。任何分支不抛 500。"""
    # 1) body 超限 -> 413
    cl_raw = h.headers.get("Content-Length")
    if cl_raw is not None:
        try:
            cl = int(str(cl_raw).strip())
        except Exception:
            cl = -1
        if cl < 0 or cl > MAX_BODY:
            h.close_connection = True
            _send_json(h, 413, {"ok": False, "error": "body too large"})
            return
    if len(body) > MAX_BODY:
        h.close_connection = True
        _send_json(h, 413, {"ok": False, "error": "body too large"})
        return
    # 2) 未就绪 -> 409（先于 JSON 解析）
    if not _is_active():
        _send_json(h, 409, {"ok": False, "error": "副屏未就绪"})
        return
    # 3) JSON
    try:
        d = json.loads(body.decode("utf-8"))
    except Exception:
        _send_json(h, 400, {"ok": False, "error": "bad json"})
        return
    if not isinstance(d, dict):
        _send_json(h, 400, {"ok": False, "error": "bad json"})
        return
    # 4) t 白名单
    t = d.get("t")
    if not isinstance(t, str) or t not in INPUT_TYPES:
        _send_json(h, 400, {"ok": False, "error": "unknown input type"})
        return
    # 5) 字段校验
    x = d.get("x")
    y = d.get("y")
    if not _is_finite_number(x):
        _send_json(h, 400, {"ok": False, "error": "invalid x"})
        return
    if not _is_finite_number(y):
        _send_json(h, 400, {"ok": False, "error": "invalid y"})
        return
    btn = d.get("button", "left")
    if not isinstance(btn, str) or btn not in ("left", "right"):
        _send_json(h, 400, {"ok": False, "error": "invalid button"})
        return
    dy = 0
    if t == "wheel":
        dy_raw = d.get("dy")
        if not isinstance(dy_raw, int) or isinstance(dy_raw, bool):
            _send_json(h, 400, {"ok": False, "error": "invalid dy"})
            return
        dy = max(-1200, min(1200, int(dy_raw)))
    fx = max(0.0, min(1.0, float(x)))
    fy = max(0.0, min(1.0, float(y)))

    # 限流计数用小临界区；_inject 不持 _input_lock（SendInput 在独立 worker 里，最多等 INJECT_TIMEOUT）
    now = time.time()
    n_drop = 0
    with _input_lock:
        _input_state["ts"] = now
        rate = _input_state["rate"]
        while rate and now - rate[0] > 1.0:
            rate.popleft()
        if len(rate) >= RATE_LIMIT_PER_SEC:
            _input_state["dropped"] += 1
            n_drop = _input_state["dropped"]
        else:
            rate.append(now)
    if n_drop:
        if n_drop == 1 or n_drop % 500 == 0:
            _log("input rate limit: dropped %d event(s)" % n_drop)
        _send_json(h, 200, {"ok": True})
        return
    with _st_lock:
        active = bool(_state["active"])
        rect = _state["rect"]
    if not active or not rect:
        _send_json(h, 409, {"ok": False, "error": "副屏未就绪"})
        return
    try:
        ok, err = _inject(t, fx, fy, btn, dy, rect)
    except Exception as e:
        _log("input inject exception: %r" % (e,))
        ok, err = False, "input inject failed"
    if ok:
        _send_json(h, 200, {"ok": True})
    else:
        _send_json(h, 200, {"ok": False, "error": err or "input inject failed"})


def _handle_quality(h, body):
    """POST /api/screen/quality {"mode":"auto|high|mid|low"}：非法值 400；不要求 active。
    413（body 超限）/ 400（坏 JSON / 非法 mode）/ 200（成功，返回当前档位视图）。任何分支不抛 500。"""
    try:
        cl_raw = h.headers.get("Content-Length")
        if cl_raw is not None:
            try:
                cl = int(str(cl_raw).strip())
            except Exception:
                cl = -1
            if cl < 0 or cl > MAX_BODY:
                h.close_connection = True
                _send_json(h, 413, {"ok": False, "error": "body too large"})
                return
        if len(body) > MAX_BODY:
            h.close_connection = True
            _send_json(h, 413, {"ok": False, "error": "body too large"})
            return
        try:
            d = json.loads(body.decode("utf-8"))
        except Exception:
            _send_json(h, 400, {"ok": False, "error": "bad json"})
            return
        if not isinstance(d, dict):
            _send_json(h, 400, {"ok": False, "error": "bad json"})
            return
        if not _set_quality_mode(d.get("mode")):
            _send_json(h, 400, {"ok": False, "error": "invalid mode", "available": list(QUALITY_MODES)})
            return
        v = _quality_view()
        v["ok"] = True
        _send_json(h, 200, v)
    except Exception as e:
        _log("quality handler error: %r" % (e,))
        try:
            _send_json(h, 200, {"ok": False, "error": "internal error"})
        except Exception:
            pass


def handle_get(h, path, qs):
    """pc_ext.handle_get 入口。qs 为 parse_qs 后的 dict（本模块不用）。"""
    try:
        if path == "/api/screen/status":
            try:
                d = _status_view()
            except Exception as e:
                _log("status error: %r" % (e,))
                d = _internal_error_view()
            _send_json(h, 200, d)
            return True
        if path == "/api/screen/quality":
            try:
                d = _quality_view()
            except Exception as e:
                _log("quality error: %r" % (e,))
                d = {"ok": False, "error": "internal error"}
            _send_json(h, 200, d)
            return True
        if path == "/screen.mjpg":
            try:
                _serve_mjpeg(h)
            except Exception:
                pass
            return True
        if path in ("/api/screen/start", "/api/screen/stop", "/api/input"):
            _send_json(h, 405, {"ok": False, "error": "method not allowed"})
            return True
        return False
    except Exception as e:
        _log("handle_get %s error: %r" % (path, e))
        return False


def handle_post(h, path, qs, body):
    """pc_ext.handle_post 入口。"""
    try:
        if path == "/api/screen/start":
            try:
                start()
            except Exception as e:
                _log("start request error: %r" % (e,))
            try:
                d = _status_view()
            except Exception:
                d = _internal_error_view()
            d["ok"] = bool(d.get("active"))       # start 的 ok = 已就绪
            _send_json(h, 200, d)
            return True
        if path == "/api/screen/stop":
            try:
                stop()
            except Exception as e:
                _log("stop request error: %r" % (e,))
            try:
                d = _status_view()
            except Exception:
                d = _internal_error_view()
            d["ok"] = True                         # stop 操作成功；active 如实为 false
            _send_json(h, 200, d)
            return True
        if path == "/api/input":
            try:
                _handle_input(h, body or b"")
            except Exception:
                _log("input handler error: " + traceback.format_exc().strip().replace("\n", " | "))
                try:
                    _send_json(h, 200, {"ok": False, "error": "internal error"})
                except Exception:
                    pass
            return True
        if path == "/api/screen/quality":
            try:
                _handle_quality(h, body or b"")
            except Exception:
                _log("quality handler error: " + traceback.format_exc().strip().replace("\n", " | "))
                try:
                    _send_json(h, 200, {"ok": False, "error": "internal error"})
                except Exception:
                    pass
            return True
        if path == "/screen.mjpg":
            _send_json(h, 405, {"ok": False, "error": "method not allowed"})
            return True
        return False
    except Exception as e:
        _log("handle_post %s error: %r" % (path, e))
        return False
