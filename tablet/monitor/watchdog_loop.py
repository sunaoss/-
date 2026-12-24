# -*- coding: utf-8 -*-
"""NEXUS 常驻看门狗：
  - 启动后立刻确认 127.0.0.1:8765 是否在监听；不在就马上拉起 monitor_service.py
    （开机/登录场景不再等 10 秒，尽量让平板一插上就看到面板）
  - 之后每 2 秒巡检：连续 10 秒没有服务（崩溃/被杀）才重启，避免误判
  - 拉起服务统一走 WMI 隐藏创建（本环境常驻 python 用 subprocess 起子进程偶尔 rc=5）
  - 用 127.0.0.1:8766 作为单实例锁，重复启动（计划任务+启动文件夹+注册表）会直接退出
"""
import os
import socket
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nexus_launch  # noqa: E402

LOG = os.path.join(HERE, "watchdog.log")
FIRST_BOOT_GRACE = 14   # 刚拉起服务后最多等它冷启动绑定端口的时间
CRASH_GRACE = 10        # 运行中服务消失多久才重启


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + msg + "\n")
    except Exception:
        pass


def port_open():
    try:
        with socket.create_connection(("127.0.0.1", 8765), timeout=1.5):
            return True
    except Exception:
        return False


def main():
    # 单实例锁：绑定 8766，失败说明已有看门狗在跑
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 8766))
        lock.listen(1)
    except OSError:
        return 0
    log("watchdog loop started (pid=%d)" % os.getpid())
    down_since = None       # 服务不在的起始时间
    last_launch = 0.0       # 上次拉起服务的时间
    boot_pending = True     # 首次启动是否尚未拉起过服务
    while True:
        try:
            up = port_open()
            if up:
                if boot_pending:
                    boot_pending = False
                    log("service is up")
                down_since = None
            elif boot_pending:
                # 刚启动（开机/登录）：立即拉起，不等待
                boot_pending = False
                t0 = time.time()
                pid, how = nexus_launch.launch_service()
                last_launch = time.time()
                log("boot launch -> pid=%s via %s (%.2fs)" % (pid, how, time.time() - t0))
                down_since = time.time()
            else:
                if down_since is None:
                    down_since = time.time()
                # 刚拉起过的冷启动窗口给足 14 秒；运行中掉线 10 秒就重启
                grace = FIRST_BOOT_GRACE if time.time() - last_launch < 30 else CRASH_GRACE
                if time.time() - down_since >= grace:
                    t0 = time.time()
                    pid, how = nexus_launch.launch_service()
                    last_launch = time.time()
                    log("service down -> launched pid=%s via %s (%.2fs)" % (pid, how, time.time() - t0))
                    down_since = time.time()
            time.sleep(1.0 if boot_pending or down_since else 2.5)
        except Exception as e:
            log("watchdog error: %r" % (e,))
            time.sleep(3)


if __name__ == "__main__":
    sys.exit(main())
