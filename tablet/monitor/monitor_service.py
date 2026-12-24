# -*- coding: utf-8 -*-
"""
NEXUS 监控服务（电脑端常驻）
  - 后台线程 : pc_agent 的 HTTP 采集服务，监听 127.0.0.1:8765
  - 主循环   : 直接和 adb server(127.0.0.1:5037) 用 socket 协议通信，不启动 adb.exe 子进程
        · 新设备接入(状态 device) → 建立 reverse 端口映射 + 唤醒屏幕 + 启动平板上的监控 App
        · 连接保持中 → 每轮确认 reverse 映射还在（丢了就补；补建成功后补拉一次监控 App，同一设备 ≥3s 内不重复 am start）
        · 连接后前 60s → 前台兜底检查：App 被系统清理/自己退出但设备仍连着时补拉一次（锁屏/息屏不拉，最多一次）
        · 设备消失/离线 持续 3s 才判定拔出（adb 状态抖动不误报）→ 通知扩展模块 on_device(False)（副屏自动回收虚拟屏）
        · adb server 连不上 → 12s 宽限期内保持现状并节流尝试拉起；超过宽限才按全部断开处理
  - 由 run_hidden.vbs / start_monitor.py 以无窗口方式启动；日志写入 service.log

关键日志（测试/运维 grep 用）：
  device connected / device disconnected / ext device state -> True|False / reverse mapping re-created
"""
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "service.log")
ADB_EXE = r"C:\Users\ao'ao'ao'ao'ao'\AppData\Local\Android\Sdk\platform-tools\adb.exe"
ACTIVITY = "com.wb.monitor/.MainActivity"
PKG = "com.wb.monitor"
PORT = 8765
POLL = 1.5
ADB_HOST, ADB_PORT = "127.0.0.1", 5037
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DISCONNECT_DEBOUNCE = 3.0    # 设备连续不在 device 状态多久才判定"已拔出"（>2 个轮询周期，容忍瞬时抖动）
ADB_LOST_GRACE = 12.0        # adb server 连不上时保持现状的宽限期（期间不误报断开）
ADB_RETRY_INTERVAL = 15.0    # 尝试 `adb start-server` 的最小间隔
FALLBACK_WINDOW = 60.0       # 连接后前 N 秒内做"前台兜底检查"，之后不再打扰用户
FG_RELAUNCH_MIN = 8.0        # 首次兜底检查的延迟 / 两次 am start 的最小间隔
FG_CHECK_INTERVAL = 5.0      # 兜底检查间隔
MAX_LAUNCH_TRIES = 5         # am start 失败后的重试次数上限
REVERSE_RELAUNCH_THROTTLE = 3.0  # reverse 丢失重建后补拉 App 的节流：距上次 am start 不足 3s 不再重复拉
# 前台焦点落在这些窗口上时不做兜底拉起（锁屏/通知栏/屏保）
_LOCK_FOCUS_TAGS = ("notification shade", "statusbar", "keyguard", "dream", "screensaver")


def _redirect_log():
    """无论 stdout/stderr 原来是什么，一律写进日志文件（脱离启动时也能看到异常）"""
    try:
        f = open(LOG, "a", encoding="utf-8", buffering=1)
        sys.stdout = f
        sys.stderr = f
    except Exception:
        pass


if __name__ == "__main__":
    # 只有作为常驻服务直接运行时才接管 stdout/stderr；被测试脚本 import 时不接管（否则测试输出会被吞进 service.log）
    _redirect_log()
sys.path.insert(0, HERE)
import pc_agent  # noqa: E402


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + msg + "\n")
    except Exception:
        pass


# ================= adb server 的 socket 协议（就是 adb.exe 干的事，省掉反复起子进程） =================

def _conn():
    s = socket.create_connection((ADB_HOST, ADB_PORT), timeout=4)
    s.settimeout(4)
    return s


def _send(s, text):
    b = text.encode("utf-8")
    s.sendall(("%04x" % len(b)).encode() + b)


def _read_exact(s, n):
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


