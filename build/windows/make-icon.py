#!/usr/bin/env python3
"""Program icon (the boot menu logo, boot/theme/make-assets.py) as .ico and .png.

Usage: make-icon.py OUT_DIR  ->  OUT_DIR/mbusb.ico, OUT_DIR/mbusb.png
"""
import os
import sys

from PIL import Image, ImageDraw

SS = 4


def logo(size: int) -> Image.Image:
    s = 64 * SS
    grad = Image.new("RGBA", (s, s))
    gp = grad.load()
    c1, c2 = (59, 130, 246), (139, 92, 246)
    for y in range(s):
        for x in range(s):
            t = (x + y) / (2 * s)
            gp[x, y] = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)) + (255,)
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), 14 * SS, fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    for i, yy in enumerate((18, 30, 42)):
        d.rounded_rectangle((14 * SS, yy * SS, 50 * SS, (yy + 8) * SS), 4 * SS,
                            fill=(255, 255, 255, 255 - i * 60))
    d.ellipse((42 * SS, 20 * SS, 46 * SS, 24 * SS), fill=c1 + (255,))
    return img.resize((size, size), Image.LANCZOS)


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    big = logo(256)
    big.save(os.path.join(out, "mbusb.png"))
    big.save(os.path.join(out, "mbusb.ico"),
             sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


if __name__ == "__main__":
    main()
