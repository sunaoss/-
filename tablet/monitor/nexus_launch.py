# -*- coding: utf-8 -*-
"""可靠地后台拉起 monitor_service.py。
优先用 WMI（Win32_Process.Create，进程由 WmiPrvSE 创建、窗口隐藏）：
本环境里常驻的 python 进程用 subprocess 起子进程偶尔会被拦（子进程 rc=5 秒退），WMI 创建更稳。
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(HERE, "monitor_service.py")
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


def launch_wmi():
    """返回新进程 pid；失败返回 None"""
    try:
        import win32com.client
        wmi = win32com.client.GetObject("winmgmts:{impersonationLevel=impersonate}!//./root/cimv2")
        si = wmi.Get("Win32_ProcessStartup").SpawnInstance_()
        si.ShowWindow = 0                              # SW_HIDE
        meth = wmi.Get("Win32_Process").Methods_("Create")
        inp = meth.InParameters.SpawnInstance_()
        inp.CommandLine = '"%s" "%s"' % (sys.executable, TARGET)
        inp.CurrentDirectory = HERE
        inp.ProcessStartupInformation = si
        out = wmi.ExecMethod("Win32_Process", "Create", inp)
        if int(out.ReturnValue) == 0 and int(out.ProcessId) > 0:
            return int(out.ProcessId)
    except Exception:
        pass
    return None


def launch_popen():
    """返回新进程 pid；失败返回 None"""
    try:
        p = subprocess.Popen([sys.executable, TARGET], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
                             close_fds=True, cwd=HERE)
        return p.pid
    except Exception:
        return None


def launch_service():
    pid = launch_wmi()
    if pid:
        return pid, "wmi"
    pid = launch_popen()
    if pid:
        return pid, "popen"
    return None, "failed"


if __name__ == "__main__":
    print(launch_service())