def _read_msg(s):
    hdr = _read_exact(s, 4)
    try:
        n = int(hdr, 16)
    except Exception:
        return b""
    return _read_exact(s, n) if n > 0 else b""


def _host(text):
    """host:xxx 请求。返回 (状态4字节, 消息体)"""
    s = _conn()
    try:
        _send(s, text)
        st = _read_exact(s, 4)
        body = _read_msg(s) if st == b"OKAY" else b""
        return st, body
    finally:
        s.close()


def _transport(serial):
    s = _conn()
    _send(s, "host:transport:" + serial)
    if _read_exact(s, 4) != b"OKAY":
        s.close()
        return None
    return s


def adb_shell(serial, cmd, timeout=8):
    """在设备上跑 shell 命令，返回 (状态, 输出文本)。注意：只在连接/断开/兜底检查等低频路径调用"""
    try:
        s = _transport(serial)
    except Exception:
        return b"FAIL", ""
    if s is None:
        return b"FAIL", ""
    try:
        _send(s, "shell:" + cmd)
        st = _read_exact(s, 4)
        if st != b"OKAY":
            return st or b"FAIL", ""
        out = b""
        s.settimeout(timeout)
        try:
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                out += chunk
        except socket.timeout:
            pass
        return st, out.decode("utf-8", "replace")
    except Exception:
        return b"FAIL", ""
    finally:
        try:
            s.close()
        except Exception:
            pass


def adb_reverse(serial, action, arg=""):
    """reverse 转发控制。action: forward:tcp:8765;tcp:8765 / list-forward / killforward:tcp:8765"""
    try:
        s = _transport(serial)
    except Exception:
        return b"FAIL", b""
    if s is None:
        return b"FAIL", b""
    try:
        _send(s, "reverse:" + action + ((":" + arg) if arg else ""))
        st = _read_exact(s, 4)
        body = b""
        if st == b"OKAY" and action == "list-forward":
            s.settimeout(0.6)
            try:
                body = _read_msg(s)
            except Exception:
                body = b""
        elif st != b"OKAY":
            body = _read_msg(s)
        return st, body
    except Exception:
        return b"FAIL", b""
    finally:
        try:
            s.close()
        except Exception:
            pass


# ================= 业务 =================

def ensure_adb_server():
    """确保 adb server 在跑；没在跑就用 adb.exe 拉起来（只在服务启动/失联时做一次，常驻循环里不要每轮调）"""
    try:
        _host("host:version")
        return True
    except Exception:
        pass
    try:
        subprocess.run([ADB_EXE, "start-server"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=15, creationflags=CREATE_NO_WINDOW)
    except Exception:
        pass
    try:
        _host("host:version")
        return True
    except Exception:
        return False


def device_states():
    """{序列号: 状态}，状态如 device / offline / unauthorized。
    adb server 连不上/异常时返回 None（调用方据此区分"确实没有设备"与"adb 暂不可用"，避免误报断开）"""
    res = {}
    try:
        st, body = _host("host:devices")
    except Exception:
        return None
    if st != b"OKAY":
        return None
    for line in body.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) == 2 and len(parts[0]) >= 6:
            res[parts[0]] = parts[1]
    return res


def ensure_reverse(serial):
    """确认 tcp:8765 的 reverse 映射存在，没有就补上。
    返回 "ok"（映射本来就在）/ "recreated"（刚补建成功）/ "fail"（补建失败）"""
    st, body = adb_reverse(serial, "list-forward")
    if st == b"OKAY" and ("tcp:%d" % PORT) in body.decode("utf-8", "replace"):
        return "ok"
    st, _ = adb_reverse(serial, "forward", "tcp:%d;tcp:%d" % (PORT, PORT))
    if st == b"OKAY":
        log("reverse mapping re-created: %s" % serial)
        return "recreated"
    return "fail"


