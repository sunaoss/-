# -*- coding: utf-8 -*-
"""
电脑资源监控 - 采集端
- 后台线程每 0.5s 采样一次 CPU/内存/网络/磁盘/GPU/进程
- HTTP 服务只监听 127.0.0.1:8765，平板通过 adb reverse 隧道访问
- 运行: python pc_agent.py
"""
import ctypes
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psutil

HOST = "127.0.0.1"
PORT = 8765
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DASHBOARD = os.path.join(BASE_DIR, "dashboard.html")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_lock = threading.Lock()
_stats = {}          # 最新快照
_sample_ts = 0.0


def _ext():
    """扩展路由（副屏 / 软件中心 / 天气，见 pc_ext.py）"""
    import pc_ext
    return pc_ext


def _cpu_name():
    if os.name != "nt":
        return platform.processor() or "CPU"
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            name, _ = winreg.QueryValueEx(k, "ProcessorNameString")
            return " ".join(name.split())
    except Exception:
        return "CPU"


def _nvidia_smi_path():
    p = shutil.which("nvidia-smi")
    if p:
        return p
    cand = r"C:\Windows\System32\nvidia-smi.exe"
    return cand if os.path.exists(cand) else None


SMI = _nvidia_smi_path()
GPU_QUERY = "name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit,fan.speed"


_seq_lock = threading.Lock()
_seq = 0
last_rc = [None]          # 最近一次 run_capture 的返回码（排查用）


def run_capture(cmd, timeout=6):
    """跑外部命令并返回 (returncode, 文本)。
    用临时文件代替管道收输出（adb 会派生常驻进程继承管道句柄，capture_output 会卡死），
    每次调用用独立临时文件，避免复用同名文件时的句柄冲突。"""
    global _seq
    with _seq_lock:
        _seq += 1
        n = _seq
    tmp = os.path.join(tempfile.gettempdir(), "_out_%d_%d_%d.tmp" % (os.getpid(), threading.get_ident(), n))
    try:
        with open(tmp, "wb") as f:
            r = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, timeout=timeout,
                               creationflags=CREATE_NO_WINDOW)
        with open(tmp, "rb") as f:
            out = f.read().decode("utf-8", "replace")
        last_rc[0] = r.returncode
        return r.returncode, out
    except Exception as e:
        last_rc[0] = "EXC:%r" % (e,)
        return -1, ""


def _to_float(s):
    try:
        return float(s.strip())
    except Exception:
        return None


_gpu_lock = threading.Lock()
_gpu_latest = None

# ---- NVIDIA NVML：进程内直接向驱动读数据，耗时约 1 毫秒；不可用时回退到 nvidia-smi ----
try:
    import pynvml
    pynvml.nvmlInit()
    _NVML_H = pynvml.nvmlDeviceGetHandleByIndex(0)
except Exception:
    pynvml = None
    _NVML_H = None


def sample_gpu_nvml():
    """通过 NVML 读 GPU 状态（快）。笔记本独显休眠/Optimus 省电时个别接口会失败，
    所以每个字段单独容错，能拿多少拿多少。"""
    if _NVML_H is None:
        return None
    h = _NVML_H

    def safe(fn):
        try:
            return fn()
        except Exception:
            return None

    name = safe(lambda: pynvml.nvmlDeviceGetName(h))
    if isinstance(name, bytes):
        name = name.decode("utf-8", "replace")
    u = safe(lambda: pynvml.nvmlDeviceGetUtilizationRates(h))
    m = safe(lambda: pynvml.nvmlDeviceGetMemoryInfo(h))
    temp = safe(lambda: pynvml.nvmlDeviceGetTemperature(h, pynvml.NVML_TEMPERATURE_GPU))
    power = safe(lambda: pynvml.nvmlDeviceGetPowerUsage(h) / 1000.0)
    limit = safe(lambda: pynvml.nvmlDeviceGetEnforcedPowerLimit(h) / 1000.0)
    fan = safe(lambda: float(pynvml.nvmlDeviceGetFanSpeed(h)))
    if name is None and u is None and temp is None:
        return None
    return {
        "name": name,
        "util": float(u.gpu) if u is not None else None,
        "mem_used": round(m.used / 1048576, 1) if m is not None else None,
        "mem_total": round(m.total / 1048576, 1) if m is not None else None,
        "temp": float(temp) if temp is not None else None,
        "power": power,
        "power_limit": limit,
        "fan": fan,
    }


