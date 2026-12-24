# -*- coding: utf-8 -*-
"""把 dex 追加进 apk（保留原有各条目的压缩方式，resources.arsc 必须保持不压缩）用法: add_dex.py in.apk classes.dex out.apk"""
import sys, zipfile

src, dex, dst = sys.argv[1], sys.argv[2], sys.argv[3]
with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w") as zout:
    for item in zin.infolist():
        data = zin.read(item.filename)
        # 原样保留条目属性（含 compress_type：resources.arsc 为 STORED）
        zout.writestr(item, data)
    zout.write(dex, "classes.dex", compress_type=zipfile.ZIP_DEFLATED)
print("dex added ->", dst)
