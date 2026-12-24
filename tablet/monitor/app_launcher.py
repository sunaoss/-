# -*- coding: utf-8 -*-
"""[吏部] 开始菜单软件清单 / 图标提取 / 一点即开（CONTRACT.md §3）

接口（由 pc_ext.py 路由，h 为 BaseHTTPRequestHandler）：
  GET  /api/apps                -> {"ok":true,"ts":...,"apps":[{id,name,icon,source}]}
  GET  /api/app/icon?id=<id>    -> image/png 64x64（缓存 cache/icons/<id>.png；失败 404）
  POST /api/launch {"id":"..."} -> 只允许清单内 id；os.startfile(快捷方式) 启动

设计要点：
  - 模块顶层不做重活：首次 /api/apps 同步扫描（仅列目录 + 读快捷方式文件名，实测远小于 3s），
    之后缓存 CACHE_TTL 秒；过期后返回旧数据并由后台线程刷新。
  - 只收开始菜单 .lnk / .appref-ms（.url 是网页书签不是软件，排除）。
  - 过滤卸载器/帮助/文档/官网/更新器/示例等噪声；同名去重（用户菜单优先）；
    常用名单置顶 -> 普通软件按拼音(GBK)序 -> 系统/管理工具排最后；上限 MAX_APPS。
  - 不向前端暴露任何路径：id = sha1(normcase(真实捷径路径))[:8]，启动只认内存 index。
  - 图标：捷径 IconLocation / 目标 exe / 捷径本身 依次 PrivateExtractIconsW(64)、ExtractIconEx、
    SHGetFileInfo 取 HICON；GetIconInfo+GetDIBits 保留 alpha（无 alpha 时用 hbmMask 推），
    Pillow 转 64x64 PNG，写盘 + 内存缓存；单个失败不影响整体。图标按需提取 + 扫描后后台预取。
"""
import ctypes
from ctypes import wintypes
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from collections import OrderedDict

import win32gui
from PIL import Image

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ICON_DIR = os.path.join(BASE_DIR, "cache", "icons")
ICON_SIZE = 64
MAX_APPS = 80
CACHE_TTL = 300.0            # 清单缓存 5 分钟
MAX_ICON_MEM = 120           # 图标内存缓存上限（LRU；清单最多 80 个，留余量）
_PREFETCH_DELAY = 0.01

_log_lock = threading.Lock()


def _log(msg):
    try:
        with _log_lock:
            print("[apps] " + str(msg), file=sys.stderr, flush=True)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# 扫描 / 过滤 / 排序
# --------------------------------------------------------------------------- #
_NOISE_WORDS = (
    # 卸载 / 安装器
    "卸载", "uninstall", "unins", "install", "安装程序",
    # 帮助 / 文档 / 网站
    "帮助", "help", "readme", "说明", "手册", "文档", "documentation", "docs", "faq",
    "官网", "网站", "website", "homepage", "支持", "support", "教程", "manual", "example", "示例",
    "许可", "license", "licence", "关于",
    # 更新 / 修复 / 日志 / 杂项工具
    "更新", "update", "updater", "upgrade", "升级", "修复", "repair", "recovery",
    "新功能", "版本历史", "revision history", "release notes", "changelog", "what's new",
    "error reporter", "crash", "日志", "配置工具",
)
_NOISE_EXACT = {
    "run", "运行", "administrative tools", "system tools", "accessories", "startup", "启动",
    "windows powershell", "accessibility", "辅助功能", "管理工具", "windows 管理工具",
}
# 常用软件置顶（先精确匹配，再子串匹配）
_COMMON_ORDER = (
    "微信", "企业微信", "QQ", "钉钉", "Steam", "网易云音乐", "QQ音乐", "WPS Office", "WPS",
    "Microsoft Edge", "Google Chrome", "Chrome", "Firefox", "浏览器", "PotPlayer",
    "Adobe Photoshop", "Photoshop", "WorkBuddy", "Trae CN", "TRAE Work CN", "DeepSeek Harness",
    "Everything", "WinRAR", "Clash Verge", "迅雷", "豆包", "MuMu模拟器", "火绒安全软件",
    "Git Bash", "终端", "记事本", "Notepad", "画图", "Paint", "计算器", "Calculator",
    "任务管理器", "Task Manager", "文件资源管理器", "File Explorer", "Snipping Tool",
    "截图工具", "设置", "Settings",
)
# 系统/管理/辅助工具：排在普通软件之后（不是过滤，只是降权）
_LOW_TIER_DIRS = (
    "administrative tools", "accessibility", "system tools", "windows powershell",
    "accessories", "辅助功能", "系统工具", "windows 管理工具", "管理工具",
)