def sample_gpu():
    """调 nvidia-smi 读 GPU 状态，失败返回 None"""
    if not SMI:
        return None
    rc, out = run_capture(
        [SMI, "--query-gpu=" + GPU_QUERY, "--format=csv,noheader,nounits"], timeout=6)
    lines = out.strip().splitlines()
    if not lines:
        return None
    parts = [x.strip() for x in lines[0].split(",")]
    if len(parts) < 8:
        return None
    return {
        "name": parts[0],
        "util": _to_float(parts[1]),
        "mem_used": _to_float(parts[2]),
        "mem_total": _to_float(parts[3]),
        "temp": _to_float(parts[4]),
        "power": _to_float(parts[5]),
        "power_limit": _to_float(parts[6]),
        "fan": _to_float(parts[7]),
    }


_gpu_hw = None      # 最近一次成功的 NVML 硬件信息


def gpu_worker():
    """独立线程刷新 GPU 数据（1 秒一次）。
    util 取 Windows GPU Engine 计数器（任务管理器同口径：每块显卡取最忙引擎，再取最忙的显卡）；
    NVML 提供名称/显存/温度/功耗等硬件信息。没有 NVML 时退回 nvidia-smi。"""
    global _gpu_latest, _gpu_hw
    fast = _NVML_H is not None
    while True:
        base = sample_gpu_nvml() if fast else None
        if base is None:
            base = sample_gpu()
        if base:
            # 独显休眠时个别字段可能读不到，沿用上次的值
            if _gpu_hw:
                for k, v in list(base.items()):
                    if v is None and _gpu_hw.get(k) is not None:
                        base[k] = _gpu_hw[k]
            _gpu_hw = base
        else:
            base = _gpu_hw
        eng = read_gpu_engines()          # (overall_util, engine, adapters) 或 None
        d = None
        if base is not None:
            d = dict(base)
            if eng is not None:
                d["nvml_util"] = base.get("util")
                d["util"] = eng[0]
                d["engine"] = eng[1]
                d["adapters"] = eng[2]
                d["util_gpu"] = eng[2][0]["name"] if eng[2] else ""
            else:
                d["engine"] = ""
                d["adapters"] = []
                d["util_gpu"] = ""
        elif eng is not None:
            d = {"name": "GPU", "util": eng[0], "engine": eng[1], "adapters": eng[2],
                 "util_gpu": eng[2][0]["name"] if eng[2] else "",
                 "mem_used": None, "mem_total": None, "temp": None,
                 "power": None, "power_limit": None, "fan": None}
        if d is not None:
            with _gpu_lock:
                _gpu_latest = d
        time.sleep(1.0)


# ---------- Windows 性能计数器（PDH）：任务管理器同口径的 CPU / GPU 数据 ----------
_pdh_cpu = None      # (win32pdh, query, handles, 每核心实例名)


def init_pdh_cpu():
    """准备 '% Processor Utility' 计数器。任务管理器的 CPU 百分比就是这个（按实际频率折算），
    而 psutil 用的 '% Processor Time' 是纯时间片占比，睿频时会明显偏低。"""
    global _pdh_cpu
    _pdh_cpu = None
    try:
        import win32pdh
        items, insts = win32pdh.EnumObjectItems(None, None, "Processor Information", win32pdh.PERF_DETAIL_WIZARD)
        names = sorted([i for i in insts if re.match(r"^\d+,\d+$", i)], key=lambda s: int(s.split(",")[1]))
        if not names:
            return
        q = win32pdh.OpenQuery()
        h = {}
        for n in names:
            h[n] = win32pdh.AddCounter(q, r"\Processor Information(" + n + r")\% Processor Utility")
        h["_Total"] = win32pdh.AddCounter(q, r"\Processor Information(_Total)\% Processor Utility")
        win32pdh.CollectQueryData(q)
        _pdh_cpu = (win32pdh, q, h, names)
    except Exception:
        _pdh_cpu = None


