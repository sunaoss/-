# -*- coding: utf-8 -*-
"""锦衣卫复核：弹劾项 A 的"等价替换"是否真的语义等价？

结论必须以实测为准：若不等价，工部照抄将引入漏检回归。
"""
import os
import time

import cv2
import numpy as np

os.chdir(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "monitor", "vdd"))
cv2.setNumThreads(1)

f = cv2.imread("sample_full.png")
f2 = f.copy()
f2[100:400, 100:900] = 255

s1 = np.ascontiguousarray(f[::4, ::4])
s2 = np.ascontiguousarray(f2[::4, ::4])
CHANGE_DIFF = 10
CHANGE_PIXELS = 2


# ---- 现有实现（基准） ----
def cur():
    d = cv2.absdiff(s1, s2).max(axis=2)
    return int(np.count_nonzero(d > CHANGE_DIFF))


# ---- 候选 1：cvtColor 灰度（我第一阶段建议的） ----
def cand_gray():
    d = cv2.cvtColor(cv2.absdiff(s1, s2), cv2.COLOR_BGR2GRAY)
    return int(cv2.countNonZero(cv2.threshold(d, CHANGE_DIFF, 255, cv2.THRESH_BINARY)[1]))


# ---- 候选 2：cv2.max 逐通道归并（严格等价于 max(axis=2)） ----
def cand_cvmax():
    d = cv2.absdiff(s1, s2)
    m = cv2.max(cv2.max(d[..., 0], d[..., 1]), d[..., 2])
    return int(cv2.countNonZero(cv2.threshold(m, CHANGE_DIFF, 255, cv2.THRESH_BINARY)[1]))


# ---- 候选 3：split + 逐通道 compare + 按位或（严格等价） ----
def cand_or():
    d = cv2.absdiff(s1, s2)
    b, g, r = cv2.split(d)
    m = cv2.bitwise_or(cv2.bitwise_or(cv2.compare(b, CHANGE_DIFF, cv2.CMP_GT),
                                      cv2.compare(g, CHANGE_DIFF, cv2.CMP_GT)),
                       cv2.compare(r, CHANGE_DIFF, cv2.CMP_GT))
    return int(cv2.countNonZero(m))


def bench(label, fn, n=200):
    fn()
    t = time.perf_counter()
    for _ in range(n):
        fn()
    ms = (time.perf_counter() - t) * 1000.0 / n
    print("  %-40s %6.3f ms   chg_n=%d" % (label, ms, fn()))
    return fn()


print("== 语义等价性：构造差值 dR=20,dG=0,dB=0 的场景 ==")
a = np.zeros((4, 4, 3), np.uint8)
b = a.copy()
b[..., 2] = 20          # 仅 R(索引2=BGR的R) 差 20
print("  现有实现(max axis=2) chg_n =", int(np.count_nonzero(
    cv2.absdiff(a, b).max(axis=2) > CHANGE_DIFF)))
print("  候选1(灰度)        chg_n =", int(cv2.countNonZero(
    cv2.threshold(cv2.cvtColor(cv2.absdiff(a, b), cv2.COLOR_BGR2GRAY),
                  CHANGE_DIFF, 255, cv2.THRESH_BINARY)[1])))
print("  候选2(cv2.max)     chg_n =", int(cv2.countNonZero(
    cv2.threshold(cv2.max(cv2.max(cv2.absdiff(a, b)[..., 0], cv2.absdiff(a, b)[..., 1]),
                          cv2.absdiff(a, b)[..., 2]), CHANGE_DIFF, 255, cv2.THRESH_BINARY)[1])))
print("  候选3(bitwise_or)  chg_n =", int(cv2.countNonZero(
    cv2.bitwise_or(cv2.bitwise_or(
        cv2.compare(cv2.absdiff(a, b)[..., 0], CHANGE_DIFF, cv2.CMP_GT),
        cv2.compare(cv2.absdiff(a, b)[..., 1], CHANGE_DIFF, cv2.CMP_GT)),
        cv2.compare(cv2.absdiff(a, b)[..., 2], CHANGE_DIFF, cv2.CMP_GT)))))
print("  期望值 = 16（4x4 全触发）")

print()
print("== 真实帧耗时与计数 ==")
base = bench("现有 max(axis=2)+count_nonzero", cur)
g = bench("候选1 cvtColor 灰度", cand_gray)
m = bench("候选2 cv2.max 归并", cand_cvmax)
o = bench("候选3 split+compare+or", cand_or)

print()
print("== 判定 ==")
print("  候选1 计数与基准一致? %s   (%d vs %d)" % (g == base, g, base))
print("  候选2 计数与基准一致? %s   (%d vs %d)" % (m == base, m, base))
print("  候选3 计数与基准一致? %s   (%d vs %d)" % (o == base, o, base))
print("== done ==")