_SUFFIX_RE = re.compile(r"\s*[-–—]\s*(?:快捷方式|shortcut)\s*$", re.I)
_COPY_RE = re.compile(r"\s*[\(（]\s*\d+\s*[\)）]\s*$")
_ARCH_RE = re.compile(r"\s*[\(（]\s*(?:x86|x64|32\s*[- ]?\s*bit|64\s*[- ]?\s*bit|arm64)\s*[\)）]\s*$", re.I)
_ARCH2_RE = re.compile(r"\s+(?:32|64)\s*[- ]?\s*bit\s*$", re.I)
_VER_RE = re.compile(r"\s+v?\d+(?:\.\d+){1,3}\s*$", re.I)
_WS_RE = re.compile(r"\s+")

_ctype_lock = threading.Lock()
_restypes_done = False


def _start_menu_roots():
    """用户开始菜单优先（去重时用户菜单优先保留），其次公共开始菜单。"""
    roots = []
    appdata = os.environ.get("APPDATA")
    progdata = os.environ.get("ProgramData")
    if appdata:
        roots.append(os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs"))
    if progdata:
        roots.append(os.path.join(progdata, "Microsoft", "Windows", "Start Menu", "Programs"))
    return roots


def _clean_name(base):
    """快捷方式文件名 -> 展示名：去 ' - 快捷方式'、副本号、架构后缀、x.y 版本号。"""
    s = (base or "").strip()
    if not s:
        return ""
    for _ in range(6):
        old = s
        s = _SUFFIX_RE.sub("", s)
        s = _COPY_RE.sub("", s)
        s = _ARCH_RE.sub("", s)
        s = _ARCH2_RE.sub("", s)
        s = _VER_RE.sub("", s)
        s = s.strip()
        if s == old:
            break
    s = _WS_RE.sub(" ", s).strip(" .-–—_")
    return s


def _is_noise(name, full_path):
    low = name.casefold()
    if not low:
        return True
    if low in _NOISE_EXACT:
        return True
    for w in _NOISE_WORDS:
        if w in low:
            return True
    # 路径里带 "Startup"/"启动" 文件夹的也跳过（开机自启项不是可点开的软件清单项）
    parts = [p.casefold() for p in os.path.dirname(full_path).split(os.sep)]
    for p in parts:
        if p in ("startup", "启动"):
            return True
    return False


def _looks_like_uninstaller(full_path):
    """轻量读 .lnk 前 32KB，找目标路径里的 uninstall 痕迹（名称不含关键词的卸载器也拦掉）。"""
    try:
        with open(full_path, "rb") as f:
            data = f.read(32768)
        low = data.lower()
        if b"unins" in low:
            return True
        if "uninstall".encode("utf-16-le") in data:
            return True
        if "\\卸载".encode("utf-16-le") in data:
            return True
    except Exception:
        pass
    return False


def _dedup_key(name):
    return _WS_RE.sub(" ", name).strip().casefold()


def _app_id(path):
    """稳定短 id：规范化绝对路径的 sha1 前 8 位十六进制。"""
    p = os.path.normcase(os.path.abspath(path))
    return hashlib.sha1(p.encode("utf-8", "surrogatepass")).hexdigest()[:8]


def _common_rank(name):
    n = name.casefold()
    for i, kw in enumerate(_COMMON_ORDER):
        if n == kw.casefold():
            return i
    for i, kw in enumerate(_COMMON_ORDER):
        if kw.casefold() in n:
            return len(_COMMON_ORDER) + i
    return 10 ** 6


def _tier(path):
    parts = [p.casefold() for p in os.path.dirname(path).split(os.sep)]
    for p in parts:
        if p in _LOW_TIER_DIRS:
            return 1
    return 0


def _sort_bytes(name):
    # GBK 一级汉字按拼音排列 -> 中文名得到近似拼音序；拉丁名按 ASCII 小写序
    try:
        return name.casefold().encode("gbk")
    except Exception:
        return name.casefold().encode("utf-8", "replace")


def _scan_directory(roots):
    """遍历开始菜单收集候选：纯文件系统操作，不解析 COM，快。"""
    cands = []
    for rank, root in enumerate(roots):
        if not root or not os.path.isdir(root):
            continue
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames.sort()
                for fn in sorted(filenames):
                    low = fn.lower()
                    if not (low.endswith(".lnk") or low.endswith(".appref-ms")):
                        continue
                    name = _clean_name(fn.rsplit(".", 1)[0])
                    if not name:
                        continue
                    full = os.path.join(dirpath, fn)
                    if _is_noise(name, full):
                        continue
                    if _looks_like_uninstaller(full):
                        continue
                    cands.append({
                        "name": name, "path": full, "root_rank": rank,
                        "depth": full.count(os.sep),
                        "src": "appref-ms" if low.endswith(".appref-ms") else "lnk",
                    })
        except Exception:
            _log("walk %s failed: %s" % (root, traceback.format_exc()))
    return cands


def _build_index(roots):
    """过滤后的候选 -> 去重 -> 排序 -> 截断；返回 list[dict(id,name,path,source,rank,tier)]。"""
    cands = _scan_directory(roots)
    best = {}
    for c in cands:
        k = _dedup_key(c["name"])
        pref = (c["root_rank"], c["depth"], c["path"].casefold())
        prev = best.get(k)
        if prev is None or pref < prev[0]:
            best[k] = (pref, c)
    items = [v[1] for v in best.values()]
    for it in items:
        it["id"] = _app_id(it["path"])
        it["rank"] = _common_rank(it["name"])
        it["tier"] = _tier(it["path"])
    items.sort(key=lambda x: (x["rank"], x["tier"], _sort_bytes(x["name"]), x["id"]))
    seen = set()
    out = []
    for it in items:
        if it["id"] in seen:
            continue
        seen.add(it["id"])
        out.append(it)
    return out[:MAX_APPS]


# --------------------------------------------------------------------------- #
# 清单缓存 + 后台刷新 / 预取
# --------------------------------------------------------------------------- #
_state = {
    "scanned": False,
    "ts": 0.0,
    "apps": [],          # 公开字段 list
    "by_id": {},         # id -> 内部记录
    "refreshing": False,
    "prefetching": False,
    "error": None,
    "scans": 0,
}
_lock = threading.RLock()
_scan_lock = threading.Lock()


def _public(rec):
    return {
        "id": rec["id"],
        "name": rec["name"],
        "icon": "/api/app/icon?id=" + rec["id"],
        "source": rec.get("source") or "lnk",
    }


def _store_scan(records, t0):
    apps = []
    by_id = {}
    for r in records:
        rec = {"id": r["id"], "name": r["name"], "path": r["path"], "source": r.get("src") or "lnk"}
        apps.append(_public(rec))
        by_id[rec["id"]] = rec
    with _lock:
        _state["apps"] = apps
        _state["by_id"] = by_id
        _state["ts"] = time.time()
        _state["scanned"] = True
        _state["error"] = None
        _state["scans"] += 1
        ids = [a["id"] for a in apps]
        start_prefetch = not _state["prefetching"] and bool(ids)
        if start_prefetch:
            _state["prefetching"] = True
    _log("scan done: %d apps in %.0fms" % (len(apps), (time.time() - t0) * 1000.0))
    if start_prefetch:
        try:
            threading.Thread(target=_prefetch_worker, args=(ids,), daemon=True,
                             name="apps-icon-prefetch").start()
        except Exception:
            with _lock:
                _state["prefetching"] = False


def _do_scan():
    t0 = time.time()
    roots = _start_menu_roots()
    records = _build_index(roots)
    _store_scan(records, t0)


def _bg_refresh():
    try:
        with _scan_lock:
            with _lock:
                if _state["scanned"] and (time.time() - _state["ts"]) <= CACHE_TTL:
                    return
            _do_scan()
    except Exception:
        _log("background refresh failed: " + traceback.format_exc())
    finally:
        with _lock:
            _state["refreshing"] = False


def _ensure_fresh():
    """首次调用同步扫描；过期后返回旧数据并触发后台刷新；任何情况都不阻塞 > 一次扫描。"""
    with _lock:
        scanned = _state["scanned"]
        age = time.time() - _state["ts"]
    if not scanned:
        with _scan_lock:
            with _lock:
                if _state["scanned"]:
                    return
            try:
                _do_scan()
            except Exception:
                _log("initial scan failed: " + traceback.format_exc())
                with _lock:
                    _state["error"] = "scan failed"
                    _state["ts"] = time.time()   # 5 分钟后再试，避免每个请求都卡在扫描
                    _state["scanned"] = True
        return
    if age > CACHE_TTL:
        with _lock:
            if _state["refreshing"]:
                return
            _state["refreshing"] = True
        try:
            threading.Thread(target=_bg_refresh, daemon=True, name="apps-refresh").start()
        except Exception:
            _state["refreshing"] = False
            _log("spawn refresh failed: " + traceback.format_exc())


def get_apps_payload():
    _ensure_fresh()
    with _lock:
        return {"ok": True, "ts": _state["ts"], "apps": list(_state["apps"])}


# --------------------------------------------------------------------------- #
# 图标：HICON -> RGBA -> 64x64 PNG
# --------------------------------------------------------------------------- #
_DIB_RGB_COLORS = 0


class _ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD), ("yHotspot", wintypes.DWORD),
                ("hbmMask", wintypes.HBITMAP), ("hbmColor", wintypes.HBITMAP)]


