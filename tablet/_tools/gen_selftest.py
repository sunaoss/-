# -*- coding: utf-8 -*-
"""自测码流（H.264 Annex-B 资产）生成器 + 码流分析器。

用途（对应 SPEC v3 阶段一 Step 1 / 工部 Task #14）：
  1) gen   —— 用 qsv_encoder（ctypes 直调 Intel QSV）把合成画面编码成 Annex-B 裸流，
              产出 tablet\\assets\\selftest_1920x1200_60.h264，并统计每帧编码耗时。
  2) check —— 不依赖编码器，纯解析 Annex-B 码流：SPS 里的 profile/level、IDR 间隔、
              帧数、码率，用来核对产物是否真的符合规格（铁律三：不靠"配置成功"推断）。

用法：
    python tablet\\_tools\\gen_selftest.py gen  [--frames 600] [--w 1920] [--h 1200]
    python tablet\\_tools\\gen_selftest.py check <file.h264>
"""
import argparse
import os
import sys
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TABLET = os.path.dirname(HERE)
ASSETS = os.path.join(TABLET, "assets")


# =====================================================================
# 一、合成画面：必须有真实运动与细节，否则 P 帧退化成"全静止"，压测失真
# =====================================================================
def make_frame(idx, w, h, fps=60):
    """生成第 idx 帧（BGR）。画面元素：
    - 深色渐变背景（近似真实桌面底色）
    - 一个横向往返运动的方块（提供大块运动）
    - 逐帧变化的帧号文本（提供高频细节变化，最考验编码/解码）
    - 静态说明文字与细网格（考验文字锐度与 P 帧残差）
    """
    t = idx / float(fps)
    frame = np.zeros((h, w, 3), np.uint8)
    # 背景：水平渐变 + 随帧轻微呼吸，避免"全黑图"导致码率极低失真
    ramp = np.linspace(8, 40, w, dtype=np.uint8)
    frame[:, :, 0] = ramp[None, :]
    frame[:, :, 1] = int(10 + 6 * (0.5 + 0.5 * np.sin(t * 1.7)))
    frame[:, :, 2] = ramp[None, :] // 2

    # 运动方块：1.5 秒一个来回
    span = w - 260
    x = int(span * (0.5 - 0.5 * np.cos(t * 2 * np.pi / 3.0)))
    cv2.rectangle(frame, (x, h // 2 - 90), (x + 240, h // 2 + 90), (0, 210, 255), -1)
    cv2.putText(frame, "MOVE", (x + 26, h // 2 + 14),
                cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 4, cv2.LINE_AA)

    # 帧号（每帧都变）与时间戳
    cv2.putText(frame, "FRAME %06d  t=%.3fs" % (idx, t), (48, 96),
                cv2.FONT_HERSHEY_SIMPLEX, 1.5, (255, 255, 255), 3, cv2.LINE_AA)
    # 静态标题 + 细网格：用于目测"文字是否糊""有无块效应"
    cv2.putText(frame, "NEXUS // SELFTEST 1920x1200@60  H.264 High", (48, h - 60),
                cv2.FONT_HERSHEY_SIMPLEX, 1.1, (200, 255, 220), 2, cv2.LINE_AA)
    for gx in range(0, w, 120):
        cv2.line(frame, (gx, 130), (gx, h - 130), (30, 60, 70), 1)
    return frame


def frame_to_nv12(frame):
    """BGR → NV12（QSV 编码器输入要求）。NV12 = Y 平面 + 交错 UV 平面。"""
    h, w = frame.shape[:2]
    i420 = cv2.cvtColor(frame, cv2.COLOR_BGR2YUV_I420)
    y = i420[:h, :]
    u = i420[h:h + h // 4, :].reshape(h // 2, w // 2)
    v = i420[h + h // 4:h + h // 2, :].reshape(h // 2, w // 2)
    uv = np.empty((h // 2, w), np.uint8)
    uv[:, 0::2] = u          # NV12 的 UV 交错顺序是 U 在前
    uv[:, 1::2] = v
    return np.ascontiguousarray(np.vstack([y, uv])).tobytes()


# =====================================================================
# 二、Annex-B 解析：只读、可独立复现（刑部验收基础）
# =====================================================================
def split_nals(data):
    """按 00 00 01 切分 Annex-B，返回 [(nal_type, payload_without_header, offset)]。"""
    nals = []
    i, n = 0, len(data)
    while i < n - 3:
        if data[i] == 0 and data[i + 1] == 0 and data[i + 2] == 1:
            start = i + 3
            j = start
            while j < n - 3 and not (data[j] == 0 and data[j + 1] == 0 and data[j + 2] == 1):
                j += 1
            if j >= n - 3:
                j = n
            if start < n:
                nals.append((data[start] & 0x1F, data[start:j], i))
            i = j
        else:
            i += 1
    return nals


def parse_sps_profile(sps_payload):
    """从 SPS 里读 profile_idc / level_idc / constraint flags（跳过 1 字节 nal header）。"""
    if len(sps_payload) < 4:
        return None
    return {
        "profile_idc": sps_payload[1],
        "constraints": sps_payload[2],
        "level_idc": sps_payload[3],
    }


def analyze(path):
    """解析整段码流，输出规格核对结论。"""
    with open(path, "rb") as f:
        data = f.read()
    nals = split_nals(data)
    types = {}
    sps_info, idr_seq, slice_cnt = None, [], 0
    for ntype, payload, _off in nals:
        types[ntype] = types.get(ntype, 0) + 1
        if ntype == 7 and sps_info is None:
            sps_info = parse_sps_profile(payload)
        if ntype in (1, 5):
            slice_cnt += 1
            idr_seq.append(1 if ntype == 5 else 0)
    size = len(data)
    total = max(slice_cnt, 1)
    idr_pos = [i for i, v in enumerate(idr_seq) if v]
    gaps = [b - a for a, b in zip(idr_pos, idr_pos[1:])]
    res = {
        "file": path,
        "bytes": size,
        "nals": sum(types.values()),
        "nal_types": {k: types[k] for k in sorted(types)},
        "sps": sps_info,
        "vid_frames": slice_cnt,
        "idr_count": len(idr_pos),
        "idr_gaps": gaps[:8],
        "idr_gap_uniq": sorted(set(gaps))[:6],
        "has_b_slice": 1 in types,      # NAL type 1 = 非 IDR 切片；B 帧不单独成类型，另靠 GopRefDist 保证
    }
    return res


def print_report(res, fps=60):
    sps = res["sps"] or {}
    prof = {66: "Baseline", 77: "Main", 100: "High"}.get(sps.get("profile_idc"), "?")
    kbps = res["bytes"] * 8.0 / (res["vid_frames"] / float(fps)) / 1000.0 if res["vid_frames"] else 0
    print("== 码流规格核对 %s ==" % res["file"])
    print("  体积          : %d 字节 (%.1f KB)" % (res["bytes"], res["bytes"] / 1024.0))
    print("  NAL 类型分布  : %s" % res["nal_types"])
    print("  SPS           : profile_idc=%s(%s) level_idc=%s constraints=0x%02x"
          % (sps.get("profile_idc"), prof, sps.get("level_idc"), sps.get("constraints", 0)))
    print("  视频帧(slice) : %d" % res["vid_frames"])
    print("  IDR 数量/间隔 : %d / %s" % (res["idr_count"], res["idr_gap_uniq"]))
    print("  平均码率      : %.0f kbps @%dfps" % (kbps, fps))


# =====================================================================
# 三、生成：调用 qsv_encoder（缺失时明确报错，不静默降级）
# =====================================================================
def do_gen(args):
    """用 ffmpeg 硬编把合成画面写成 Annex-B 资产，并统计吞吐。

    注意：经管道调 ffmpeg 时，**单帧编码延迟不可直接观测**（ffmpeg 内部排队），
    所以这里只报可观测的三项：整体吞吐 fps、首帧产出延迟、单帧输出体积分布。
    """
    sys.path.insert(0, os.path.join(TABLET, "monitor"))
    try:
        from h264_enc import FfmpegH264Encoder          # noqa: WPS433 (延迟导入：check 模式不需要它)
    except Exception as exc:                            # pragma: no cover
        print("FATAL: 无法导入 h264_enc (%r)" % (exc,))
        return 2
    os.makedirs(ASSETS, exist_ok=True)
    out = args.out or os.path.join(ASSETS, "selftest_%dx%d_%d.h264" % (args.w, args.h, args.fps))
    enc = FfmpegH264Encoder(args.w, args.h, fps=args.fps, target_kbps=args.kbps,
                            max_kbps=args.max_kbps, gop=args.gop, codec=args.codec,
                            output=out)                 # 给路径：ffmpeg 直接落盘，不走 stdout 管道
    gen_ms, err = [], ""
    try:
        t_all = time.perf_counter()
        for i in range(args.frames):
            t0 = time.perf_counter()
            nv12 = frame_to_nv12(make_frame(i, args.w, args.h, args.fps))
            gen_ms.append((time.perf_counter() - t0) * 1000.0)
            enc.write_nv12(nv12)
        wall_feed = time.perf_counter() - t_all
    finally:
        err = enc.close()                              # 关 stdin → ffmpeg 冲刷剩余帧并退出
    spawn_wall = time.perf_counter() - t_all
    print("== ffmpeg 编码完成（codec=%s）==" % args.codec)
    print("  喂帧墙钟 %.2fs（吞吐 %.1f fps）/ 含冲刷总耗时 %.2fs"
          % (wall_feed, args.frames / wall_feed, spawn_wall))
    print("  画面生成+NV12 转换 %.1fms/帧（这是生成器开销，不计入编码耗时）" % np.mean(gen_ms))
    if err:
        print("  ffmpeg stderr 尾部：\n    " + err.replace("\n", "\n    "))
    if not os.path.exists(out):
        print("FATAL: 未生成 %s" % out)
        return 3
    print_report(analyze(out), args.fps)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen")
    g.add_argument("--frames", type=int, default=1200)     # 1200 帧 = 20s，满足 SPEC「时长 ≥ 20s」
    g.add_argument("--w", type=int, default=1920)
    g.add_argument("--h", type=int, default=1200)
    g.add_argument("--fps", type=int, default=60)
    g.add_argument("--kbps", type=int, default=12000)
    g.add_argument("--max-kbps", type=int, default=15000)
    g.add_argument("--gop", type=int, default=120)
    g.add_argument("--codec", default="nvenc", choices=["nvenc", "qsv"])
    g.add_argument("--out", default=None)
    c = sub.add_parser("check")
    c.add_argument("file")
    c.add_argument("--fps", type=int, default=60)
    a = ap.parse_args(argv)
    if a.cmd == "gen":
        return do_gen(a)
    print_report(analyze(a.file), a.fps)
    return 0


if __name__ == "__main__":
    sys.exit(main())
