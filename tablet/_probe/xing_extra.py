# -*- coding: utf-8 -*-
"""刑部独立验收（第五部分）：追加两项 —— _reap_stale_capture 与 _classify_stuck_capture。

复验基准：screen_bridge.py mtime 2026-12-24 23:13:28 / 130,035B / 3010 行 /
md5 6ae6f7bce87406fd71f73c93d4f20ad1
不修改任何生产代码。
"""
import inspect
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.join(os.path.dirname(HERE), "monitor")
sys.path.insert(0, MON)
os.chdir(os.path.join(MON, "vdd"))

import screen_bridge as sb          # noqa: E402

FAILED = []


def check(name, cond, extra=""):
    print("  [%s] %s %s" % ("PASS" if cond else "FAIL", name, extra))
    if not cond:
        FAILED.append(name)


def reset():
    sb._cap_thread = None
    sb._cap_stop = None


print("== G. 追加 1：_reap_stale_capture 正确性 ==")

# G1 无残留 -> 直接 True 且清引用
sb._cap_thread = None
sb._cap_stop = None
check("无残留线程：返回 True", sb._reap_stale_capture() is True)

# G2 慢退出线程（收到信号后 0.4s 才退）-> 二次回收成功、引用已清
class Slow(threading.Thread):
    def __init__(self, ev):
        threading.Thread.__init__(self, name="xing-slow", daemon=True)
        self.ev = ev

    def run(self):
        self.ev.wait(30.0)
        time.sleep(0.4)


ev = threading.Event()
slow = Slow(ev)
slow.start()
sb._cap_thread = slow
sb._cap_stop = ev
t0 = time.time()
ok = sb._reap_stale_capture(timeout=3.0)
el = time.time() - t0
check("慢退出线程：二次回收成功（返回 True，耗时 %.2fs）" % el, ok is True and el < 2.5)
check("慢退出线程：_cap_thread/_cap_stop 已清", sb._cap_thread is None and sb._cap_stop is None)
check("慢退出线程：停止信号确实被重发（ev.is_set()）", ev.is_set())
slow.join(timeout=2.0)

# G3 真卡死线程（无视停止信号）-> 回收失败、引用仍保留
class Stuck(threading.Thread):
    def __init__(self):
        threading.Thread.__init__(self, name="xing-stuck", daemon=True)
        self.go = threading.Event()

    def run(self):
        self.go.wait(60)


stuck = Stuck()
stuck.start()
sb._cap_thread = stuck
sb._cap_stop = threading.Event()
t0 = time.time()
ok2 = sb._reap_stale_capture(timeout=1.0)
el2 = time.time() - t0
check("真卡死线程：二次回收失败（返回 False，耗时 %.2fs）" % el2, ok2 is False and 0.8 <= el2 <= 2.0)
check("真卡死线程：_cap_thread 引用仍保留（不掩盖泄漏）", sb._cap_thread is stuck)
check("真卡死线程：_cap_stop 引用仍保留", sb._cap_stop is not None)

# G4 start() 必须拒绝且不起新会话
called = []
sb._start_locked = lambda: (called.append(1), True)[1]
sb._wait_teardown = lambda timeout=12.0: None
ret = sb.start()
check("真卡死线程：start() 返回 False", ret is False)
check("真卡死线程：start() 未调用 _start_locked", not called)
check("真卡死线程：start() 后 _cap_thread 引用仍在", sb._cap_thread is stuck)
stuck.go.set()
stuck.join(timeout=3.0)
reset()

# G5 自死锁防护：调用者本身就是 _cap_thread -> 不 join 自己，立即返回 False
res = {}


def self_call():
    t0 = time.time()
    res["ok"] = sb._reap_stale_capture(timeout=5.0)
    res["el"] = time.time() - t0


me = threading.Thread(target=self_call, name="xing-self", daemon=True)
sb._cap_thread = me           # _cap_thread 就是即将执行调用的线程本身
sb._cap_stop = threading.Event()
me.start()
me.join(timeout=8.0)
check("自死锁防护：在采集线程自身上下文调用，未卡死（join 在 %.2fs 内返回，alive=%s）"
      % (res.get("el", -1), me.is_alive()), not me.is_alive())
check("自死锁防护：返回 False（交给调用方拒绝）", res.get("ok") is False)
reset()

# G6 唤醒逻辑：线程阻塞在真实 _frame_cond.wait -> 靠 notify_all 才能被唤醒
class CondWaiter(threading.Thread):
    def __init__(self):
        threading.Thread.__init__(self, name="xing-condwait", daemon=True)

    def run(self):
        with sb._frame_cond:
            sb._frame_cond.wait(30.0)      # 一次等待；被唤醒即返回


cw = CondWaiter()
cw.start()
time.sleep(0.3)
sb._cap_thread = cw
ev6 = threading.Event()
sb._cap_stop = ev6
t0 = time.time()
ok6 = sb._reap_stale_capture(timeout=2.0)
el6 = time.time() - t0
check("唤醒逻辑：阻塞在 _frame_cond.wait 的线程被 notify_all 唤醒并回收（返回 True，%.2fs）" % el6,
      ok6 is True and el6 < 1.8)
check("唤醒逻辑：停止信号被重发（ev6.is_set()）", ev6.is_set())
cw.join(timeout=2.0)
reset()