class _BITMAP(ctypes.Structure):
    _fields_ = [("bmType", wintypes.LONG), ("bmWidth", wintypes.LONG), ("bmHeight", wintypes.LONG),
                ("bmWidthBytes", wintypes.LONG), ("bmPlanes", wintypes.WORD),
                ("bmBitsPixel", wintypes.WORD), ("bmBits", ctypes.c_void_p)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class _SHFILEINFOW(ctypes.Structure):
    _fields_ = [("hIcon", wintypes.HICON), ("iIcon", ctypes.c_int), ("dwAttributes", wintypes.DWORD),
                ("szDisplayName", wintypes.WCHAR * 260), ("szTypeName", wintypes.WCHAR * 80)]


def _win_dlls():
    global _restypes_done
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    shell32 = ctypes.windll.shell32
    if not _restypes_done:
        with _ctype_lock:
            if not _restypes_done:
                try:
                    user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(_ICONINFO)]
                    user32.GetIconInfo.restype = wintypes.BOOL
                    user32.DestroyIcon.argtypes = [wintypes.HICON]
                    user32.DestroyIcon.restype = wintypes.BOOL
                    user32.GetDC.argtypes = [wintypes.HWND]
                    user32.GetDC.restype = wintypes.HDC
                    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
                    user32.PrivateExtractIconsW.argtypes = [
                        wintypes.LPCWSTR, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                        ctypes.POINTER(wintypes.HICON), ctypes.POINTER(wintypes.UINT),
                        wintypes.UINT, wintypes.UINT]
                    user32.PrivateExtractIconsW.restype = wintypes.UINT
                    gdi32.GetObjectW.argtypes = [wintypes.HGDIOBJ, ctypes.c_int, ctypes.c_void_p]
                    gdi32.GetObjectW.restype = ctypes.c_int
                    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
                    gdi32.GetDIBits.restype = ctypes.c_int
                    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
                    gdi32.DeleteObject.restype = wintypes.BOOL
                    shell32.SHGetFileInfoW.argtypes = [
                        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_SHFILEINFOW),
                        wintypes.UINT, wintypes.UINT]
                    shell32.SHGetFileInfoW.restype = ctypes.c_void_p
                except Exception:
                    _log("ctypes argtypes init failed: " + traceback.format_exc())
                _restypes_done = True
    return user32, gdi32, shell32