def read_cpu_utility():
    """返回 (总利用率, [每核心利用率])，不可用返回 None"""
    if _pdh_cpu is None:
        return None
    win32pdh, q, h, names = _pdh_cpu
    try:
        win32pdh.CollectQueryData(q)
        per = []
        for n in names:
            _, v = win32pdh.GetFormattedCounterValue(h[n], win32pdh.PDH_FMT_DOUBLE)
            per.append(round(min(100.0, max(0.0, v)), 1))
        _, v = win32pdh.GetFormattedCounterValue(h["_Total"], win32pdh.PDH_FMT_DOUBLE)
        return round(min(100.0, max(0.0, v)), 1), per
    except Exception:
        return None


# ---- DXGI 枚举显卡：把 GPU Engine 计数器里的 LUID 对应到显卡名称 ----
_dxgi_cache = None


def _dxgi_adapters():
    """返回 [{'luid','name','vram_mb'}]，失败返回 []（结果静态缓存）"""
    global _dxgi_cache
    if _dxgi_cache is not None:
        return _dxgi_cache
    res = []
    try:
        import ctypes
        import ctypes.wintypes as wt

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]

        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", wt.DWORD), ("HighPart", wt.LONG)]

        class DESC1(ctypes.Structure):
            _fields_ = [("Description", wt.WCHAR * 128), ("VendorId", wt.UINT), ("DeviceId", wt.UINT),
                        ("SubSysId", wt.UINT), ("Revision", wt.UINT),
                        ("DedicatedVideoMemory", ctypes.c_size_t), ("DedicatedSystemMemory", ctypes.c_size_t),
                        ("SharedSystemMemory", ctypes.c_size_t), ("AdapterLuid", LUID), ("Flags", wt.UINT)]

        def call(obj, idx, restype, *argtypes):
            vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])

        dxgi = ctypes.WinDLL("dxgi.dll")
        iid = GUID(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
        factory = ctypes.c_void_p()
        if dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) == 0:
            enum_fn = call(factory, 12, ctypes.c_long, wt.UINT, ctypes.POINTER(ctypes.c_void_p))
            for i in range(8):
                adapter = ctypes.c_void_p()
                if enum_fn(factory, i, ctypes.byref(adapter)) != 0:
                    break
                desc = DESC1()
                if call(adapter, 10, ctypes.c_long, ctypes.POINTER(DESC1))(adapter, ctypes.byref(desc)) == 0:
                    res.append({
                        "luid": "luid_0x%08x_0x%08x" % (desc.AdapterLuid.HighPart & 0xFFFFFFFF, desc.AdapterLuid.LowPart),
                        "name": desc.Description,
                        "vram_mb": desc.DedicatedVideoMemory // 1048576,
                    })
                call(adapter, 2, wt.ULONG)(adapter)       # Release
            call(factory, 2, wt.ULONG)(factory)
    except Exception:
        res = []
    _dxgi_cache = res
    return res


