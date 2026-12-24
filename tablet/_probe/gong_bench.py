# -*- coding: utf-8 -*-
"""工部离线基准（改动前/后对比）。不碰 8765 服务、不起业务线程、不删文件。

用法：
  python -u gong_bench.py            # 全部
  python -u gong_bench.py changedet  # 只跑变化检测
  python -u gong_bench.py copy
  python -u gong_bench.py mjpeg
"""
import os
import socket
import sys
import threading
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(os.path.join(os.path.dirname(HERE), "monitor", "vdd"))
cv2.setNumThreads(1)          # 与 _capture_loop 一致（单线程）

CHANGE_STEP = 4
CHANGE_DIFF = 10
CHANGE_PIXELS = 2

f = cv2.imread("sample_full.png")
if f is None:
    print("sample_full.png 读不到")
    sys.exit(1)
h0, w0 = f.shape[:2]
print("frame %dx%d  cv2=%s  numpy=%s" % (w0, h0, cv2.__version__, np.__version__))


def bench(fn, n=200):
    fn()
    t = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t) * 1000.0 / n


# =====================================================================================
# 1) 变化检测：旧写法 vs 新写法（cv2.max 逐通道归并）
# =====================================================================================
def cd_old(s1, s2):
    d = cv2.absdiff(s1, s2).max(axis=2)
    return int(np.count_nonzero(d > CHANGE_DIFF))


def cd_new(s1, s2):
    d = cv2.absdiff(s1, s2)
    m = cv2.max(cv2.max(d[..., 0], d[..., 1]), d[..., 2])
    return int(cv2.countNonZero(cv2.threshold(m, CHANGE_DIFF, 255, cv2.THRESH_BINARY)[1]))


def cd_new_split(s1, s2):
    d = cv2.absdiff(s1, s2)
    b, g, r = cv2.split(d)
    m = cv2.max(cv2.max(b, g), r)
    return int(cv2.countNonZero(cv2.threshold(m, CHANGE_DIFF, 255, cv2.THRESH_BINARY)[1]))


def run_changedet():
    print()
    print("== 1) 变化检测 ==")
    print("  -- 构造性反例：仅单通道差 20，其余通道 0（期望 16/16 触发） --")
    ok_all = True
    for ch, name in ((0, "B"), (1, "G"), (2, "R")):
        a = np.zeros((4, 4, 3), np.uint8)
        b = a.copy()
        b[..., ch] = 20
        o = cd_old(a, b)
        n = cd_new(a, b)
        s = cd_new_split(a, b)
        good = (o == 16 and n == o and s == o)
        ok_all = ok_all and good
        print("     仅 %s 通道差20: 旧=%d 新=%d split=%d  %s" % (name, o, n, s, "OK" if good else "FAIL"))
    a = np.zeros((4, 4, 3), np.uint8)
    b = a.copy()
    b[..., 0] = CHANGE_DIFF          # 差 == 阈值 -> 严格大于，不应触发
    r1 = cd_old(a, b) == cd_new(a, b) == 0
    print("     差==阈值(%d): 旧=%d 新=%d %s" % (CHANGE_DIFF, cd_old(a, b), cd_new(a, b), "OK" if r1 else "FAIL"))
    ok_all = ok_all and r1
    b = a.copy()
    b[..., 1] = CHANGE_DIFF + 1
    r2 = cd_old(a, b) == cd_new(a, b) == 16
    print("     差==阈值+1: 旧=%d 新=%d %s" % (cd_old(a, b), cd_new(a, b), "OK" if r2 else "FAIL"))
    ok_all = ok_all and r2

    rng = np.random.default_rng(7)
    mismatch = 0
    for _ in range(40):
        x = rng.integers(0, 256, (300, 480, 3), dtype=np.uint8)
        y = rng.integers(0, 256, (300, 480, 3), dtype=np.uint8)
        if cd_old(x, y) != cd_new(x, y):
            mismatch += 1
    print("     随机帧对 40 组：新旧计数不一致 = %d  %s" % (mismatch, "OK" if mismatch == 0 else "FAIL"))
    ok_all = ok_all and mismatch == 0

    f2 = f.copy()
    f2[100:400, 100:900] = 255
    s1 = np.ascontiguousarray(f[::CHANGE_STEP, ::CHANGE_STEP])
    s2 = np.ascontiguousarray(f2[::CHANGE_STEP, ::CHANGE_STEP])
    base = cd_old(s1, s2)
    nw = cd_new(s1, s2)
    t_old = bench(lambda: cd_old(s1, s2))
    t_new = bench(lambda: cd_new(s1, s2))
    t_spl = bench(lambda: cd_new_split(s1, s2))
    print("  -- 真实帧 480x300 --")
    print("     旧 max(axis=2)+count_nonzero : %7.3f ms  chg_n=%d" % (t_old, base))
    print("     新 cv2.max 逐通道归并        : %7.3f ms  chg_n=%d  %s" % (
        t_new, nw, "计数一致" if nw == base else "计数不一致 FAIL"))
    print("     备选 split+cv2.max          : %7.3f ms" % t_spl)
    print("     每帧省 %.3f ms" % (t_old - t_new))
    ok_all = ok_all and nw == base
    print("  变化检测结论: %s" % ("全部通过" if ok_all else "存在 FAIL"))