_SHFILEINFO_ICON = 0x100
_SHFILE_LARGEICON = 0x0


def _shell_hicon(path):
    """SHGetFileInfo 兜底（UWP / 无目标路径的快捷方式）。返回 int HICON 或 0。"""
    try:
        user32, _gdi, shell32 = _win_dlls()
        sfi = _SHFILEINFOW()
        r = shell32.SHGetFileInfoW(path, 0, ctypes.byref(sfi), ctypes.sizeof(sfi),
                                   _SHFILEINFO_ICON | _SHFILE_LARGEICON)
        if r and sfi.hIcon:
            return int(sfi.hIcon)
    except Exception:
        pass
    return 0


def _extract_hicon(src, idx, size=ICON_SIZE):
    """从 exe/dll/ico/lnk 取 HICON（优先 PrivateExtractIconsW 指定尺寸）。失败返回 0。"""
    if not src:
        return 0
    try:
        if os.path.isfile(src):
            user32, _gdi, _sh = _win_dlls()
            h = wintypes.HICON()
            pid = wintypes.UINT()
            n = user32.PrivateExtractIconsW(src, int(idx), int(size), int(size),
                                            ctypes.byref(h), ctypes.byref(pid), 1, 0)
            if n and h.value:
                return int(h.value)
    except Exception:
        pass
    try:
        large, small = win32gui.ExtractIconEx(src, int(idx))
        hicon = 0
        if large:
            hicon = int(large[0])
            for hh in large[1:]:
                try:
                    win32gui.DestroyIcon(hh)
                except Exception:
                    pass
        for hh in small or ():
            try:
                win32gui.DestroyIcon(hh)
            except Exception:
                pass
        return hicon
    except Exception:
        return 0


