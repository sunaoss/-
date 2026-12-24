# -*- coding: utf-8 -*-
"""Parsec VDD 控制层（纯 ctypes，不依赖额外 exe）

参考 https://github.com/nomi-san/parsec-vdd 的 core/parsec-vdd.h：
  - 设备接口 GUID : {00b41627-04c4-429e-a26e-0265cf50c8fa}
  - IOCTL (input 恒为 32 字节零初始化缓冲, METHOD_BUFFERED):
      ADD     0x22E004  输出 DWORD 显示器索引 0..15（驱动 3s 内只处理一次 ADD/REMOVE）
      REMOVE  0x22A008  in[1] = 索引（0..15）
      UPDATE  0x22A00C  心跳，约每 100ms 一次；停发 ~1s 后驱动自动移除虚拟屏
      VERSION 0x22E010  输出 DWORD 版本号
  - 句柄必须用 FILE_FLAG_OVERLAPPED 打开；每次 IOCTL 带 OVERLAPPED，
    用 GetOverlappedResultEx 等待；超时必须 CancelIoEx + 阻塞 GetOverlappedResult，
    否则内核可能写已失效的栈帧（见 PARSEC_VDD_RE.md §3）。

本模块只做驱动 IO，不做任何模块级设备打开。线程安全：不同线程可并发调用
（各自独立的 OVERLAPPED/缓冲，与官方实现一致：心跳线程与 ADD/REMOVE 并发）。
"""
import ctypes
import sys
import time
import uuid
from ctypes import wintypes

IS_WINDOWS = sys.platform == "win32"

# ---------------- 常量 ----------------
VDD_INTERFACE_GUID = "{00b41627-04c4-429e-a26e-0265cf50c8fa}"
VDD_ADAPTER_NAME = "Parsec Virtual Display Adapter"
VDD_DISPLAY_ID = "PSCCDD0"

IOCTL_ADD = 0x22E004
IOCTL_REMOVE = 0x22A008
IOCTL_UPDATE = 0x22A00C
IOCTL_VERSION = 0x22E010
IOCTL_SET_RENDER_ADAPTER = 0x22A014  # 驱动 0.45+，0.41 不支持

# ADD / REMOVE 至少要等过驱动 ~3s 的 hold，超时 6s；REMOVE 被取消就丢，不能太短
ADD_REMOVE_TIMEOUT_MS = 6000
UPDATE_TIMEOUT_MS = 1000

HANDLE_INVALID = (1 << (8 * ctypes.sizeof(ctypes.c_void_p))) - 1
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x1
FILE_SHARE_WRITE = 0x2
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_FLAG_NO_BUFFERING = 0x20000000
FILE_FLAG_OVERLAPPED = 0x40000000
FILE_FLAG_WRITE_THROUGH = 0x80000000
DIGCF_PRESENT = 0x2
DIGCF_DEVICEINTERFACE = 0x10

if IS_WINDOWS:
    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID),
                    ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_size_t)]

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                    ("Pointer", ctypes.c_void_p), ("hEvent", wintypes.HANDLE)]

    def _make_guid(text):
        g = GUID()
        raw = uuid.UUID(text).bytes_le
        ctypes.memmove(ctypes.byref(g), raw, 16)
        return g

    _setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR,
                                               wintypes.HWND, wintypes.DWORD]
    _setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
    _setupapi.SetupDiEnumDeviceInterfaces.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
                                                      ctypes.POINTER(GUID), wintypes.DWORD,
                                                      ctypes.c_void_p]
    _setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
    _setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
                                                           ctypes.c_void_p, wintypes.DWORD,
                                                           ctypes.POINTER(wintypes.DWORD),
                                                           ctypes.c_void_p]
    _setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
    _setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
    _setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

    _kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.HANDLE]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL,
                                       wintypes.LPCWSTR]
    _kernel32.CreateEventW.restype = wintypes.HANDLE
    _kernel32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.DWORD),
                                          ctypes.POINTER(OVERLAPPED)]
    _kernel32.DeviceIoControl.restype = wintypes.BOOL
    _kernel32.GetOverlappedResultEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED),
                                                ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                                                wintypes.BOOL]
    _kernel32.GetOverlappedResultEx.restype = wintypes.BOOL
    _kernel32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED),
                                              ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
    _kernel32.GetOverlappedResult.restype = wintypes.BOOL
    _kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED)]
    _kernel32.CancelIoEx.restype = wintypes.BOOL


