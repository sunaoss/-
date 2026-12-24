# -*- coding: utf-8 -*-
"""锦衣卫只读探测 3：Intel MFX / QSV 硬编运行时可用性。

约束：只读探测，不创建编码器、不占用 GPU 资源、不碰 8765、不碰虚拟屏、不改任何配置。
只验证 MFXInit + MFXQueryIMPL（不启动任何编码会话）。
"""
import ctypes
import os
import sys

MFX_DLL = r"C:\WINDOWS\System32\DriverStore\FileRepository\iigd_dch.inf_amd64_89f4a3b41a71db0c\libmfxhw64.dll"

# mfxVersion {minor, major}
class mfxVersion(ctypes.Structure):
    _fields_ = [("Minor", ctypes.c_uint16), ("Major", ctypes.c_uint16)]

# mfxIMPL {Impl, Version}
class mfxIMPL(ctypes.Structure):
    _fields_ = [("Impl", ctypes.c_int), ("Version", mfxVersion)]

MFX_IMPL_AUTO = 0
MFX_IMPL_SOFTWARE = 1
MFX_IMPL_HARDWARE = 2
MFX_IMPL_HARDWARE2 = 3
MFX_IMPL_HARDWARE3 = 4
MFX_IMPL_HARDWARE4 = 5
IMPL_NAMES = {0: "AUTO", 1: "SOFTWARE", 2: "HARDWARE", 3: "HARDWARE2",
              4: "HARDWARE3", 5: "HARDWARE4"}

print("== libmfxhw64.dll 存在性 ==")
print("  exists:", os.path.exists(MFX_DLL))
if not os.path.exists(MFX_DLL):
    sys.exit(0)

mfx = ctypes.CDLL(MFX_DLL)
print("  loaded OK")

MFXInit = mfx.MFXInit
MFXInit.restype = ctypes.c_int
MFXInit.argtypes = [ctypes.c_int, ctypes.POINTER(mfxVersion), ctypes.POINTER(ctypes.c_void_p)]

MFXQueryIMPL = mfx.MFXQueryIMPL
MFXQueryIMPL.restype = ctypes.c_int
MFXQueryIMPL.argtypes = [ctypes.c_void_p, ctypes.POINTER(mfxIMPL)]

MFXQueryVersion = mfx.MFXQueryVersion
MFXQueryVersion.restype = ctypes.c_int
MFXQueryVersion.argtypes = [ctypes.c_void_p, ctypes.POINTER(mfxVersion)]

MFXClose = mfx.MFXClose
MFXClose.restype = ctypes.c_int
MFXClose.argtypes = [ctypes.c_void_p]

# 请求 MFX 1.0（libmfxhw64 2021-03 版本对应 MFX 1.x）
ver = mfxVersion(0, 1)
print("== MFXInit(impl=AUTO, ver=1.0) ==")
sess = ctypes.c_void_p(None)
st = MFXInit(MFX_IMPL_AUTO, ctypes.byref(ver), ctypes.byref(sess))
print("  status=%d session=%s" % (st, hex(sess.value or 0)))

if st == 0 and sess.value:
    impl = mfxIMPL()
    st2 = MFXQueryIMPL(sess, ctypes.byref(impl))
    print("== MFXQueryIMPL ==")
    print("  status=%d Impl=%d (%s) Version=%d.%d" % (
        st2, impl.Impl, IMPL_NAMES.get(impl.Impl, "?"),
        impl.Version.Major, impl.Version.Minor))
    v = mfxVersion()
    st3 = MFXQueryVersion(sess, ctypes.byref(v))
    print("== MFXQueryVersion ==")
    print("  status=%d API=%d.%d" % (st3, v.Major, v.Minor))
    MFXClose(sess)
    print("  session closed (未创建任何编码器，GPU 资源未占用)")
else:
    print("  MFXInit 失败：QSV 运行时不可用（可能缺 Intel 驱动运行时组件）")

print("== done ==")
