# SPDX-License-Identifier: MIT
"""Regenerate the Toolkit's generic console/drive icon with Pillow.

The maintainer records the artwork as generated with Google Gemini Nano Banana.
This optional maintainer-only Pillow script recreates the generic design with
drawing primitives, not a traced console, Sony marks, or imported artwork.
Pillow is not a runtime dependency. Run from any directory; outputs stay beside
this file.
"""
from PIL import Image, ImageDraw
import pathlib

OUTS = [pathlib.Path(__file__).resolve().parent]
S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img, "RGBA")

INK = (24, 36, 50, 255)
INK2 = (38, 56, 76, 255)
EDGE = (165, 190, 215, 255)
ACC = (11, 99, 206, 255)
GRN = (46, 190, 100, 255)
ORG = (250, 146, 32, 255)
SILV = (218, 229, 242, 255)
SILV2 = (196, 212, 230, 255)

d.ellipse([430, 858, 950, 925], fill=(18, 28, 40, 60))
d.rounded_rectangle([90, 240, 800, 510], radius=64, fill=INK, outline=EDGE, width=12)
d.rounded_rectangle([90, 240, 800, 340], radius=64, fill=INK2)
d.rectangle([90, 310, 800, 340], fill=INK2)
d.rounded_rectangle([150, 385, 640, 411], radius=13, fill=(12, 20, 30, 255))
d.rounded_rectangle([680, 372, 762, 424], radius=16, fill=(52, 72, 96, 255), outline=EDGE, width=5)
d.ellipse([708, 386, 740, 418], fill=GRN, outline=(20, 90, 50, 255), width=4)
for i in range(5):
    x = 150 + i * 34
    d.rounded_rectangle([x, 440, x + 16, 476], radius=8, fill=(52, 72, 96, 255))
d.rounded_rectangle([120, 498, 770, 526], radius=14, fill=(18, 28, 40, 255))
d.rounded_rectangle([560, 505, 905, 575], radius=16, fill=(52, 72, 96, 255), outline=EDGE, width=6)

d.rounded_rectangle([600, 555, 945, 880], radius=48, fill=(28, 42, 58, 255), outline=EDGE, width=12)
cx, cy, r = 760, 718, 108
for rr, col in [(r, SILV), (r - 24, SILV2), (r - 48, SILV), (r - 72, SILV2)]:
    d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=col)
d.ellipse([cx - 26, cy - 26, cx + 26, cy + 26], fill=ORG, outline=(170, 95, 15, 255), width=6)
d.ellipse([cx - 9, cy - 9, cx + 9, cy + 9], fill=INK)
px, py = 655, 815
d.line([px, py, cx + 48, cy + 62], fill=SILV, width=15)
d.ellipse([px - 19, py - 19, px + 19, py + 19], fill=ORG, outline=(170, 95, 15, 255), width=5)
for sx, sy in [(638, 593), (907, 593), (638, 842), (907, 842)]:
    d.ellipse([sx - 13, sy - 13, sx + 13, sy + 13], fill=(190, 205, 220, 255), outline=(90, 110, 135, 255), width=4)
    d.line([sx - 8, sy, sx + 8, sy], fill=(70, 90, 115, 255), width=4)

for i, y in enumerate([150, 235, 320]):
    col = ACC if i < 2 else GRN
    d.polygon([(812, y + 46), (872, y), (932, y + 46), (932, y + 72), (872, y + 26), (812, y + 72)], fill=col)

for out in OUTS:
    out.mkdir(parents=True, exist_ok=True)
    png = out / "app.png"
    img.save(png)
    ico = out / "app.ico"
    img.save(ico, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("saved", png, "| ico", ico.stat().st_size, "bytes")
