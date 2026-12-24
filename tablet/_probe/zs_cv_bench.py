import numpy as np, cv2, time, statistics
cv2.setNumThreads(1)
H, W = 1200, 1920
base = np.zeros((H, W, 3), np.uint8)
base[:, :] = np.linspace(20, 80, W, dtype=np.uint8)[None, :, None]
base[100:400, 200:900] = (240, 240, 240)
base[500:900, 300:1500] = (30, 60, 120)
frame = np.ascontiguousarray(base)


def bench(fn, n=40):
    xs = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        xs.append((time.perf_counter() - t0) * 1000)
    xs.sort()
    return "med=%.2f p90=%.2f max=%.2f" % (statistics.median(xs), xs[int(n * 0.9)], xs[-1])


for step in (4, 8):
    s = np.ascontiguousarray(frame[::step, ::step])
    s2 = s.copy()
    print("step=%d shape=%s" % (step, s.shape))
    print("  ascontiguousarray  :", bench(lambda: np.ascontiguousarray(frame[::step, ::step])))
    print("  absdiff.max(axis=2):", bench(lambda: cv2.absdiff(s, s2).max(axis=2)))
    print("  absdiff+cvtGRAY    :", bench(lambda: cv2.cvtColor(cv2.absdiff(s, s2), cv2.COLOR_BGR2GRAY)))

    def mx():
        d = cv2.absdiff(s, s2)
        b, g, r = cv2.split(d)
        return cv2.max(cv2.max(b, g), r)
    print("  absdiff+split+max  :", bench(mx))

    def npway():
        return np.abs(s.astype(np.int16) - s2.astype(np.int16)).max(axis=2)
    print("  numpy int16        :", bench(npway))
    d = cv2.absdiff(s, s2).max(axis=2)
    print("  count_nonzero      :", bench(lambda: int(np.count_nonzero(d > 10))))

print("frame.copy()              :", bench(lambda: frame.copy()))
print("resize LINEAR 1600x1000   :", bench(lambda: cv2.resize(frame, (1600, 1000), interpolation=cv2.INTER_LINEAR)))
print("imencode q80 1920x1200    :", bench(lambda: cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])))
print("imencode q80 1280x800     :", bench(lambda: cv2.imencode(".jpg", cv2.resize(frame, (1280, 800), interpolation=cv2.INTER_LINEAR), [int(cv2.IMWRITE_JPEG_QUALITY), 60])))
