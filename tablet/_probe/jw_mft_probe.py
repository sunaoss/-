# -*- coding: utf-8 -*-
"""锦衣卫只读探测 2：视频编码 MFT 枚举（带明确输入/输出类型）。

约束：不碰 8765 生命周期、不 ADD/REMOVE 虚拟屏、不改任何系统/平板配置。
"""
import ctypes
import uuid

mfplat = ctypes.WinDLL("mfplat.dll")

MFT_CATEGORY_VIDEO_ENCODER = "{F6EE6CB0-39B7-4418-9491-3F8E2C2A2D6B}"
MFT_ENUM_FLAG_ALL = 0x0000003F
FRIENDLY = "{60d128e2-2b60-4a8f-8d64-2b8f4a2e6a4d}"

MF_VIDEO = "{73646976-0000-0010-8000-00aa00389b71}"
NV12 = "{3231564e-0000-0010-8000-00aa00389b71}"
H264 = "{34363248-0000-0010-8000-00aa00389b71}"
HEVC = "{43564548-0000-0010-8000-00aa00389b71}"
MJPG = "{47504a4d-0000-0010-8000-00aa00389b71}"


def g(s):
    return (ctypes.c_byte * 16)(*uuid.UUID(s).bytes_le)


class RTI(ctypes.Structure):
    _fields_ = [("major", ctypes.c_byte * 16), ("sub", ctypes.c_byte * 16)]


def vcall(obj, idx, restype, argtypes, *args):
    vt = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vt[idx])(obj, *args)


IDX_GET_STRING_LENGTH = 12
IDX_GET_STRING = 13

hr = mfplat.MFStartup(0x20070, 0)
print("MFStartup hr=0x%08X" % (hr & 0xFFFFFFFF))

cat = g(MFT_CATEGORY_VIDEO_ENCODER)
for out_name, out_guid in (("H264", H264), ("HEVC", HEVC), ("MJPG", MJPG)):
    it = (RTI * 1)(RTI(g(MF_VIDEO), g(NV12)))
    ot = (RTI * 1)(RTI(g(MF_VIDEO), g(out_guid)))
    cnt = ctypes.c_uint32(0)
    pp = ctypes.POINTER(ctypes.c_void_p)()
    hr = mfplat.MFTEnumEx(cat, MFT_ENUM_FLAG_ALL, it, ot,
                          ctypes.byref(pp), ctypes.byref(cnt))
    print("== out=%s  hr=0x%08X count=%d" % (out_name, hr & 0xFFFFFFFF, cnt.value))
    for i in range(cnt.value):
        act = pp[i]
        name = ctypes.create_unicode_buffer(512)
        ln = ctypes.c_uint32(0)
        hr2 = vcall(act, IDX_GET_STRING_LENGTH, ctypes.c_long,
                    [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)],
                    g(FRIENDLY), ctypes.byref(ln))
        nm = "(hr=0x%08X)" % (hr2 & 0xFFFFFFFF)
        if hr2 == 0 and ln.value:
            vcall(act, IDX_GET_STRING, ctypes.c_long,
                  [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                   ctypes.POINTER(ctypes.c_uint32)],
                  g(FRIENDLY), name, ctypes.c_uint32(512), ctypes.byref(ctypes.c_uint32(0)))
            nm = name.value
        print("   [%d] %s" % (i, nm))
        # Release
        vcall(act, 2, ctypes.c_ulong, [])

print("== 无类型过滤（仅 category） ==")
cnt = ctypes.c_uint32(0)
pp = ctypes.POINTER(ctypes.c_void_p)()
hr = mfplat.MFTEnumEx(cat, MFT_ENUM_FLAG_ALL, None, None,
                      ctypes.byref(pp), ctypes.byref(cnt))
print("  hr=0x%08X count=%d" % (hr & 0xFFFFFFFF, cnt.value))
for i in range(cnt.value):
    act = pp[i]
    name = ctypes.create_unicode_buffer(512)
    ln = ctypes.c_uint32(0)
    hr2 = vcall(act, IDX_GET_STRING_LENGTH, ctypes.c_long,
                [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)],
                g(FRIENDLY), ctypes.byref(ln))
    nm = "(hr=0x%08X)" % (hr2 & 0xFFFFFFFF)
    if hr2 == 0 and ln.value:
        vcall(act, IDX_GET_STRING, ctypes.c_long,
              [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
               ctypes.POINTER(ctypes.c_uint32)],
              g(FRIENDLY), name, ctypes.c_uint32(512), ctypes.byref(ctypes.c_uint32(0)))
        nm = name.value
    print("   [%d] %s" % (i, nm))
    vcall(act, 2, ctypes.c_ulong, [])

mfplat.MFShutdown()
print("== done ==")
