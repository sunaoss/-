# -*- coding: utf-8 -*-
"""轻量自测（无网络、无生命周期）：/api/screen/quality 的 413/400/200 分支 + status 新字段。
用桩 Handler 直接调 sb._handle_quality / sb._quality_view / sb._status_view，不起 HTTP 服务、不碰 8765。
用法: python vdd/t_quality_api.py"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MON = os.path.dirname(HERE)
sys.path.insert(0, MON)
os.chdir(MON)
import screen_bridge as sb  # noqa: E402


class Stub(object):
    def __init__(self, content_length=None):
        self.headers = {} if content_length is None else {"Content-Length": str(content_length)}
        self.close_connection = False
        self.out = []

    def _send(self, code, body, ctype):
        self.out.append((int(code), body.decode("utf-8", "replace"), ctype))


def call(body, cl=None):
    h = Stub(cl if cl is not None else len(body))
    sb._handle_quality(h, body)
    code, txt, _ct = h.out[-1]
    try:
        d = json.loads(txt)
    except Exception:
        d = {"_raw": txt}
    return code, d


print("== GET /api/screen/quality（初始默认应为 high）")
print(json.dumps(sb._quality_view(), ensure_ascii=False))

print("== POST 合法值")
for mode in ("mid", "low", "auto", "high"):
    code, d = call(json.dumps({"mode": mode}).encode())
    print("  mode=%-5s -> %s ok=%s mode=%s tier=%s frame=%sx%s q=%s" % (
        mode, code, d.get("ok"), d.get("mode"), d.get("tier"), d.get("frame_w"), d.get("frame_h"), d.get("jpeg_q")))

print("== POST 非法值 -> 400")
for label, body in (("非法字符串", b'{"mode":"ultra"}'), ("缺 mode", b"{}"), ("非字符串", b'{"mode":123}'),
                    ("坏 JSON", b"{bad"), ("非对象", b"[1,2]")):
    code, d = call(body)
    print("  %-8s -> %s ok=%s error=%s available=%s" % (label, code, d.get("ok"), d.get("error"), d.get("available")))

print("== body 超限 -> 413")
big = b'{"mode":"high","pad":"' + b"x" * (sb.MAX_BODY + 16) + b'"}'
code, d = call(big, len(big))
print("  %d 字节 -> %s ok=%s error=%s" % (len(big), code, d.get("ok"), d.get("error")))
code, d = call(b'{"mode":"high"}', sb.MAX_BODY + 1)
print("  Content-Length=%d（声明超限） -> %s ok=%s error=%s" % (sb.MAX_BODY + 1, code, d.get("ok"), d.get("error")))

print("== status 新字段（当前进程无会话，应为默认/零值且不抛异常）")
st = sb._status_view()
print(json.dumps({k: st.get(k) for k in ("ok", "active", "fps", "viewers", "capturing", "fps_actual",
                                         "quality_mode", "quality_tier", "frame_w", "frame_h", "jpeg_q",
                                         "cursor_drawn", "kbps")}, ensure_ascii=False))
print("== 内部错误视图字段完整性")
ie = sb._internal_error_view()
print(json.dumps({k: ie.get(k) for k in ("quality_mode", "quality_tier", "frame_w", "frame_h", "jpeg_q",
                                         "cursor_drawn", "kbps")}, ensure_ascii=False))
print("== done")
sys.stdout.flush()
os._exit(0)