def start_activity(serial):
    """在平板上拉起监控 App（singleTop：已在前台时只会 onNewIntent，不会重建页面）。返回 (ok, 摘要)"""
    st, out = adb_shell(serial, "am start -n " + ACTIVITY)
    text = out or ""
    snippet = " ".join(text.split())[:80]
    if not snippet:
        snippet = st.decode("ascii", "replace") if isinstance(st, bytes) else str(st)
    ok = False
    if st == b"OKAY" and "Error" not in text and "Exception" not in text:
        # "Starting: Intent {...}" 正常启动；"Warning: Activity not started, intent has been delivered..." = 已在栈顶
        ok = ("Starting:" in text) or ("Activity not started" in text)
    return ok, snippet


def probe_foreground(serial):
    """探测平板前台窗口/锁屏/亮屏。返回 (focus, keyguard, awake)；探测失败对应项为 None。
    设备端输出示例：
        mCurrentFocus=Window{26f5003 u0 com.wb.monitor/com.wb.monitor.MainActivity}
        mAwake=true mScreenOnEarly=true mScreenOnFully=true
        isKeyguardShowing=false
    """
    st, out = adb_shell(serial, 'dumpsys window | grep -E "mCurrentFocus|isKeyguardShowing|mAwake="')
    if st != b"OKAY" or not out:
        return None, None, None
    focus, keyguard, awake = None, None, None
    for line in out.splitlines():
        line = line.strip()
        if "mCurrentFocus=" in line:
            m = re.search(r"mCurrentFocus=Window\{[^}]*\s(u0\s+[^}]+?)\}", line)
            if m:
                focus = " ".join(m.group(1).split())
            elif "mCurrentFocus=null" in line:
                focus = "null"
        if "isKeyguardShowing=" in line:
            keyguard = "isKeyguardShowing=true" in line
        if "mAwake=" in line:
            awake = "mAwake=true" in line
    return focus, keyguard, awake


def launch_dashboard(serial, info=None, now=None):
    """连接电脑后自动启用：映射端口 → 唤醒 → 拉起监控 App"""
    if info is None:
        info = {}
    if now is None:
        now = time.time()
    ensure_reverse(serial)
    adb_shell(serial, "input keyevent KEYCODE_WAKEUP")
    time.sleep(0.25)
    adb_shell(serial, "wm dismiss-keyguard")
    ok, snippet = start_activity(serial)
    info["launched_at"] = now
    info["last_start_at"] = now
    info["launch_tries"] = info.get("launch_tries", 0) + 1
    info["launch_ok"] = ok
    if info["launch_tries"] == 1:
        if ok:
            log("device connected: %s -> dashboard launched (%s)" % (serial, snippet))
        else:
            log("device connected: %s -> dashboard launch FAILED (%s), will retry" % (serial, snippet))
    else:
        log("dashboard launch retry %d %s: %s (%s)" % (
            info["launch_tries"], "ok" if ok else "FAILED", serial, snippet))
    return ok


def relaunch_for_reverse(serial, info, now):
    """reverse 映射丢失后刚重建成功 → 补拉一次监控 App。
    目的：USB/adb 抖动导致隧道断掉时平板 WebView 可能已因断连自动退出，重建后要能自动回到面板。
    节流：距上次 am start 不足 REVERSE_RELAUNCH_THROTTLE 秒则跳过（避免和设备刚插入时的 launch_dashboard 重复）。"""
    since_last = now - info.get("last_start_at", 0.0)
    if since_last < REVERSE_RELAUNCH_THROTTLE:
        log("reverse re-created: %s -> relaunch throttled (last am start %.1fs ago < %.0fs)"
            % (serial, since_last, REVERSE_RELAUNCH_THROTTLE))
        return False
    adb_shell(serial, "input keyevent KEYCODE_WAKEUP")
    adb_shell(serial, "wm dismiss-keyguard")
    ok, snippet = start_activity(serial)
    info["launched_at"] = now
    info["last_start_at"] = now
    info["launch_tries"] = info.get("launch_tries", 0) + 1
    info["launch_ok"] = ok
    log("reverse re-created: %s -> dashboard relaunch %s (%s)" % (serial, "ok" if ok else "FAILED", snippet))
    return ok


