# -*- coding: utf-8 -*-
"""H.264 编码器封装：调用**官方预编译 ffmpeg** 的硬件编码器，输出 Annex-B 裸流。

为什么是 ffmpeg 而不是 ctypes 直调 MFX/NVENC：
- MFX/NVENC 的 C 结构体与函数表极其庞大，手写 ctypes 定义易错且无收益；
  ffmpeg 已把这些封装好，`h264_nvenc` / `h264_qsv` 都是成熟路径。
- 采集侧 dxcam 本来就把帧回读到 CPU（numpy BGR），所以"同适配器零拷贝"的
  优势在 阶段二 拿不到，选择 NVENC（GTX 1650）与 QSV（UHD 630）成本等价。

参数对齐 SPEC v3 §4.3：High profile、无 B 帧、GopPicSize=120、严格 GOP（禁止场景切换插 IDR）、
CBR + MaxKbps 上限、每个关键帧都重复携带 SPS/PPS（Annex-B 客户端才能随时起播）。
"""
import os
import subprocess
import threading

# 默认取项目内自带的那份 ffmpeg（离线生成与生产共用同一份，避免版本漂移）
_DEFAULT_FFMPEG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "_tools", "ffmpeg", "bin", "ffmpeg.exe")

# 编码器候选：优先独显 NVENC，失败再退 Intel QSV（两者都是硬件编码）
# 注意：`-forced-idr` / `-no-scenecut` 是 NVENC 专属选项，QSV 传了会直接报错，
# 所以按编码器分别配置，不放进公共参数区。
CODEC_ARGS = {
    "nvenc": ["-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ll", "-rc", "cbr",
              "-zerolatency", "1", "-rc-lookahead", "0", "-surfaces", "3",
              "-forced-idr", "1", "-no-scenecut", "1"],
    "qsv": ["-c:v", "h264_qsv", "-preset", "veryfast", "-look_ahead", "0", "-async_depth", "1"],
}


class FfmpegH264Encoder:
    """把一路 NV12 帧喂给 ffmpeg，从 stdout 读出 Annex-B 码流。

    两种用法：
      离线批量（生成自测资产）：write_nv12() 循环 + close() 后 read_all()
      在线推流（阶段二）：write_nv12() 配 reader 线程消费 read_some()
    """

    def __init__(self, width, height, fps=60, target_kbps=12000, max_kbps=15000,
                 gop=120, codec="nvenc", ffmpeg=None, extra=None, output=None):
        self.width, self.height, self.fps = width, height, fps
        self.ffmpeg = ffmpeg or _DEFAULT_FFMPEG
        if not os.path.exists(self.ffmpeg):
            raise FileNotFoundError("找不到 ffmpeg：%s" % self.ffmpeg)
        self.output = output             # 给路径 = 离线批量（ffmpeg 直接落盘，不读 stdout）
        self._buf = bytearray()          # stdout 已读出的字节（Annex-B 累积）
        self._lock = threading.Lock()
        self._err_tail = []
        self.proc = subprocess.Popen(
            self._argv(codec, target_kbps, max_kbps, gop, extra),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL if output else subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0)
        self._t_err = threading.Thread(target=self._drain_stderr, daemon=True)
        self._t_err.start()
        self._t_out = None
        if not output:
            self._t_out = threading.Thread(target=self._drain_stdout, daemon=True)
            self._t_out.start()

    def _argv(self, codec, kbps, max_kbps, gop, extra):
        """拼 ffmpeg 参数：输入裸 NV12 → 硬件编码 → 输出 Annex-B。"""
        if codec not in CODEC_ARGS:
            raise ValueError("未知编码器 %r（可选 %s）" % (codec, list(CODEC_ARGS)))
        a = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
             "-f", "rawvideo", "-pix_fmt", "nv12",
             "-s", "%dx%d" % (self.width, self.height), "-r", str(self.fps), "-i", "-"]
        a += CODEC_ARGS[codec]
        a += ["-profile:v", "high", "-level:v", "5.0", "-pix_fmt", "nv12",
              "-b:v", "%dk" % kbps, "-maxrate", "%dk" % max_kbps,
              "-bufsize", "%dk" % max(kbps, 1000),
              "-g", str(gop), "-keyint_min", str(gop), "-bf", "0",   # 无 B 帧
              # 每个关键帧前重复插入 SPS/PPS，客户端可在任意 IDR 起播（Annex-B 必需）
              "-bsf:v", "dump_extra=freq=keyframe",
              "-f", "h264", self.output or "-"]
        if extra:
            a[-3:-3] = [str(x) for x in extra]
        return a

    # ---------------- 后台读线程 ----------------
    def _drain_stdout(self):
        while True:
            try:
                chunk = self.proc.stdout.read(65536)
            except Exception:
                break
            if not chunk:
                break
            with self._lock:
                self._buf += chunk

    def _drain_stderr(self):
        """只保留最后若干行错误，避免管道写满阻塞 ffmpeg。"""
        while True:
            line = self.proc.stderr.readline()
            if not line:
                break
            self._err_tail.append(line.decode("utf-8", "replace").rstrip())
            if len(self._err_tail) > 40:
                del self._err_tail[:20]

    # ---------------- 写 / 读 ----------------
    def write_nv12(self, buf):
        """写入一帧 NV12（bytes）。阻塞直到 ffmpeg 消费；进程已死则抛异常。"""
        if len(buf) != self.width * self.height * 3 // 2:
            raise ValueError("NV12 尺寸不符：得到 %d，期望 %d"
                             % (len(buf), self.width * self.height * 3 // 2))
        try:
            self.proc.stdin.write(buf)
        except (BrokenPipeError, ValueError) as exc:
            raise RuntimeError("ffmpeg 提前退出：%s" % " | ".join(self._err_tail[-3:])) from exc

    def take_bytes(self):
        """取走当前已产出的全部码流字节（可能为空，调用方自行判定 AU 边界）。"""
        with self._lock:
            data = bytes(self._buf)
            self._buf.clear()
        return data

    def close(self, timeout=10.0):
        """关闭 stdin 让 ffmpeg 冲刷剩余帧，等进程退出。返回残留 stderr 文本。"""
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        if self._t_out is not None:
            self._t_out.join(timeout=2.0)
        return "\n".join(self._err_tail[-10:])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
