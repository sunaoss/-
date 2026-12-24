# -*- coding: utf-8 -*-
"""探查2：ADD → SetDisplayConfig(EXTEND|APPLY=0x84) 激活虚拟屏 → 枚举模式 → ChangeDisplaySettingsEx 设 1920x1200@60 到主屏右侧 → dxcam 抓帧。"""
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
u.ChangeDisplaySettingsExW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(DEVMODEW), wintypes.HWND, wintypes.DWORD, ctypes.c_void_p]
u.ChangeDisplaySettingsExW.restype = ctypes.c_long
u.SetDisplayConfig.argtypes = [wintypes.UINT, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
u.SetDisplayConfig.restype = ctypes.c_long
u.GetSystemMetrics.argtypes = [ctypes.c_int]
u.GetSystemMetrics.restype = ctypes.c_int
u.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
u.GetMonitorInfoW.restype = wintypes.BOOL
MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(RECT), wintypes.LPARAM)
u.EnumDisplayMonitors.argtypes = [wintypes.HANDLE, ctypes.c_void_p, MONITORENUMPROC, wintypes.LPARAM]
u.EnumDisplayMonitors.restype = wintypes.BOOL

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
        out.append((dd.DeviceName, dd.DeviceString, dd.StateFlags, dd.DeviceID))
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


def all_modes(dev):
    modes = []
    for i in range(0, 600):
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not u.EnumDisplaySettingsExW(dev, i, ctypes.byref(dm), 0):
            break
        modes.append((dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency, dm.dmBitsPerPel))
    return modes


def dump(tag, parsec_only=False):
    print("=====", tag)
    print("SM: primary=%sx%s virtual=(%s,%s) %sx%s monitors=%s" % (
        u.GetSystemMetrics(0), u.GetSystemMetrics(1), u.GetSystemMetrics(76), u.GetSystemMetrics(77),
        u.GetSystemMetrics(78), u.GetSystemMetrics(79), u.GetSystemMetrics(80)))
    print("monitors:", monitors())
    for name, s, fl, did in devices():
        if parsec_only and "parsec" not in s.lower():
            continue
        if fl == 0 and "parsec" in s.lower() and not cur_mode(name):
            continue
        print("  dev %-14s | %-32s | flags 0x%x | cur %s" % (name, s, fl, cur_mode(name)))


def fresh_factory():
    import dxcam
    dxcam.Singleton._instances.pop(dxcam.DXFactory, None)
    return dxcam.DXFactory()


def try_set(dev, w, h, hz, px, py, flags=0):
    dm = DEVMODEW()
    dm.dmSize = ctypes.sizeof(DEVMODEW)
    if not u.EnumDisplaySettingsExW(dev, 0xFFFFFFFF, ctypes.byref(dm), 0):
        print("  EnumCurrent failed for", dev)
        return -99
    dm.dmFields = 0x80000 | 0x100000 | 0x400000 | 0x20  # PELSWIDTH|PELSHEIGHT|DISPLAYFREQUENCY|POSITION
    dm.dmPelsWidth = w
    dm.dmPelsHeight = h
    dm.dmDisplayFrequency = hz
    dm.dmPositionX = px
    dm.dmPositionY = py
    rc = u.ChangeDisplaySettingsExW(dev, ctypes.byref(dm), None, flags, None)
    return rc


def main():
    dump("BEFORE", True)
    h = vdd_ctl.open_device()
    stop = threading.Event()

    def hb():
        while not stop.is_set():
            vdd_ctl.update(h)
            time.sleep(0.08)

    th = threading.Thread(target=hb, daemon=True)
    th.start()
    idx = vdd_ctl.add_display(h)
    print("ADD ->", idx)
    time.sleep(0.6)
    dump("AFTER ADD 0.6s", True)

    rc = u.SetDisplayConfig(0, None, 0, None, 0x84)
    print("SetDisplayConfig(SDC_APPLY|SDC_TOPOLOGY_EXTEND=0x84) ->", rc)
    time.sleep(1.2)
    dump("AFTER SDC 0x84", True)

    virt = None
    for name, s, fl, did in devices():
        if "parsec" in s.lower() and (fl & 0x1):
            virt = name
            print("ACTIVE VIRTUAL:", name, hex(fl), cur_mode(name))
    if virt is None:
        # maybe flag not set but mode exists
        for name, s, fl, did in devices():
            if "parsec" in s.lower() and cur_mode(name):
                virt = name
                print("VIRTUAL(with mode):", name, hex(fl), cur_mode(name))
    if virt:
        ms = all_modes(virt)
        print("MODES on", virt, "count", len(ms))
        for m in sorted(set(ms), key=lambda t: (-t[0], -t[1], t[2])):
            print("   mode", m)
        for cand in [(1920, 1200, 60), (2560, 1600, 60), (1920, 1080, 60)]:
            t0 = time.time()
            rc = try_set(virt, cand[0], cand[1], cand[2], 1920, 0, flags=0)
            time.sleep(0.8)
            print("try_set", cand, "flags=0 ->", rc, "in %.0fms; cur now:" % ((time.time() - t0) * 1000), cur_mode(virt))
            print("   monitors:", monitors())
            if rc == 0 and cur_mode(virt) and cur_mode(virt)["w"] == cand[0] and cur_mode(virt)["h"] == cand[1]:
                print("   SUCCESS", cand)
                break
        dump("AFTER SET", True)
        fac = fresh_factory()
        print("FRESH FACTORY outputs:\n" + "".join(
            "  D%dO%d %s res=%s rot=%s meta=%s\n" % (di, oi, getattr(o, "devicename", "?"), getattr(o, "resolution", "?"),
                                                    getattr(o, "rotation_angle", "?"), str(fac.output_metadata.get(getattr(o, "devicename", ""), None))[:80])
            for di, outs in enumerate(fac.outputs) for oi, o in enumerate(outs)))
        try:
            di, oi = -1, -1
            for i, outs in enumerate(fac.outputs):
                for j, o in enumerate(outs):
                    if str(getattr(o, "devicename", "")).lower() == virt.lower():
                        di, oi = i, j
            print("matched virtual ->", di, oi)
            cam = fac.create(device_idx=di, output_idx=oi, output_color="BGR")
            print("cam:", cam)
            frames = 0
            got = None
            t0 = time.time()
            while time.time() - t0 < 2.0:
                f = cam.grab(copy=False, new_frame_only=True)
                if f is not None:
                    frames += 1
                    got = f
                    print("frame shape", f.shape, "dtype", f.dtype)
                time.sleep(0.03)
            print("grab new frames in 2s:", frames)
            if got is not None:
                import cv2
                cv2.imwrite(os.path.join(HERE, "frame_test.jpg"), got, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
                print("saved frame_test.jpg", got.shape)
            cam.release()
            fac.clean_up()
        except Exception:
            import traceback
            traceback.print_exc()
        finally:
            dx = None
    t0 = time.time()
    ok = vdd_ctl.remove_display(h, idx)
    print("REMOVE ->", ok, "in %.0f ms" % ((time.time() - t0) * 1000))
    stop.set()
    th.join(1)
    vdd_ctl.close_device(h)
    time.sleep(1.2)
    dump("AFTER REMOVE", True)


if __name__ == "__main__":
    main()