def _dib_bits(hbmp, w, h):
    """HBITMAP -> 顶行优先 32bpp BGRA bytes。"""
    user32, gdi32, _sh = _win_dlls()
    bi = _BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bi.biWidth = w
    bi.biHeight = -h
    bi.biPlanes = 1
    bi.biBitCount = 32
    bi.biCompression = 0
    buf = ctypes.create_string_buffer(w * h * 4)
    hdc = user32.GetDC(None)
    if not hdc:
        return None
    try:
        n = gdi32.GetDIBits(hdc, hbmp, 0, h, buf, ctypes.byref(bi), _DIB_RGB_COLORS)
    finally:
        user32.ReleaseDC(None, hdc)
    if n != h:
        return None
    return buf.raw


def _bitmap_size(hbmp):
    user32, gdi32, _sh = _win_dlls()
    bm = _BITMAP()
    if not gdi32.GetObjectW(hbmp, ctypes.sizeof(_BITMAP), ctypes.byref(bm)):
        return 0, 0, 0
    return int(bm.bmWidth), abs(int(bm.bmHeight)), int(bm.bmBitsPixel)


def _hicon_to_image(hicon):
    """HICON -> PIL RGBA Image（原尺寸）；无法转换返回 None。"""
    user32, gdi32, _sh = _win_dlls()
    ii = _ICONINFO()
    if not user32.GetIconInfo(wintypes.HICON(hicon), ctypes.byref(ii)):
        return None
    try:
        if not ii.hbmColor:
            return None                       # 单色图标：交给上层兜底
        w, h, _bpp = _bitmap_size(ii.hbmColor)
        if w <= 0 or h <= 0 or w > 1024 or h > 1024:
            return None
        raw = _dib_bits(ii.hbmColor, w, h)
        if raw is None or len(raw) != w * h * 4:
            return None
        alpha = raw[3::4]
        if max(alpha) > 0:
            # 32bpp 带 alpha：直接用 BGRA
            img = Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1).copy()
        else:
            # 24bpp / alpha 全 0：用 hbmMask 推 alpha（白=透明）
            if not ii.hbmMask:
                return None
            mh = h
            mw, mh2, _mbpp = _bitmap_size(ii.hbmMask)
            if mh2 == h * 2:                  # 单色图标格式：上掩码 + 下 XOR；此处只取上半
                mh = h
                mraw = _dib_bits(ii.hbmMask, mw, mh)
            else:
                mraw = _dib_bits(ii.hbmMask, w, h)
            if mraw is None or len(mraw) != w * h * 4:
                return None
            out = bytearray(len(raw))
            for i in range(0, len(raw), 4):
                a = 255 - mraw[i]             # mask 0=不透明, 255=透明
                out[i] = raw[i]
                out[i + 1] = raw[i + 1]
                out[i + 2] = raw[i + 2]
                out[i + 3] = a
            img = Image.frombuffer("RGBA", (w, h), bytes(out), "raw", "BGRA", 0, 1).copy()
        return img
    finally:
        try:
            if ii.hbmColor:
                gdi32.DeleteObject(ii.hbmColor)
            if ii.hbmMask:
                gdi32.DeleteObject(ii.hbmMask)
        except Exception:
            pass