# =====================================================================================
# 2) 全帧拷贝
# =====================================================================================
def run_copy():
    print()
    print("== 2) 全帧拷贝 ==")
    t_copy = bench(lambda: f.copy(), 60)
    print("     frame.copy() 1920x1200x3   : %7.3f ms" % t_copy)
    t_enc = bench(lambda: cv2.imencode(".jpg", f, [int(cv2.IMWRITE_JPEG_QUALITY), 80]), 30)

    def enc_copy():
        img = f.copy()
        return cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    t_enc_copy = bench(enc_copy, 30)
    print("     imencode q80（不拷贝）     : %7.3f ms" % t_enc)
    print("     copy + imencode q80        : %7.3f ms（拷贝净开销 %.3f ms）" % (t_enc_copy, t_enc_copy - t_enc))


# =====================================================================================
# 3) MJPEG 写出：拼接 vs 分次 write（带后台读线程，避免 sendall 阻塞）
# =====================================================================================
def run_mjpeg():
    print()
    print("== 3) MJPEG 写出（loopback socket + 后台读线程） ==")
    ok, b = cv2.imencode(".jpg", f, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    data = b.tobytes()
    head = ("--nexusframe\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(data)).encode("ascii")
    print("     JPEG %d KB" % (len(data) // 1024))

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    cli = socket.create_connection(("127.0.0.1", port))
    conn, _ = srv.accept()
    for s in (conn, cli):
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    stop = {"v": False}
    got = {"buf": bytearray()}

    def reader():
        cli.settimeout(0.5)
        while not stop["v"]:
            try:
                chunk = cli.recv(1 << 20)
            except socket.timeout:
                continue
            except Exception:
                break
            if not chunk:
                break
            got["buf"] += chunk

    th = threading.Thread(target=reader, daemon=True)
    th.start()

    n = 40

    def w_concat():
        conn.sendall(head + data + b"\r\n")

    def w_split():
        conn.sendall(head)
        conn.sendall(data)
        conn.sendall(b"\r\n")

    w_concat()
    time.sleep(0.2)
    t0 = time.perf_counter()
    for _ in range(n):
        w_concat()
    t_concat = (time.perf_counter() - t0) * 1000.0 / n
    time.sleep(0.5)
    got["buf"] = bytearray()

    w_split()
    time.sleep(0.2)
    got["buf"] = bytearray()
    t0 = time.perf_counter()
    for _ in range(n):
        w_split()
    t_split = (time.perf_counter() - t0) * 1000.0 / n
    time.sleep(0.8)

    stop["v"] = True
    th.join(timeout=2.0)
    total = bytes(got["buf"])
    want = (head + data + b"\r\n") * n
    same = (total == want)
    print("     head+data+tail 拼接 sendall : %7.3f ms/帧" % t_concat)
    print("     分 3 次 sendall            : %7.3f ms/帧" % t_split)
    print("     每帧省 %.3f ms" % (t_concat - t_split))
    print("     字节流与拼接完全一致（含 boundary/Content-Length/CRLF）: %s  (收到 %d 字节 / 期望 %d)"
          % (same, len(total), len(want)))

    # 纯拼接（不含 socket）开销：每帧一次 400KB+ 分配 + memcpy
    t_c = bench(lambda: head + data + b"\r\n", 200)
    print("     纯拼接 head+data+tail      : %7.3f ms/帧（分配+memcpy，22fps 下约 %.1f MB/s 垃圾）"
          % (t_c, len(head + data + b"\r\n") * 22 / 1048576.0))
    for s in (cli, conn, srv):
        try:
            s.close()
        except Exception:
            pass


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    if which in ("all", "changedet"):
        run_changedet()
    if which in ("all", "copy"):
        run_copy()
    if which in ("all", "mjpeg"):
        run_mjpeg()
    print()
    print("== done ==")