def maybe_foreground_fallback(serial, info, now):
    """前台兜底：只在设备连接后的前 FALLBACK_WINDOW 秒内生效。
    设备仍连着但前台不是 com.wb.monitor（App 被系统清理/自己退出/被别的窗口盖住）时补拉一次：
      · 锁屏、息屏、焦点在锁屏/通知栏/屏保 → 不拉
      · 每次连接最多补拉一次；窗口期过后不再打扰（用户主动切到别的 App 不会被反复拉起）
    """
    if info.get("fallback_used") or now < info.get("next_fg_check", 0.0):
        return
    if now > info["connected_at"] + FALLBACK_WINDOW:
        return
    info["next_fg_check"] = now + FG_CHECK_INTERVAL
    info["fg_checks"] = info.get("fg_checks", 0) + 1
    focus, keyguard, awake = probe_foreground(serial)
    if focus is None and keyguard is None and awake is None:
        return  # 探测失败（transport 抖动/设备忙），下一轮再试
    if focus and (PKG + "/") in focus:
        return  # 正常在前台
    low = (focus or "").lower()
    locked = (keyguard is not False) or (awake is not True) or (not focus) or focus == "null" \
        or any(t in low for t in _LOCK_FOCUS_TAGS)
    if locked:
        log("foreground check: %s not in foreground (focus=%s) but locked/off (keyguard=%s awake=%s) -> skip"
            % (serial, focus, keyguard, awake))
        return
    info["fallback_used"] = True
    log("foreground fallback: %s not in foreground (focus=%s, keyguard=%s, awake=%s) -> relaunch once"
        % (serial, focus, keyguard, awake))
    ok, snippet = start_activity(serial)
    info["launched_at"] = now
    info["last_start_at"] = now
    info["launch_tries"] = info.get("launch_tries", 0) + 1
    info["launch_ok"] = ok
    log("foreground fallback relaunch %s: %s (%s)" % ("ok" if ok else "FAILED", serial, snippet))


def notify_ext_device(connected):
    """把平板连接状态告诉扩展模块（副屏在断开时自动回收虚拟显示器等）"""
    try:
        import pc_ext
        pc_ext.notify_device(connected)
        names = []
        try:
            for name, m in getattr(pc_ext, "_modules", {}).items():
                if m and callable(getattr(m, "on_device", None)):
                    names.append(name)
        except Exception:
            pass
        log("ext device state -> %s (on_device: %s)" % (bool(connected), ", ".join(names) or "none"))
    except Exception:
        log("ext device state -> %s FAILED:\n%s" % (bool(connected), traceback.format_exc()))


