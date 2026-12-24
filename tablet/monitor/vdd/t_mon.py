import os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
import screen_bridge as sb
sb._ensure_dpi_aware()
while True:
    ms = sb._monitors()
    act = [d["name"] for d in sb._display_devices() if "parsec" in d["string"].lower() and d["flags"] & 1]
    mode = sb._display_mode(act[0]) if act else None
    print("%s monitors=%d %s parsec_active=%s mode=%s" % (time.strftime("%H:%M:%S"), len(ms), [(m["rect"], m["primary"]) for m in ms], act, mode), flush=True)
    if len(sys.argv) > 1 and sys.argv[1] == "watch":
        time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 2.0)
    else:
        break