# ---- 快捷方式解析（COM，按线程一份实例，只用于图标候选）---- #
_com_local = threading.local()


def _shortcut_shell():
    sh = getattr(_com_local, "sh", None)
    if sh is None:
        import pythoncom
        import win32com.client
        try:
            pythoncom.CoInitialize()
        except Exception:
            pass
        sh = win32com.client.Dispatch("WScript.Shell")
        _com_local.sh = sh
    return sh


def _read_shortcut(path):
    """返回 (target, args, icon_file, icon_index)；失败给空值。"""
    try:
        sc = _shortcut_shell().CreateShortcut(path)
        target = os.path.expandvars((sc.TargetPath or "").strip())
        args = (sc.Arguments or "").strip()
        loc = (sc.IconLocation or "").strip()
        icon_file, icon_index = "", 0
        if loc:
            parts = loc.rsplit(",", 1)
            if len(parts) == 2:
                f, idx = parts[0].strip().strip('"'), parts[1].strip()
                if f:
                    icon_file = os.path.expandvars(f)
                try:
                    icon_index = int(idx)
                except Exception:
                    icon_index = 0
            else:
                icon_file = os.path.expandvars(loc.strip('"'))
        return target, args, icon_file, icon_index
    except Exception:
        return "", "", "", 0


def _extract_image(lnk_path):
    """捷径 -> PIL RGBA；失败返回 None。"""
    target, _args, icon_file, icon_index = ("", "", "", 0)
    if lnk_path.lower().endswith(".lnk"):
        target, _args, icon_file, icon_index = _read_shortcut(lnk_path)
    sources = []
    if icon_file:
        sources.append((icon_file, icon_index))
    if target and os.path.isfile(target):
        sources.append((target, 0))
    sources.append((lnk_path, 0))
    hicon = 0
    for src, idx in sources:
        hicon = _extract_hicon(src, idx, ICON_SIZE)
        if hicon:
            break
    if not hicon:
        hicon = _shell_hicon(lnk_path)
    if not hicon:
        return None
    try:
        return _hicon_to_image(hicon)
    finally:
        try:
            ctypes.windll.user32.DestroyIcon(wintypes.HICON(hicon))
        except Exception:
            pass


# ---- 图标缓存 / 提取入口 ---- #
_icon_mem = OrderedDict()   # id -> png bytes（LRU，上限 MAX_ICON_MEM）
_icon_fail = set()      # 本次进程提取失败的 id（不再重试）
_icon_locks = {}        # id -> Lock（单个 id 串行提取）
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _icon_cache_path(aid):
    return os.path.join(ICON_DIR, aid + ".png")


def _make_icon(lnk_path, aid):
    """提取并写盘；返回 png bytes 或 None。"""
    fp = _icon_cache_path(aid)
    tmp = None
    try:
        img = _extract_image(lnk_path)
        if img is None:
            _log("icon extract failed: %s (%s)" % (aid, os.path.basename(lnk_path)))
            return None
        img = img.convert("RGBA")
        if img.size != (ICON_SIZE, ICON_SIZE):
            img = img.resize((ICON_SIZE, ICON_SIZE), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        data = buf.getvalue()
        if data[:8] != _PNG_MAGIC or len(data) < 60:
            return None
        try:
            os.makedirs(ICON_DIR, exist_ok=True)
            tmp = os.path.join(ICON_DIR, ".%s.%d.tmp" % (aid, threading.get_ident()))
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, fp)
            tmp = None
        except Exception:
            _log("icon cache write failed: " + traceback.format_exc())
        return data
    except Exception:
        _log("icon build error %s: %s" % (aid, traceback.format_exc()))
        return None
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except Exception:
                pass


def _cache_icon_mem(aid, data):
    """写入内存缓存并保持上限（LRU：最久未用的先淘汰）。"""
    with _lock:
        _icon_mem[aid] = data
        try:
            _icon_mem.move_to_end(aid)
            while len(_icon_mem) > MAX_ICON_MEM:
                _icon_mem.popitem(last=False)
        except Exception:
            pass


