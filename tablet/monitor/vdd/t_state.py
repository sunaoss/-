import os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
import screen_bridge as sb, dxcam
sb._ensure_dpi_aware()
print("monitors:", sb._monitors(), "SM_CMONITORS:", sb._user32.GetSystemMetrics(80))
print("active parsec:", [(d["name"], d["flags"]) for d in sb._display_devices() if "parsec" in d["string"].lower() and d["flags"] & 1])
print("modes:", [(d["name"], sb._display_mode(d["name"])) for d in sb._display_devices() if "parsec" in d["string"].lower() and d["flags"] & 1])
print(dxcam.output_info())
