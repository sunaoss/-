# -*- coding: utf-8 -*-
import re, sys, io

BASE = r"D:/tengxun/2026-12-23-23-53-03/tablet/docs/baseline_p0_dashboard.html"
NEW = r"D:/tengxun/2026-12-23-23-53-03/tablet/monitor/dashboard.html"
b = io.open(BASE, encoding="utf-8").read()
n = io.open(NEW, encoding="utf-8").read()

def ids(s):
    return re.findall(r'id="([^"]+)"', s)

bids = ids(b); nids = ids(n)
from collections import Counter
bc = Counter(bids); nc = Counter(nids)
print("baseline ids:", len(bids), "unique", len(bc), "| new ids:", len(nids), "unique", len(nc))
print("baseline id count changes in new:")
for k in sorted(bc):
    print("  %-12s base=%d new=%d %s" % (k, bc[k], nc.get(k, 0), "MISSING" if nc.get(k, 0) == 0 else ("changed" if nc.get(k, 0) != bc[k] else "")))

# strip comments for link scan
def strip_comments(s):
    s = re.sub(r"<!--.*?-->", "", s, flags=re.S)
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    return s
nb = strip_comments(n)
print("\nexternal-link scan (new, comments stripped):")
pats = [r'https?://', r'src\s*=\s*["\']\s*//', r'href\s*=\s*["\']\s*//', r'url\(\s*["\']?\s*(?:https?:)?//', r'@import', r'srcset', r'data-src', r'poster\s*=', r'fetch\(\s*["\']\s*https?://', r'new\s+WebSocket\(\s*["\']\s*wss?://', r'EventSource', r'fonts\.googleapis', r'cdn(js|jsdelivr|unpkg)?\.', r'use\.(typekit|fontawesome)', r'@font-face']
for p in pats:
    ms = list(re.finditer(p, nb, flags=re.I))
    print("  %-55s hits=%d %s" % (p, len(ms), [nb[max(0,m.start()-30):m.start()+50].replace("\n"," ")[:80] for m in ms[:3]]))
print("  raw 'http' occurrences anywhere (incl. comments/text):", len(re.findall(r'https?://', n)))

print("\nendpoint usage in new:")
for ep in ["/api/stats", "/api/screen/status", "/api/screen/start", "/api/screen/stop", "/screen.mjpg", "/api/input", "/api/apps", "/api/app/icon", "/api/launch", "/api/weather", "/api/ping"]:
    print("  %-24s %d" % (ep, len(re.findall(re.escape(ep), n))))

print("\nkey behaviors grep:")
for kw in ["pointerdown", "pointermove", "pointerup", "pointercancel", "setPointerCapture", "touch-action", "keepalive",
           "visibilitychange", "blur", "pagehide", "550", "6", "button", "right", "wheel", "dy", "translateX", "100vw", "0.35s",
           "overflow: hidden", "overflow:hidden", "object-fit", "contain", "错误", "重试", "返回监控", "副屏未就绪", "requestAnimationFrame", "cancelAnimationFrame",
           "setInterval", "5000", "300000", "8", "lost", "innerHTML", "textContent", "createElement", "escapeHtml", "页面", "软", "‹ 副屏", "软件 ›"]:
    cnt = len(re.findall(re.escape(kw), n))
    print("  %-24s %d" % (kw, cnt))