def read_gpu_engines():
    """任务管理器口径的 GPU 利用率：每个 (显卡, 引擎) 把各进程用量相加，每块显卡取最忙引擎。
    返回 (最忙显卡的利用率, 它的引擎名, 每块显卡明细列表)"""
    try:
        import win32pdh
    except Exception:
        return None
    try:
        per = {}
        try:
            items, insts = win32pdh.EnumObjectItems(None, None, "GPU Engine", win32pdh.PERF_DETAIL_WIZARD)
        except Exception:
            insts = []
        if insts:
            q = win32pdh.OpenQuery()
            hs = []
            for inst in insts:
                try:
                    hs.append((inst, win32pdh.AddCounter(q, r"\GPU Engine(" + inst + r")\Utilization Percentage")))
                except Exception:
                    pass
            try:
                win32pdh.CollectQueryData(q)
                time.sleep(0.08)
                win32pdh.CollectQueryData(q)
                for inst, c in hs:
                    try:
                        _, v = win32pdh.GetFormattedCounterValue(c, win32pdh.PDH_FMT_DOUBLE)
                    except Exception:
                        continue
                    if not v:
                        continue
                    ml = re.search(r"(luid_0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)", inst)
                    me = re.search(r"engtype_(.+)$", inst)
                    if not ml or not me:
                        continue
                    key = (ml.group(1).lower(), me.group(1))
                    per[key] = per.get(key, 0.0) + v
            finally:
                win32pdh.CloseQuery(q)

        # 以 DXGI 枚举到的物理显卡为准（没有活动的卡 util=0）
        by_luid = {}
        for a in _dxgi_adapters():
            by_luid[a["luid"].lower()] = {"luid": a["luid"], "name": a["name"], "vram_mb": a["vram_mb"],
                                          "util": 0.0, "engine": ""}
        for (luid, eng), v in per.items():
            a = by_luid.get(luid)
            if a is None:
                a = {"luid": luid, "name": "GPU", "vram_mb": 0, "util": 0.0, "engine": ""}
                by_luid[luid] = a
            if v > a["util"]:
                a["util"] = v
                a["engine"] = eng
        # DXGI 可能枚举出同名重复项（如虚拟/仅渲染适配器），按名称去重取较大值
        merged = {}
        for a in sorted(by_luid.values(), key=lambda x: x["util"], reverse=True):
            if "Basic Render" in a["name"]:
                continue
            if a["name"] not in merged:
                merged[a["name"]] = a
        alist = sorted(merged.values(), key=lambda x: x["util"], reverse=True)
        if not alist:
            return 0.0, "", []
        top = alist[0]
        return (round(min(100.0, top["util"]), 1), top["engine"],
                [{"luid": a["luid"], "name": a["name"], "vram_mb": a["vram_mb"],
                  "util": round(min(100.0, a["util"]), 1), "engine": a["engine"]} for a in alist])
    except Exception:
        return None


def sample_volumes():
    vols = []
    for part in psutil.disk_partitions(all=False):
        try:
            u = psutil.disk_usage(part.mountpoint)
            if u.total <= 0:
                continue
            name = part.device.rstrip("\\") or part.mountpoint
            vols.append({"name": name, "pct": round(u.percent, 1),
                         "used": round(u.used / 2**30, 1),
                         "total": round(u.total / 2**30, 1)})
        except Exception:
            pass
    return vols


class _SPI(ctypes.Structure):
    """SYSTEM_PROCESS_INFORMATION 的前半段（x64 布局）"""
    _fields_ = [
        ("NextEntryOffset", ctypes.c_uint32),
        ("NumberOfThreads", ctypes.c_uint32),
        ("WorkingSetPrivateSize", ctypes.c_int64),
        ("HardFaultCount", ctypes.c_uint32),
        ("NumberOfThreadsHighWatermark", ctypes.c_uint32),
        ("CycleTime", ctypes.c_uint64),
        ("CreateTime", ctypes.c_int64),
        ("UserTime", ctypes.c_int64),
        ("KernelTime", ctypes.c_int64),
        ("ImageNameLength", ctypes.c_uint16),
        ("ImageNameMaximumLength", ctypes.c_uint16),
        ("ImageNameBuffer", ctypes.c_void_p),
        ("BasePriority", ctypes.c_int32),
        ("UniqueProcessId", ctypes.c_void_p),
    ]


_nt_state = {"size": 1 << 20}


