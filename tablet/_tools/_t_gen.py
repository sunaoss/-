import sys, time, numpy as np
sys.path.insert(0, r"tablet\_tools")
import gen_selftest as G

# 1) 合成画面 + NV12 转换自检
t0=time.perf_counter(); f = G.make_frame(0, 1920, 1200, 60); t1=time.perf_counter()
nv = G.frame_to_nv12(f); t2=time.perf_counter()
print("frame %s BGR, nv12=%d 字节 (期望 %d), 生成 %.2fms, 转NV12 %.2fms"
      % (f.shape, len(nv), 1920*1200*3//2, (t1-t0)*1000, (t2-t1)*1000))
y = np.frombuffer(nv[:1920*1200], np.uint8)
print("Y 平面 min/max/mean = %d/%d/%.1f  非零比例 %.3f" % (y.min(), y.max(), y.mean(), (y>16).mean()))

# 2) Annex-B 解析自检：构造 3 个 NAL（SPS/PPS/IDR）
sps = bytes([0x67, 100, 0x00, 50])
pps = bytes([0x68, 0xEE, 0x3C, 0x80])
idr = bytes([0x65, 0x88, 0x84])
blob = b"\x00\x00\x00\x01"+sps + b"\x00\x00\x01"+pps + b"\x00\x00\x01"+idr
als = G.split_nals(blob)
print("split_nals ->", [(t, len(p)) for t,p,_o in als], "SPS=", G.parse_sps_profile(als[0][1]))
