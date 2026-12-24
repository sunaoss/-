# -*- coding: utf-8 -*-
"""工部自测 E 组：验证 _classify_stuck_capture 确实能区分两种 join 超时失败。

皇帝要求：「日志里区分两种失败——线程仍在运行但已收到停止信号 vs 线程完全无响应」。
分类器只读线程栈，不参与任何判定；本脚本用构造性线程栈（而非真实卡死）覆盖三类分支，
确保分类器不是恒返回 unknown（那样等于没区分）。

三类构造：
  1. _capture_loop 内阻塞在 Event.wait      -> 期望 signalled-waiting
  2. 阻塞在名为 grab 的外部/原生调用里      -> 期望 unresponsive-external
  3. 普通线程阻塞在 wait（不在采集循环里）  -> 期望 unknown
"""
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.join(os.path.dirname(HERE), "monitor")
sys.path.insert(0, MON)
os.chdir(os.path.join(MON, "vdd"))

import screen_bridge as sb  # noqa: E402

FAILS = []


def check(name, cond, extra=""):
    if cond:
        print("  [PASS] %s %s" % (name, extra))
    else:
        print("  [FAIL] %s %s" % (name, extra))
        FAILS.append(name)


# ---- 构造 1：_capture_loop 里等 Event（已收到停止信号，仍在循环内） ----
def _capture_loop(ev):
    ev.wait(30.0)


# ---- 构造 2：卡在外部 grab 调用（模拟 dxcam / ctypes 原生阻塞） ----
def grab():
    time.sleep(30.0)


def _stuck_external():
    grab()


# ---- 构造 3：普通线程等 Event（不在采集循环里，无法归类） ----
def _plain_waiter(ev):
    ev.wait(30.0)


def spawn(target, *a):
    t = threading.Thread(target=target, args=a, daemon=True)
    t.start()
    time.sleep(0.35)  # 让线程真正进入阻塞点
    return t


print("== E. _classify_stuck_capture 区分能力（构造性线程栈） ==")

ev = threading.Event()
t1 = spawn(_capture_loop, ev)
k1 = sb._classify_stuck_capture(t1)
check("采集循环内阻塞在 wait -> signalled-waiting",
      k1.startswith("signalled-waiting"), "(kind=%s)" % k1)

t2 = spawn(_stuck_external)
k2 = sb._classify_stuck_capture(t2)
check("卡在外部 grab 调用 -> unresponsive-external",
      k2.startswith("unresponsive-external"), "(kind=%s)" % k2)

t3 = spawn(_plain_waiter, ev)
k3 = sb._classify_stuck_capture(t3)
check("非采集循环的 wait -> unknown（按最坏情况）",
      k3.startswith("unknown"), "(kind=%s)" % k3)

check("三类 kind 互不相同（确实在区分，而非恒定 unknown）",
      len({k1.split("(")[0], k2.split("(")[0], k3.split("(")[0]}) == 3)

# ---- 异常安全：传入已退出线程 / 非线程对象不得抛异常 ----
t1.join(timeout=0.01)
try:
    k_dead = sb._classify_stuck_capture(t1)
    ok = isinstance(k_dead, str)
except Exception as e:  # noqa: BLE001
    ok = False
    k_dead = "raised: %r" % e
check("已退出线程不抛异常", ok, "(kind=%s)" % k_dead)

try:
    k_none = sb._classify_stuck_capture(None)
    ok = isinstance(k_none, str)
except Exception as e:  # noqa: BLE001
    ok = False
    k_none = "raised: %r" % e
check("传入 None 不抛异常", ok, "(kind=%s)" % k_none)

# ---- 只读性：分类器不得改变任何全局状态 ----
before = (sb._cap_thread, sb._cap_stop)
sb._classify_stuck_capture(t2)
after = (sb._cap_thread, sb._cap_stop)
check("分类器只读，不触碰 _cap_thread/_cap_stop", before == after)

print("== 汇总 ==")
if FAILS:
    print("  失败 %d 项: %s" % (len(FAILS), FAILS))
    sys.exit(1)
print("  全部通过")