# G7 唤醒逻辑：线程阻塞在 stop_evt.wait -> 靠重发停止信号才能退出
class EvWaiter(threading.Thread):
    def __init__(self, ev):
        threading.Thread.__init__(self, name="xing-evwait", daemon=True)
        self.ev = ev

    def run(self):
        self.ev.wait(30.0)


ev7 = threading.Event()          # 注意：初始未 set，模拟"还没收到停止信号"
ew = EvWaiter(ev7)
ew.start()
time.sleep(0.2)
sb._cap_thread = ew
sb._cap_stop = ev7
t0 = time.time()
ok7 = sb._reap_stale_capture(timeout=2.0)
el7 = time.time() - t0
check("唤醒逻辑：阻塞在 stop_evt.wait 的线程靠重发信号退出（返回 True，%.2fs）" % el7,
      ok7 is True and el7 < 1.8)
ew.join(timeout=2.0)
reset()

print()
print("== H. 追加 2：_classify_stuck_capture 只用于日志 ==")
src = inspect.getsource(sb._classify_stuck_capture)
check("函数体内无 global 声明（不改任何全局状态）", "global " not in src)
check("函数体全包在 try/except 内（异常不外抛）", "except Exception" in src and "return \"unknown(classify-error)\"" in src)

# H1 异常/None/已退出线程都不抛
vals = []
for label, obj in (("None", None), ("已退出线程", threading.Thread()), ("int", 12345),
                   ("str", "x")):
    try:
        vals.append((label, sb._classify_stuck_capture(obj)))
    except Exception as e:
        vals.append((label, "RAISED:%r" % (e,)))
for label, v in vals:
    check("传入 %s 不抛异常（返回 %s）" % (label, v), not str(v).startswith("RAISED"))


class Boom(object):
    @property
    def ident(self):
        raise RuntimeError("boom")


try:
    vb = sb._classify_stuck_capture(Boom())
    check("传入属性访问抛异常的对象：被吞掉（返回 %s）" % vb, str(vb).startswith("unknown"))
except Exception as e:
    check("传入属性访问抛异常的对象：被吞掉", False, "(抛出 %r)" % (e,))


# H2 三类返回值互不相同
def _capture_loop(hold):          # 名字故意叫 _capture_loop，模拟采集线程栈
    hold.wait(30)


def grab(hold):                   # 名字故意叫 grab，模拟卡在 dxcam 外部调用
    hold.wait(30)


def foo(hold):
    hold.wait(30)


def mk(fn, name):
    h = threading.Event()
    t = threading.Thread(target=fn, args=(h,), name=name, daemon=True)
    t.start()
    time.sleep(0.25)
    return t, h


t1, h1 = mk(_capture_loop, "xing-signalled")
t2, h2 = mk(grab, "xing-external")
t3, h3 = mk(foo, "xing-unknown")
v1 = sb._classify_stuck_capture(t1)
v2 = sb._classify_stuck_capture(t2)
v3 = sb._classify_stuck_capture(t3)
print("  实际返回：\n    栈含 _capture_loop+wait -> %s\n    栈含 grab           -> %s\n    其他                -> %s"
      % (v1, v2, v3))
check("signalled-waiting 分支可达", v1.startswith("signalled-waiting"))
check("unresponsive-external 分支可达", v2.startswith("unresponsive-external"))
check("unknown 分支可达", v3.startswith("unknown"))
check("三类返回值互不相同（非恒返回 unknown）",
      len({v1.split("(")[0], v2.split("(")[0], v3.split("(")[0]}) == 3)
for t, h in ((t1, h1), (t2, h2), (t3, h3)):
    h.set()
    t.join(timeout=2.0)

# H3 不修改全局状态
sb._cap_thread = t3
sb._cap_stop = h3
snap = (sb._cap_thread, sb._cap_stop, dict(sb._frame), sb._state.get("active"))
sb._classify_stuck_capture(t3)
sb._classify_stuck_capture(None)
after = (sb._cap_thread, sb._cap_stop, dict(sb._frame), sb._state.get("active"))
check("调用前后 _cap_thread/_cap_stop/_frame/_state.active 均未变", snap == after)
reset()

# H4 仅用于日志：调用点只有两处告警，且返回值只拼进 _log 字符串
import io
lines = io.open(os.path.join(MON, "screen_bridge.py"), encoding="utf-8").read().splitlines()
sites = [(i + 1, l.strip()) for i, l in enumerate(lines) if "_classify_stuck_capture(" in l]
print("  -- 调用点 --")
for ln, txt in sites:
    print("    :%d  %s" % (ln, txt))
nondef = [s for s in sites if not s[1].startswith("def ")]
check("_classify_stuck_capture 仅 1 处定义 + 2 处调用", len(sites) == 3 and len(nondef) == 2)
check("两处调用均位于 _log(...) 告警字符串内（不参与判定）",
      all(("_log(" in lines[ln - 2] or "_log(" in lines[ln - 3] or "% _classify" in txt) for ln, txt in nondef))
# 判定分支里不得出现该函数
judge = [ln for ln, txt in nondef if "if " in txt or "return " in txt or "=" in txt.split("_classify")[0]]
check("该函数返回值未被赋给任何变量/用于条件判断", not judge, "(%s)" % judge)

print()
print("== 汇总 ==")
if FAILED:
    print("  FAIL 项 (%d): %s" % (len(FAILED), FAILED))
    sys.exit(1)
print("  第五部分全部通过")
