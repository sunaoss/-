import cv2, numpy as np, os
out = r"tablet\_tools\t1.h264"
w,h,n = 640,400,60
ok_combos=[]
for cc in ("H264","h264","avc1","X264","mp4v"):
    p = out.replace("t1", "t_"+cc)
    vw = cv2.VideoWriter(p, cv2.VideoWriter_fourcc(*cc), 30, (w,h))
    if not vw.isOpened():
        print(cc, "not opened"); vw.release(); continue
    for i in range(n):
        f = np.full((h,w,3), 30, np.uint8)
        cv2.putText(f, "NEXUS %03d" % i, (10, h//2), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255,255,255), 2)
        vw.write(f)
    vw.release()
    sz = os.path.getsize(p) if os.path.exists(p) else -1
    print(cc, "opened, size=", sz, "path=", p)