def get_icon_bytes(aid):
    """id -> png bytes；未知 id / 提取失败返回 None。"""
    if not isinstance(aid, str) or not re.fullmatch(r"[0-9a-f]{8}", aid):
        return None
    with _lock:
        b = _icon_mem.get(aid)
        if b is not None:
            _icon_mem.move_to_end(aid)
            return b
        if aid in _icon_fail or aid not in _state["by_id"]:
            return None
    fp = _icon_cache_path(aid)
    try:
        if os.path.isfile(fp):
            with open(fp, "rb") as f:
                b = f.read()
            if b[:8] == _PNG_MAGIC and len(b) >= 60:
                _cache_icon_mem(aid, b)
                return b
    except Exception:
        pass
    with _lock:
        lk = _icon_locks.get(aid)
        if lk is None:
            lk = threading.Lock()
            _icon_locks[aid] = lk
    with lk:
        with _lock:
            b = _icon_mem.get(aid)
            if b is not None:
                _icon_mem.move_to_end(aid)
                return b
            if aid in _icon_fail:
                return None
            rec = _state["by_id"].get(aid)
        if rec is None:
            return None
        b = _make_icon(rec["path"], aid)
        if b is None:
            with _lock:
                _icon_fail.add(aid)
        else:
            _cache_icon_mem(aid, b)
        return b


def _prefetch_worker(ids):
    """扫描完成后后台按顺序预取图标（最常用的排在前面），失败静默。"""
    try:
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass
        for aid in ids:
            with _lock:
                if aid in _icon_mem or aid in _icon_fail:
                    continue
            try:
                get_icon_bytes(aid)
            except Exception:
                pass
            time.sleep(_PREFETCH_DELAY)
    except Exception:
        _log("prefetch error: " + traceback.format_exc())
    finally:
        with _lock:
            _state["prefetching"] = False


# --------------------------------------------------------------------------- #
# 启动
# --------------------------------------------------------------------------- #
def _in_start_menu(path):
    """启动前复核：路径必须在开始菜单目录下且仍是快捷方式文件（防 index 之外的任意启动）。"""
    try:
        rp = os.path.normcase(os.path.realpath(path))
        for root in _start_menu_roots():
            rr = os.path.normcase(os.path.realpath(root))
            if rp.startswith(rr + os.sep):
                return os.path.isfile(rp) and rp.endswith((".lnk", ".appref-ms"))
    except Exception:
        pass
    return False


def launch_app(aid):
    """返回 (http_code, payload)。只认清单中的 id。"""
    _ensure_fresh()
    with _lock:
        rec = _state["by_id"].get(aid)
    if rec is None:
        return 404, {"ok": False, "error": "未知的软件"}
    path = rec["path"]
    if not _in_start_menu(path):
        _log("launch rejected (not in start menu): %s" % rec["id"])
        return 404, {"ok": False, "error": "未知的软件"}
    try:
        os.startfile(path)                    # noqa: S606 - 只允许开始菜单快捷方式路径
    except Exception as e1:
        _log("startfile failed %s: %r; trying explorer" % (rec["id"], e1))
        try:
            subprocess.Popen(["explorer.exe", path])   # list 形式，无 shell
        except Exception as e2:
            _log("launch failed %s: %r" % (rec["id"], e2))
            return 400, {"ok": False, "error": "启动失败"}
    _log("launched: %s (%s)" % (rec["name"], rec["id"]))
    return 200, {"ok": True, "name": rec["name"]}


# --------------------------------------------------------------------------- #
# HTTP handlers（由 pc_ext.py 调用）
# --------------------------------------------------------------------------- #
_JSON_CT = "application/json; charset=utf-8"


def _json_code(h, code, obj):
    h._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), _JSON_CT)


def _send_png(h, data):
    """图标响应：与 h._send 相同结构，但允许浏览器/WebView 缓存（契约：图标除外）。"""
    h.send_response(200)
    h.send_header("Content-Type", "image/png")
    h.send_header("Content-Length", str(len(data)))
    h.send_header("Cache-Control", "public, max-age=86400")
    h.send_header("Access-Control-Allow-Origin", "*")
    h.end_headers()
    try:
        h.wfile.write(data)
    except Exception:
        pass


