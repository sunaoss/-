import sys, time, threading, statistics
sys.path.insert(0, r"D:\tengxun\2026-12-23-23-53-03\tablet\monitor")
import pc_agent as P

# 1) GPU Engine 实例数量
try:
    import win32pdh
    items, insts = win32pdh.EnumObjectItems(None, None, "GPU Engine", win32pdh.PERF_DETAIL_WIZARD)
    print("GPU Engine instances:", len(insts))
except Exception as e:
    print("enum failed", e)

# 2) 纯 GIL 持有时间：主线程跑目标函数，探针线程测自己被饿死的最大间隔
stop = False
gaps = []


def probe():
    last = time.perf_counter()
    while not stop:
        time.sleep(0.001)
        now = time.perf_counter()
        gaps.append((now - last) * 1000)
        last = now


t = threading.Thread(target=probe, daemon=True)
t.start()
time.sleep(0.3)
gaps.clear()

t0 = time.perf_counter()
P.read_gpu_engines()
dur = (time.perf_counter() - t0) * 1000
g = sorted(gaps)
print("read_gpu_engines total=%.1fms  probe max gap=%.1fms  p99=%.1fms  n=%d" % (
    dur, g[-1] if g else 0, g[int(len(g) * 0.99)] if g else 0, len(g)))

gaps.clear()
t0 = time.perf_counter()
P.sample_top()
dur = (time.perf_counter() - t0) * 1000
g = sorted(gaps)
print("sample_top        total=%.1fms  probe max gap=%.1fms  p99=%.1fms" % (
    dur, g[-1] if g else 0, g[int(len(g) * 0.99)] if g else 0))

gaps.clear()
t0 = time.perf_counter()
P.query_process_snapshot()
dur = (time.perf_counter() - t0) * 1000
g = sorted(gaps)
print("query_proc_snap   total=%.1fms  probe max gap=%.1fms  p99=%.1fms" % (
    dur, g[-1] if g else 0, g[int(len(g) * 0.99)] if g else 0))

stop = True