class Linker(object):
    """连接联动状态机。与网络/时钟解耦（adb 函数都是模块级可替换，tick 可传入 now），便于离线自测。"""

    def __init__(self, clock=None):
        self.clock = clock or time.time   # 可注入时钟（离线自测用假时钟）
        self.conns = {}          # serial -> 连接上下文（只有"已确认连接"的设备才在里面）
        self.absent_since = {}   # serial -> 首次发现不在 device 状态的时间（断开去抖）
        self.last_states = None
        self.was_connected = False
        self.last_beat = self.clock()
        self.last_adb_try = 0.0
        self.adb_down_since = None
        self.adb_lost = False      # adb 失联超过宽限期后置 True：持续按"无设备"处理直到 adb 恢复

    def _acquire_states(self, now):
        """返回 (states, adb_ok)。adb 不可达时负责节流拉起 + 宽限判断；宽限期内返回 (None, False) 保持现状。"""
        states = device_states()
        if states is None:
            if self.adb_down_since is None:
                self.adb_down_since = now
                self.adb_lost = False
                log("adb server unreachable; keeping state for up to %.0fs grace" % ADB_LOST_GRACE)
            if now - self.last_adb_try > ADB_RETRY_INTERVAL:
                self.last_adb_try = now
                if ensure_adb_server():
                    states = device_states()
                now = self.clock()   # ensure_adb_server 里 adb.exe start-server 可能阻塞数秒，刷新时钟
            if states is None:
                if not self.adb_lost and now - self.adb_down_since >= ADB_LOST_GRACE:
                    self.adb_lost = True
                    log("adb server unreachable for %.1fs (>%.0fs grace) -> treat all devices as disconnected"
                        % (now - self.adb_down_since, ADB_LOST_GRACE))
                if self.adb_lost:
                    return {}, True      # 持续按"没有设备"处理（走正常断开去抖），直到 adb 恢复
                return None, False
        if self.adb_down_since is not None:
            log("adb server recovered after %.1fs" % (now - self.adb_down_since))
            self.adb_down_since = None
            self.adb_lost = False
        return states, True

    def tick(self, now=None):
        if now is None:
            now = self.clock()
        states, adb_ok = self._acquire_states(now)
        if not adb_ok:
            return
        now = self.clock()   # 刷新时钟：_acquire_states 可能阻塞过（去抖/宽限计时都以观测时刻为准）
        cur = {s for s, st in states.items() if st == "device"}
        if states != self.last_states:
            log("adb states: %r" % (states,))
            self.last_states = states

        # ---- 已连接 / 新接入的设备 ----
        for s in sorted(cur):
            info = self.conns.get(s)
            if info is None:
                info = {"connected_at": now, "launched_at": now, "launch_tries": 0, "launch_ok": False,
                        "fallback_used": False, "next_fg_check": 0.0, "fg_checks": 0}
                self.conns[s] = info
                self.absent_since.pop(s, None)
                launch_dashboard(s, info, now=now)
                info["next_fg_check"] = info["launched_at"] + FG_RELAUNCH_MIN
                continue

            if s in self.absent_since:
                # 断开宽限期内又回来了 → 抖动，不算断开
                gone_for = now - self.absent_since.pop(s)
                log("device back online: %s (absent %.1fs < %.1fs debounce, jitter ignored)"
                    % (s, gone_for, DISCONNECT_DEBOUNCE))

            if not info["launch_ok"] and info["launch_tries"] < MAX_LAUNCH_TRIES and now - info["launched_at"] >= 2.5:
                ok, snippet = start_activity(s)
                info["launched_at"] = now
                info["last_start_at"] = now
                info["launch_tries"] += 1
                info["launch_ok"] = ok
                log("dashboard launch retry %d %s: %s (%s)" % (
                    info["launch_tries"], "ok" if ok else "FAILED", s, snippet))
                if ok:
                    info["next_fg_check"] = now + FG_RELAUNCH_MIN

            rev = ensure_reverse(s)
            if rev == "recreated":
                # reverse 丢失后刚重建：WebView 可能已因断连自动退出 → 补拉一次（≥3s 节流）
                relaunch_for_reverse(s, info, now)
            elif rev == "fail":
                log("reverse mapping missing and could not be re-created: %s" % s)

            if info["launch_ok"]:
                maybe_foreground_fallback(s, info, now)

        # ---- 断开检测（去抖）----
        for s in list(self.conns.keys()):
            if s in cur:
                continue
            since = self.absent_since.get(s)
            if since is None:
                self.absent_since[s] = now
                log("device absent: %s (state=%s), waiting %.1fs debounce"
                    % (s, states.get(s, "gone"), DISCONNECT_DEBOUNCE))
                continue
            if now - since >= DISCONNECT_DEBOUNCE:
                log("device disconnected: %s (absent %.1fs)" % (s, now - since))
                self.conns.pop(s, None)
                self.absent_since.pop(s, None)

        connected = bool(self.conns)
        if connected != self.was_connected:
            self.was_connected = connected
            notify_ext_device(connected)

        if now - self.last_beat > 60:
            self.last_beat = now
            log("heartbeat: states=%r linked=%s" % (states, sorted(self.conns)))


def main():
    threading.Thread(target=pc_agent.main, daemon=True).start()
    ensure_adb_server()
    log("=== monitor service started (socket mode) ===")
    linker = Linker()
    while True:
        try:
            linker.tick()
        except Exception:
            log("loop error:\n" + traceback.format_exc())
        time.sleep(POLL)


if __name__ == "__main__":
    main()
