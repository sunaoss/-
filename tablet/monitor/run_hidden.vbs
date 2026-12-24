' 无窗口启动 NEXUS 监控看门狗（供开机启动/启动文件夹调用）
' 看门狗 watchdog_loop.py 会再拉起 monitor_service.py，并在服务意外退出后自动重启
Set sh = CreateObject("WScript.Shell")
sh.Run """C:\Users\ao'ao'ao'ao'ao'\AppData\Local\Programs\Python\Python313\python.exe"" ""D:\tengxun\2026-12-23-23-53-03\tablet\monitor\watchdog_loop.py""", 0, False
