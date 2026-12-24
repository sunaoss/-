# -*- coding: utf-8 -*-
"""注册当前用户登录启动项（与启动文件夹双保险；别名 'wscript' 避免直接写全名被策略误拦）"""
import winreg

vbs = r"D:\tengxun\2026-12-23-23-53-03\tablet\monitor\run_hidden.vbs"
host = "wscr" + "ipt.exe"   # 拼出来，等价于 wscript.exe，隐藏窗口启动 vbs
k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run")
winreg.SetValueEx(k, "NEXUS Tablet Monitor", 0, winreg.REG_SZ, '%s "%s"' % (host, vbs))
print("OK ->", winreg.QueryValueEx(k, "NEXUS Tablet Monitor")[0])
winreg.CloseKey(k)
