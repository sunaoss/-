# -*- coding: utf-8 -*-
"""阶段一自测码流端点：GET /api/screen/selftest

用途（SPEC v3 §6 阶段一 Step 1）：平板 WebView 116 内做**真实码流**解码压测时，
需要一段与生产同规格的 H.264 Annex-B 码流。本模块把它作为只读静态资产吐出来。

设计要点：
- **复用 8765 单端口**，不新增 adb reverse（规避隐患 5：新增端口要同步 ensure_reverse）。
- 放在 pc_ext 扩展层而不是 screen_bridge.py：后者是阶段 0 锁版文件
  （md5 6ae6f7b…），未经重新验收不得动一字。
- 阶段一**不支持 Range**：客户端只能从头整段读。码流资产固定 1920x1200@60。
- 资产缺失时返回 404 + JSON 错误体（不得静默 200 空流，否则压测会得到"0 帧"假数据）。
"""
import json
import os
import sys
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
ASSET = os.path.join(os.path.dirname(_HERE), "assets", "selftest_1920x1200_60.h264")
CTYPE = "video/h264"
CHUNK = 256 * 1024

_lock = threading.Lock()      # 只保护"读到多大/何时算失效"的元数据缓存，不保护发送
_meta = {"mtime": 0.0, "size": 0, "kbps": 0, "frames": 0}


def _probe_meta():
    """读取资产元信息（体积 + 用 Annex-B 切片数估算帧数/码率）。资产不存在返回 None。"""
    try:
        st = os.stat(ASSET)
    except OSError:
        return None
    with _lock:
        if _meta["mtime"] == st.st_mtime and _meta["size"] == st.st_size:
            return dict(_meta, ok=True)
    frames = 0
    with open(ASSET, "rb") as f:
        while True:
            buf = f.read(CHUNK)
            if not buf:
                break
            # 粗略统计 NAL type 1/5 的起始码数量（仅用于展示与自检，不参与解码）
            frames += buf.count(b"\x00\x00\x01")
    kbps = int(st.st_size * 8 / (max(frames, 1) / 60.0) / 1000)
    with _lock:
        _meta.update(mtime=st.st_mtime, size=st.st_size, frames=frames, kbps=kbps)
        return dict(_meta, ok=True)


def _send_404(h, msg):
    # 皇帝裁定 R7②：404 响应体不暴露服务器绝对路径，只给相对路径，避免信息泄露
    body = json.dumps({"ok": False, "error": msg, "asset": "tablet/assets/selftest_1920x1200_60.h264"},
                      ensure_ascii=False).encode("utf-8")
    h._send(404, body, "application/json; charset=utf-8")


def _send_range_unsupported(h):
    body = json.dumps({"ok": False, "error": "阶段一不支持 Range 请求，请整段读取"},
                      ensure_ascii=False).encode("utf-8")
    h._send(416, body, "application/json; charset=utf-8")


def _stream_file(h, size):
    """按 Content-Length 写完整段码流；分块写避免一次性占内存。客户端断开即停。"""
    h.send_response(200)
    h.send_header("Content-Type", CTYPE)
    h.send_header("Content-Length", str(size))
    h.send_header("Cache-Control", "no-store")
    h.send_header("Connection", "close")
    h.end_headers()
    sent = 0
    with open(ASSET, "rb") as f:
        while sent < size:
            buf = f.read(CHUNK)
            if not buf:
                break
            h.wfile.write(buf)
            sent += len(buf)


def handle_get(h, path, qs):
    """/api/screen/selftest      -> 裸流
       /api/screen/selftest/meta -> JSON 元信息（体积/帧数/码率），供压测页自检用"""
    if path not in ("/api/screen/selftest", "/api/screen/selftest/meta"):
        return False
    meta = _probe_meta()
    if meta is None:
        _send_404(h, "自测码流资产不存在（请先生成 tablet/assets/selftest_1920x1200_60.h264）")
        return True
    if path.endswith("/meta"):
        body = json.dumps({"ok": True, "path": "/api/screen/selftest", "ctype": CTYPE,
                           "bytes": meta["size"], "nal_chunks": meta["frames"],
                           "est_kbps": meta["kbps"], "range_supported": False},
                          ensure_ascii=False).encode("utf-8")
        h._send(200, body, "application/json; charset=utf-8")
        return True
    if h.headers.get("Range"):
        _send_range_unsupported(h)
        return True
    try:
        _stream_file(h, meta["size"])
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass
    except Exception:
        print("[selftest] stream error:\n%s" % __import__("traceback").format_exc(),
              file=sys.stderr, flush=True)
    return True