def handle_get(h, path, qs):
    if path == "/api/apps":
        try:
            payload = get_apps_payload()
            h._json(payload)
        except Exception:
            _log("GET /api/apps error: " + traceback.format_exc())
            _json_code(h, 200, {"ok": False, "error": "软件清单暂不可用", "apps": []})
        return True
    if path == "/api/app/icon":
        try:
            aid = (qs.get("id") or [""])[0]
            data = get_icon_bytes(aid)
        except Exception:
            _log("GET /api/app/icon error: " + traceback.format_exc())
            data = None
        if not data:
            _json_code(h, 404, {"ok": False, "error": "图标不可用"})
            return True
        try:
            _send_png(h, data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:
            _log("icon send error: " + traceback.format_exc())
        return True
    return False


def handle_post(h, path, qs, body):
    if path != "/api/launch":
        return False
    try:
        body = body or b""
        try:
            clen = int(h.headers.get("Content-Length") or 0)
        except Exception:
            clen = 0
        if len(body) > 262144 or clen > 262144:
            _json_code(h, 400, {"ok": False, "error": "请求过大"})
            try:
                # 超长 body 可能只读了一部分（pc_ext.read_body 限 256KB），关掉连接避免残留字节污染下一请求
                h.close_connection = True
            except Exception:
                pass
            return True
        try:
            req = json.loads(body.decode("utf-8"))
        except Exception:
            _json_code(h, 400, {"ok": False, "error": "请求格式错误"})
            return True
        if not isinstance(req, dict):
            _json_code(h, 400, {"ok": False, "error": "请求格式错误"})
            return True
        aid = req.get("id")           # 只认 id；其余字段一律忽略，不参与启动
        if not isinstance(aid, str) or not aid.strip():
            _json_code(h, 400, {"ok": False, "error": "缺少软件 id"})
            return True
        aid = aid.strip()
        if not re.fullmatch(r"[0-9a-f]{8}", aid):
            _json_code(h, 404, {"ok": False, "error": "未知的软件"})
            return True
        code, payload = launch_app(aid)
        _log("POST /api/launch id=%s -> %s %s" % (aid, code, payload.get("ok")))
        _json_code(h, code, payload)
    except Exception:
        _log("POST /api/launch error: " + traceback.format_exc())
        _json_code(h, 400, {"ok": False, "error": "启动失败"})
    return True


# --------------------------------------------------------------------------- #
# 调试 CLI：python app_launcher.py scan | icon <id> | icons [n]
# --------------------------------------------------------------------------- #
def _cli(argv):
    cmd = argv[1] if len(argv) > 1 else "scan"
    if cmd == "scan":
        t0 = time.time()
        recs = _build_index(_start_menu_roots())
        dt = (time.time() - t0) * 1000
        print("apps=%d scan=%.0fms" % (len(recs), dt))
        for i, r in enumerate(recs):
            print("%2d %s  %-28s rank=%-4s tier=%d  %s" % (i + 1, r["id"], r["name"], r["rank"], r["tier"],
                                                          os.path.relpath(r["path"], os.path.dirname(r["path"]))))
        return 0
    if cmd == "icons":
        recs = _build_index(_start_menu_roots())
        ok = fail = 0
        for r in recs:
            t = time.time()
            b = _make_icon(r["path"], r["id"])
            ms = (time.time() - t) * 1000
            img = None
            if b:
                img = Image.open(io.BytesIO(b))
            ainfo = ""
            if img is not None:
                px = img.load()
                alphas = [px[x, y][3] for y in range(0, img.size[1], 4) for x in range(0, img.size[0], 4)]
                ainfo = "alpha[min=%d max=%d zero=%.0f%%]" % (min(alphas), max(alphas),
                                                              100.0 * sum(1 for a in alphas if a == 0) / len(alphas))
            if b:
                ok += 1
                print("OK   %s %-24s %5.0fms %4d bytes %s %s" % (r["id"], r["name"], ms, len(b), img.size, ainfo))
            else:
                fail += 1
                print("FAIL %s %-24s %5.0fms" % (r["id"], r["name"], ms))
        print("icons ok=%d fail=%d" % (ok, fail))
        return 0
    print("usage: app_launcher.py scan|icons")
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
