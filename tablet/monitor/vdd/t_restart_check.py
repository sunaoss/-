# -*- coding: utf-8 -*-
"""新 pid 冒烟：start×3（幂等）+ stop + 最终 status。仅标准库。用法: python t_restart_check.py [port]"""
import http.client
import json
import sys
import time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8765


def api(method, path, body=None, timeout=30):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        data = json.dumps(body).encode() if body is not None else None
        c.request(method, path, body=data, headers={"Content-Type": "application/json"} if data else {})
        r = c.getresponse()
        txt = r.read().decode("utf-8", "replace")
        try:
            return r.status, json.loads(txt), txt
        except Exception:
            return r.status, None, txt
    finally:
        c.close()


def timed(method, path, body=None):
    t0 = time.time()
    code, d, txt = api(method, path, body)
    return code, d, txt, time.time() - t0


code, d, txt = api("GET", "/api/screen/status")
print("0) status -> %s ok=%s active=%s error=%s" % (code, d.get("ok"), d.get("active"), d.get("error")))
for i in (1, 2, 3):
    code, d, txt, dt = timed("POST", "/api/screen/start")
    print("start#%d -> %s ok=%s active=%s mode=%s rect=%s position_ok=%s fps=%s in %.2fs" % (
        i, code, d.get("ok"), d.get("active"), d.get("mode"), d.get("rect"), d.get("position_ok"), d.get("fps"), dt))
code, d, txt, dt = timed("POST", "/api/ping")
print("ping -> %s in %.1f ms" % (code, dt * 1000))
code, d, txt, dt = timed("POST", "/api/screen/stop")
print("stop#1 -> %s ok=%s active=%s viewers=%s error=%s in %.2fs" % (
    code, d.get("ok"), d.get("active"), d.get("viewers"), d.get("error"), dt))
time.sleep(0.3)
code, d, txt, dt = timed("POST", "/api/screen/stop")
print("stop#2(幂等) -> %s ok=%s active=%s in %.2fs" % (code, d.get("ok"), d.get("active"), dt))
code, d, txt = api("GET", "/api/screen/status")
print("final status:", json.dumps(d, ensure_ascii=False))
