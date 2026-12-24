# -*- coding: utf-8 -*-
import http.client, json, re, sys

H = "127.0.0.1"; P = 8765

def req(method, path, body=None, headers=None, timeout=15):
    c = http.client.HTTPConnection(H, P, timeout=timeout)
    try:
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse(); data = r.read()
        return r.status, dict((k.lower(), v) for k, v in r.getheaders()), data
    except Exception as e:
        return None, {}, repr(e).encode()
    finally:
        c.close()

def show(tag, s, h, d, n=110):
    ct = h.get("content-type", "")
    txt = d[:n].decode("utf-8", "replace").replace("\n", " ")
    print("  %-46s -> %s ct=%s len=%d | %s" % (tag, s, ct, len(d), txt))

print("== status ==")
s, h, d = req("GET", "/api/screen/status"); print(d.decode("utf-8", "replace"))

print("== apps ==")
s, h, d = req("GET", "/api/apps"); j = json.loads(d); apps = j.get("apps", [])
ids = [a["id"] for a in apps]
print("apps:", s, "ok", j.get("ok"), "n", len(apps), "ts", type(j.get("ts")).__name__,
      "all_hex8", all(re.fullmatch(r"[0-9a-f]{8}", i) for i in ids), "unique", len(set(ids)) == len(ids))
print("  sample:", [(a["name"], a["id"], a["source"]) for a in apps[:8]])
print("  noise:", [a["name"] for a in apps if re.search(r"卸载|uninstall|帮助|help|readme|官网|许可|license|网站", a["name"], re.I)])
print("  suffix names:", [a["name"] for a in apps if re.search(r"\.(lnk|url|exe|appref-ms)$", a["name"], re.I)])
good = ids[0] if ids else "00000000"
s, h, d = req("GET", "/api/app/icon?id=" + good)
print("icon good %s:" % good, s, h.get("content-type"), len(d), "png", d[:8] == b"\x89PNG\r\n\x1a\n")
for bad in ["../pc_agent.py", "..%2F..%2Fpc_agent.py", "ABCDEF12", "zzzz", "deadbeef", "",
            "a1b2c3d4/../../pc_agent.py", "C:\\Windows\\win.ini", "%2e%2e%2fpc_agent.py", "00000000"]:
    s, h, d = req("GET", "/api/app/icon?id=" + bad)
    print("  icon bad %-34r -> %s ct=%s len=%d png=%s body=%r" % (bad, s, h.get("content-type"), len(d), d[:4] == b"\x89PNG", d[:40]))

print("== launch negatives ==")
cases = [b'{"id":"deadbeef"}', b'{"id":"C:\\\\Windows\\\\System32\\\\calc.exe"}', b'{"id":"a1b2c3d4 & calc.exe"}',
         b'{"id":"a1b2c3d4; start calc"}', b'{}', b'', b'not json', b'["x"]', b'{"id":12345}', b'{"id":null}',
         b'{"id":"' + good.encode() + b'","cmd":"calc"}']
for b in cases:
    s, h, d = req("POST", "/api/launch", body=b, headers={"Content-Type": "application/json"})
    show(repr(b[:44]), s, h, d)

print("== weather ==")
import time
t0 = time.time(); s, h, d = req("GET", "/api/weather", timeout=20); dt = time.time() - t0
j = json.loads(d)
print("weather:", s, "%.2fs" % dt, "ok", j.get("ok"), "city", j.get("city"), "region", j.get("region"), "temp", j.get("temp"),
      "feels", j.get("feels"), "code", j.get("code"), "desc", j.get("desc"), "icon", j.get("icon"), "hum", j.get("humidity"),
      "wind", j.get("wind"), "wind_dir", j.get("wind_dir"), "src", j.get("source"), "stale", j.get("stale"))
print("  daily:", [(x.get("date"), x.get("week"), x.get("code"), x.get("desc"), x.get("icon"), x.get("tmax"), x.get("tmin")) for x in j.get("daily", [])])
t0 = time.time(); s, h, d = req("GET", "/api/weather"); dt2 = time.time() - t0
print("  second call %.3fs cc=%s" % (dt2, h.get("cache-control")))

print("== input (inactive-safe probes) ==")
s, h, d = req("POST", "/api/input", body=b"", headers={"Content-Type": "application/json"}); show("empty body", s, h, d)
s, h, d = req("POST", "/api/input", body=b'{"t":"tap","x":0.5,"y":0.5}', headers={"Content-Type": "application/json"}); show("tap small (409 if inactive)", s, h, d)
s, h, d = req("POST", "/api/input", body=b"x" * 5000, headers={"Content-Type": "application/json"}); show("oversize 5000B", s, h, d)
s, h, d = req("POST", "/api/input", body=b'{"t":"bogus","x":0.5,"y":0.5}', headers={"Content-Type": "application/json"}); show("unknown t (small)", s, h, d)

print("== method/path errors ==")
for m, p in [("GET", "/api/input"), ("GET", "/api/screen/start"), ("GET", "/api/screen/stop"), ("GET", "/api/launch"),
             ("POST", "/screen.mjpg"), ("POST", "/api/apps"), ("POST", "/api/weather"), ("POST", "/api/app/icon"),
             ("GET", "/api/nope"), ("POST", "/api/nope"), ("GET", "/screen.mjpg2"), ("DELETE", "/api/apps")]:
    s, h, d = req(m, p, body=b"{}" if m in ("POST", "PUT", "DELETE") else None)
    show(m + " " + p, s, h, d)