def _log(msg):
    try:
        print("[vdd_ctl] " + str(msg), file=sys.stderr, flush=True)
    except Exception:
        pass


_last_error = 0


def _valid_handle(h):
    return bool(h) and h != HANDLE_INVALID


def list_interface_paths():
    """枚举 Parsec VDD 的设备接口路径（不需要管理员）。"""
    if not IS_WINDOWS:
        return []
    out = []
    guid = _make_guid(VDD_INTERFACE_GUID)
    hdev = _setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None,
                                          DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if not _valid_handle(hdev):
        return out
    try:
        i = 0
        while True:
            ifdata = SP_DEVICE_INTERFACE_DATA()
            ifdata.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
            if not _setupapi.SetupDiEnumDeviceInterfaces(hdev, None, ctypes.byref(guid), i,
                                                         ctypes.byref(ifdata)):
                break
            i += 1
            need = wintypes.DWORD(0)
            _setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifdata), None, 0,
                                                       ctypes.byref(need), None)
            if need.value < 8:
                continue
            buf = ctypes.create_string_buffer(need.value + 16)
            # 64 位下 cbSize = 8（DWORD + 对齐的 WCHAR[1]）
            ctypes.c_uint32.from_buffer(buf).value = 8
            ok = _setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifdata), buf,
                                                            need.value, ctypes.byref(need), None)
            if ok:
                out.append(ctypes.wstring_at(ctypes.addressof(buf) + 4))
    finally:
        _setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return out


def _open_path(path):
    fl = (GENERIC_READ | GENERIC_WRITE)
    sh = FILE_SHARE_READ | FILE_SHARE_WRITE
    attr = (FILE_ATTRIBUTE_NORMAL | FILE_FLAG_NO_BUFFERING | FILE_FLAG_OVERLAPPED
            | FILE_FLAG_WRITE_THROUGH)
    h = _kernel32.CreateFileW(path, fl, sh, None, OPEN_EXISTING, attr, None)
    if not _valid_handle(h):
        _last_error = ctypes.get_last_error()
        return None
    return h


def open_device():
    """打开 VDD 设备接口；驱动未安装/设备异常返回 None。"""
    if not IS_WINDOWS:
        return None
    for path in list_interface_paths():
        h = _open_path(path)
        if h is not None:
            return h
    return None


def close_device(h):
    if _valid_handle(h):
        try:
            _kernel32.CloseHandle(h)
        except Exception:
            pass


def ioctl(handle, code, data=b"", timeout_ms=5000, out_size=4):
    """发一个 IOCTL。成功返回输出 DWORD（无输出时返回 0），失败返回 None。"""
    global _last_error
    if not _valid_handle(handle):
        return None
    inbuf = ctypes.create_string_buffer(32)  # 全零，32 字节
    if data:
        n = min(len(data), 32)
        ctypes.memmove(inbuf, data, n)
    out = wintypes.DWORD(0)
    ov = OVERLAPPED()
    ev = _kernel32.CreateEventW(None, True, False, None)
    if not _valid_handle(ev):
        return None
    ov.hEvent = ev
    try:
        n_out = 4 if out_size else 0
        _kernel32.DeviceIoControl(handle, code, inbuf, 32, ctypes.byref(out), n_out, None,
                                  ctypes.byref(ov))
        nbytes = wintypes.DWORD(0)
        ok = _kernel32.GetOverlappedResultEx(handle, ctypes.byref(ov), ctypes.byref(nbytes),
                                             int(timeout_ms), False)
        if not ok:
            _last_error = ctypes.get_last_error()
            # 超时/错误：必须取消并等到内核真正完成，防止悬空 OVERLAPPED
            _kernel32.CancelIoEx(handle, ctypes.byref(ov))
            _kernel32.GetOverlappedResult(handle, ctypes.byref(ov), ctypes.byref(nbytes), True)
            return None
        return out.value
    finally:
        _kernel32.CloseHandle(ev)


