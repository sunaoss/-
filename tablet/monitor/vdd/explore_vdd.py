# -*- coding: utf-8 -*-
"""探查脚本：ADD 虚拟屏前后枚举显示设备/模式/显示器矩形/dxcam 输出。用完自动 REMOVE。"""
import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import vdd_ctl  # noqa: E402

u = ctypes.WinDLL("user32", use_last_error=True)


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
                ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
                ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]


class DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
        ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD), ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD), ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long),
        ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
        ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD), ("dmPelsWidth", wintypes.DWORD),
        ("dmPelsHeight", wintypes.DWORD), ("dmDisplayFlags", wintypes.DWORD),
        ("dmDisplayFrequency", wintypes.DWORD), ("dmICMMethod", wintypes.DWORD),
        ("dmICMIntent", wintypes.DWORD), ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
        ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD), ("dmPanningWidth", wintypes.DWORD),
        ("dmPanningHeight", wintypes.DWORD)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]


u.EnumDisplayDevicesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DISPLAY_DEVICEW), wintypes.DWORD]
u.EnumDisplayDevicesW.restype = wintypes.BOOL
u.EnumDisplaySettingsExW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DEVMODEW), wintypes.DWORD]
u.EnumDisplaySettingsExW.restype = wintypes.BOOL
u.GetSystemMetrics.argtypes = [ctypes.c_int]
u.GetSystemMetrics.restype = ctypes.c_int
u.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
u.GetMonitorInfoW.restype = wintypes.BOOL
MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(RECT), wintypes.LPARAM)
u.EnumDisplayMonitors.argtypes = [wintypes.HANDLE, ctypes.c_void_p, MONITORENUMPROC, wintypes.LPARAM]
u.EnumDisplayMonitors.restype = wintypes.BOOL


def dpi():
    try:
        u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        print("dpi set:", u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)))
    except Exception as e:
        print("dpi err", e)


def devices():
    out = []
    i = 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(dd)
        if not u.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        mons = []
        j = 0
        while True:
            m = DISPLAY_DEVICEW()
            m.cb = ctypes.sizeof(m)
            if not u.EnumDisplayDevicesW(dd.DeviceName, j, ctypes.byref(m), 0):
                break
            mons.append((m.DeviceName, m.DeviceString, m.DeviceID, hex(m.StateFlags)))
            j += 1
        out.append((dd.DeviceName, dd.DeviceString, hex(dd.StateFlags), dd.DeviceID, mons))
        i += 1
    return out


def monitors():
    res = []

    def cb(hmon, hdc, lprc, lp):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            res.append(((r.left, r.top, r.right, r.bottom), bool(mi.dwFlags & 1)))
        return True

    u.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    return res


def cur_mode(dev):
    dm = DEVMODEW()
    dm.dmSize = ctypes.sizeof(DEVMODEW)
    if not u.EnumDisplaySettingsExW(dev, 0xFFFFFFFF, ctypes.byref(dm), 0):
        return None
    return dict(w=dm.dmPelsWidth, h=dm.dmPelsHeight, hz=dm.dmDisplayFrequency, bpp=dm.dmBitsPerPel,
                x=dm.dmPositionX, y=dm.dmPositionY, orient=dm.dmDisplayOrientation)


def list_modes(dev, flags=0):
    modes = []
    for i in range(0, 600):
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not u.EnumDisplaySettingsExW(dev, i, ctypes.byref(dm), flags):
            break
        modes.append((dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency, dm.dmBitsPerPel))
    return modes


def dump(tag):
    print("=====", tag)
    print("SM: primary=%sx%s virtual=(%s,%s) %sx%s monitors=%s" % (
        u.GetSystemMetrics(0), u.GetSystemMetrics(1), u.GetSystemMetrics(76), u.GetSystemMetrics(77),
        u.GetSystemMetrics(78), u.GetSystemMetrics(79), u.GetSystemMetrics(80)))
    print("monitors:", monitors())
    for d in devices():
        print("  dev", d[0], "|", d[1], "| flags", d[2], "| id", d[3])
        for m in d[4]:
            print("      mon:", m)
        cm = cur_mode(d[0])
        print("      cur:", cm)
    import dxcam
    print("dxcam outcomes:\n" + dxcam.output_info())
    try:
        fac = dxcam.DXFactory()
        for di, outs in enumerate(fac.outputs):
            for oi, o in enumerate(outs):
                md = fac.output_metadata.get(getattr(o, "devicename", ""))
                print("   DX output", di, oi, getattr(o, "devicename", "?"), getattr(o, "resolution", "?"),
                      getattr(o, "rotation_angle", "?"), md[:2] if md else None)
    except Exception as e:
        print("DXFactory detail err", repr(e))


def main():
    dpi()
    dump("BEFORE")
    h = vdd_ctl.open_device()
    print("handle:", h, "version:", vdd_ctl.get_version(h))
    stop = threading.Event()

    def hb():
        while not stop.is_set():
            vdd_ctl.update(h)
            time.sleep(0.08)

    th = threading.Thread(target=hb, daemon=True)
    th.start()
    t0 = time.time()
    idx = vdd_ctl.add_display(h)
    print("ADD ->", idx, "in %.0f ms" % ((time.time() - t0) * 1000))
    time.sleep(1.5)
    dump("AFTER ADD 1.5s")
    # modes of the virtual device
    for d in devices():
        if "parsec" in (d[1] or "").lower() or any("PSCCDD0" in (m[2] or "").upper() for m in d[4]):
            ms = list_modes(d[0], 0)
            print("MODE LIST(flags=0) %s: %d" % (d[0], len(ms)))
            seen = set()
            for w, hh, hz, bpp in ms:
                if (w, hh) not in seen:
                    seen.add((w, hh))
            for w, hh, hz, bpp in sorted(set(ms), key=lambda t: (-t[0], -t[1], t[2]))[:80]:
                print("    mode", w, hh, hz, bpp)
            ms2 = list_modes(d[0], 2)
            print("MODE LIST(flags=2 RAW): %d" % len(ms2))
            for w, hh, hz, bpp in sorted(set(ms2), key=lambda t: (-t[0], -t[1], t[2]))[:80]:
                print("    rawmode", w, hh, hz, bpp)
    print("hold 3s more ...")
    time.sleep(3)
    dump("AFTER ADD 4.5s")
    t0 = time.time()
    ok = vdd_ctl.remove_display(h, idx)
    print("REMOVE ->", ok, "in %.0f ms" % ((time.time() - t0) * 1000))
    stop.set()
    th.join(1)
    vdd_ctl.close_device(h)
    time.sleep(1.0)
    dump("AFTER REMOVE 1s")


if __name__ == "__main__":
    main()
