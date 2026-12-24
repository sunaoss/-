# -*- coding: utf-8 -*-
"""生成应用图标：深色底 + 青色菱形 + 品红内核，192x192"""
from PIL import Image, ImageDraw, ImageFilter

S = 192
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# 圆角方形底
d.rounded_rectangle([8, 8, S - 8, S - 8], radius=40, fill=(6, 14, 28, 255))

# 发光层
glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
g = ImageDraw.Draw(glow)
cx = cy = S // 2
r = 58
g.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], outline=(53, 230, 255, 255), width=10)
g.ellipse([cx - 16, cy - 16, cx + 16, cy + 16], fill=(255, 77, 216, 255))
glow = glow.filter(ImageFilter.GaussianBlur(6))
img = Image.alpha_composite(img, glow)

# 清晰层
d = ImageDraw.Draw(img)
d.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], outline=(120, 240, 255, 255), width=8)
d.ellipse([cx - 13, cy - 13, cx + 13, cy + 13], fill=(255, 110, 226, 255))
# 四个角点装饰
for dx, dy in [(0, -r), (r, 0), (0, r), (-r, 0)]:
    d.ellipse([cx + dx - 5, cy + dy - 5, cx + dx + 5, cy + dy + 5], fill=(255, 255, 255, 255))

out = r"D:\tengxun\2026-12-23-23-53-03\tablet\app\res\mipmap-xxxhdpi\ic_launcher.png"
import os
os.makedirs(os.path.dirname(out), exist_ok=True)
img.save(out)
print("icon saved:", out)