def get_version(handle):
    """返回版本 DWORD（major<<16 | minor，0.45 → 45），失败 None。"""
    return ioctl(handle, IOCTL_VERSION, b"", UPDATE_TIMEOUT_MS)


def update(handle):
    """心跳 ping；成功 True。"""
    return ioctl(handle, IOCTL_UPDATE, b"", UPDATE_TIMEOUT_MS) is not None


def add_display(handle):
    """添加一块虚拟屏，返回驱动索引 0..15；失败 None。"""
    r = ioctl(handle, IOCTL_ADD, b"", ADD_REMOVE_TIMEOUT_MS)
    if r is None or r > 15:
        return None
    # 与头文件 VddAddDisplay 一致：ADD 后立刻 ping
    update(handle)
    return r


def remove_display(handle, index):
    """移除指定索引的虚拟屏；成功 True。索引 0..15：in[1] = index（低 8 位）。"""
    try:
        idx = int(index)
    except Exception:
        return False
    if idx < 0 or idx > 15:
        return False
    data = bytes([0, idx & 0xFF])
    r = ioctl(handle, IOCTL_REMOVE, data, ADD_REMOVE_TIMEOUT_MS, out_size=0)
    if r is None:
        return False
    update(handle)
    return True


def set_render_adapter(handle, luid):
    """仅驱动 0.45+ 有效；luid 为 64 位整数。成功 True。"""
    try:
        luid = int(luid) & 0xFFFFFFFFFFFFFFFF
    except Exception:
        return False
    data = bytes([0]) + luid.to_bytes(8, "little")
    return ioctl(handle, IOCTL_SET_RENDER_ADAPTER, data, UPDATE_TIMEOUT_MS, out_size=0) is not None


def is_installed():
    """设备接口是否可见（轻量，不打开句柄）。"""
    return bool(list_interface_paths())


def probe():
    """打开再关闭，返回 (installed, version_or_None)。"""
    h = open_device()
    if h is None:
        return False, None
    try:
        v = get_version(h)
    finally:
        close_device(h)
    return True, v


def _fmt_version(v):
    if v is None:
        return "None"
    return "%d.%d (raw=0x%08x)" % ((v >> 16) & 0xFFFF, v & 0xFFFF, v)


def _cli(argv):
    cmd = argv[1] if len(argv) > 1 else "probe"
    if cmd == "probe":
        paths = list_interface_paths()
        print("interfaces:", len(paths))
        for p in paths:
            print("  ", p)
        inst, ver = probe()
        print("installed:", inst, "version:", _fmt_version(ver))
        return 0 if inst else 2
    if cmd == "add":
        hold = float(argv[2]) if len(argv) > 2 else 8.0
        h = open_device()
        if h is None:
            print("open_device failed (driver not installed?)")
            return 2
        try:
            print("version:", _fmt_version(get_version(h)))
            t0 = time.time()
            idx = add_display(h)
            print("ADD ->", idx, "in %.0f ms" % ((time.time() - t0) * 1000))
            if idx is None:
                return 3
            end = time.time() + hold
            while time.time() < end:
                update(h)
                time.sleep(0.08)
            t0 = time.time()
            ok = remove_display(h, idx)
            print("REMOVE", idx, "->", ok, "in %.0f ms" % ((time.time() - t0) * 1000))
            return 0 if ok else 4
        finally:
            close_device(h)
    if cmd == "info":
        import dxcam
        print(dxcam.output_info())
        return 0
    print("usage: python vdd_ctl.py probe | add [hold_sec] | info")
    return 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