def query_process_snapshot():
    """一次系统调用取回所有进程（NtQuerySystemInformation，任务管理器同源数据）。
    单次约 40ms；逐进程调用 psutil.cpu_times()/memory_info() 要 1 秒多。
    返回 [{'pid','name','create','cpu','wsp'}]，cpu 单位 100ns，wsp 为专用工作集字节数。"""
    try:
        ntdll = ctypes.WinDLL("ntdll")
        fn = ntdll.NtQuerySystemInformation
        fn.restype = ctypes.c_long
        fn.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                       ctypes.POINTER(ctypes.c_ulong)]
    except Exception:
        return []
    size = _nt_state["size"]
    for _ in range(5):
        buf = ctypes.create_string_buffer(size)
        ret = ctypes.c_ulong(0)
        st = fn(5, buf, size, ctypes.byref(ret)) & 0xFFFFFFFF
        if st == 0xC0000004:          # STATUS_INFO_LENGTH_MISMATCH：缓冲区扩大重试
            size *= 2
            continue
        if st != 0:
            return []
        _nt_state["size"] = size
        out = []
        base = ctypes.addressof(buf)
        off = 0
        blen = len(buf)
        while 0 <= off < blen:
            p = ctypes.cast(base + off, ctypes.POINTER(_SPI)).contents
            nm = ""
            if p.ImageNameLength and p.ImageNameBuffer:
                nm = ctypes.wstring_at(p.ImageNameBuffer, p.ImageNameLength // 2)
            out.append({
                "pid": int(p.UniqueProcessId or 0),
                "name": nm,
                "create": int(p.CreateTime),
                "cpu": int(p.UserTime + p.KernelTime),
                "wsp": int(p.WorkingSetPrivateSize),
            })
            if not p.NextEntryOffset:
                break
            off += p.NextEntryOffset
        return out
    return []


_top_state = {"prev": {}, "t": None}


def sample_top(n=6):
    """Top 进程，口径对齐任务管理器：
    - 数据源 NtQuerySystemInformation（任务管理器同源），一次调用取全量
    - CPU%：两次采样之间该进程 CPU 时间增量 / 实际间隔 / 逻辑核心数，100% = 占满整机
    - 内存：专用工作集 WorkingSetPrivateSize，与任务管理器“内存”列一致
    自己维护上次的 CPU 时间基线，按 (pid, 创建时间) 区分进程，pid 复用不会串。"""
    snap = query_process_snapshot()
    if not snap:
        return [], 0
    now = time.time()
    ncores = psutil.cpu_count(logical=True) or 1
    cur = {}
    for x in snap:
        pid = x["pid"]
        if pid == 0:
            continue
        name = x["name"] or ("System" if pid == 4 else "?")
        if name == "System Idle Process":
            continue
        cur[(pid, x["create"])] = (name, x["cpu"], x["wsp"], pid)

    prev = _top_state["prev"]
    t_prev = _top_state["t"]
    rows = []
    if t_prev is not None:
        elapsed = now - t_prev
        if elapsed > 0.02:
            for key, (name, cpu_t, wsp, pid) in cur.items():
                old = prev.get(key)
                if old is None:
                    continue
                dt = cpu_t - old[1]
                if dt <= 0:
                    continue
                pct = min(100.0, dt / 1e7 / elapsed / ncores * 100.0)
                rows.append({"pid": pid, "name": name, "cpu": round(pct, 1),
                             "mem": round(wsp / 1048576.0, 1)})
    _top_state["prev"] = cur
    _top_state["t"] = now
    top = sorted(rows, key=lambda x: (x["cpu"], x["mem"]), reverse=True)[:n]
    return top, len(cur)


def sampler():
    global _stats, _sample_ts
    cpu_name = _cpu_name()
    host = socket.gethostname()
    osname = f"Windows {platform.release()}" if os.name == "nt" else platform.system()

    psutil.cpu_percent(None)
    psutil.cpu_percent(None, percpu=True)
    init_pdh_cpu()                         # 任务管理器口径的 CPU 计数器（不可用时回退 psutil）
    for p in psutil.process_iter(["cpu_percent"]):
        pass

    last_net = psutil.net_io_counters()
    try:
        last_disk = psutil.disk_io_counters()
    except Exception:
        last_disk = None
    last_t = time.time()
    vols = sample_volumes()
    top, nproc = sample_top()
    snap_no = 0

    while True:
        now = time.time()
        dt = max(now - last_t, 0.05)
        last_t = now

        per = psutil.cpu_percent(None, percpu=True)
        total = round(sum(per) / len(per), 1) if per else 0.0
        u = read_cpu_utility()
        if u is not None:
            total, per = u
        try:
            f = psutil.cpu_freq()
            freq = round(f.current) if f else 0
        except Exception:
            freq = 0

        vm = psutil.virtual_memory()
        sm = psutil.swap_memory()

        nc = psutil.net_io_counters()
        up = (nc.bytes_sent - last_net.bytes_sent) / dt
        down = (nc.bytes_recv - last_net.bytes_recv) / dt
        last_net = nc

        rd = wr = 0.0
        try:
            dc = psutil.disk_io_counters()
            if dc and last_disk:
                rd = (dc.read_bytes - last_disk.read_bytes) / dt
                wr = (dc.write_bytes - last_disk.write_bytes) / dt
            last_disk = dc
        except Exception:
            pass

        if snap_no % 8 == 0:               # 卷占用变化慢，2 秒刷一次
            vols = sample_volumes()
        if snap_no % 4 == 0:               # 进程列表 1 秒刷一次
            top, nproc = sample_top()
        with _gpu_lock:                    # GPU 数据由独立线程刷新，这里只取缓存
            gpu = dict(_gpu_latest) if _gpu_latest else None

        batt = None
        try:
            b = psutil.sensors_battery()
            if b:
                batt = {"pct": round(b.percent), "plugged": bool(b.power_plugged)}
        except Exception:
            pass

        snap = {
            "ts": round(now, 2),
            "host": host,
            "os": osname,
            "cpu_name": cpu_name,
            "cores": len(per),
            "cpu": {"total": total, "per": [round(x, 1) for x in per],
                    "freq": freq},
            "mem": {"total": round(vm.total / 2**30, 1), "used": round(vm.used / 2**30, 1),
                    "pct": round(vm.percent, 1), "swap_pct": round(sm.percent, 1)},
            "gpu": gpu,
            "net": {"up": round(up), "down": round(down),
                    "total_up_gb": round(nc.bytes_sent / 2**30, 2),
                    "total_down_gb": round(nc.bytes_recv / 2**30, 2)},
            "disk": {"read": round(rd), "write": round(wr), "vols": vols},
            "batt": batt,
            "uptime": int(now - psutil.boot_time()),
            "nproc": nproc,
            "top": top,
        }
        with _lock:
            _stats = snap
            _sample_ts = now
        snap_no += 1
        time.sleep(0.25)                   # 4Hz 采样，平板端看起来更连贯


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):   # 静默，不刷屏
        pass

    def _send(self, code, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj):
        self._send(200, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        path = self.path.split("?")[0]
        qs = self.path.partition("?")[2]
        if path == "/api/stats":
            with _lock:
                snap = dict(_stats)
            snap["server_ts"] = time.time()
            self._json(snap)
        elif path == "/api/ping":
            self._json({"ok": True, "t": time.time()})
        elif path in ("/", "/index.html"):
            try:
                with open(DASHBOARD, "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            except FileNotFoundError:
                self._send(404, b"dashboard.html not found", "text/plain")
        elif _ext().handle_get(self, path, qs):
            pass
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        path = self.path.split("?")[0]
        qs = self.path.partition("?")[2]
        body = _ext().read_body(self)
        if not _ext().handle_post(self, path, qs, body):
            self._send(404, b'{"ok":false,"error":"not found"}', "application/json")


def main():
    threading.Thread(target=gpu_worker, daemon=True).start()
    threading.Thread(target=sampler, daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    print(f"[pc_agent] http://{HOST}:{PORT}  sampling started")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
