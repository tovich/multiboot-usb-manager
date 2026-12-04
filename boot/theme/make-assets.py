#!/usr/bin/env python3
"""Generate the default theme bitmaps for MultiBoot USB Manager.

Everything is drawn from code, so the theme is reproducible and has no
third-party artwork. Output (PNG, 8-bit RGBA/RGB, non-interlaced — what the
GRUB png reader supports):

  background.png   1920x1080 light gradient
  logo.png         64x64 program logo; logo<N>.png for interface scale N
  select<N>_*.png  9-slice rounded highlight of the selected menu item
  panel<N>_*.png   9-slice menu panel
  tbox<N>_*.png    9-slice frame of the text window
  scroll<N>_*.png, thumb<N>_*.png  scrollbar frame and thumb
  icons/<class>.png  32x32 icons (also the folder a user theme overrides)
  icons<N>/<class>.png  icons in the exact size of scale N

Scale N = 1..4 (boot/grub/lib/ui.cfg, mbusb_ui_scale): everything is drawn
in the size it is shown in, GRUB does not have to rescale (its scaling is
bilinear and makes small pictures blurry).

Usage: make-assets.py OUTDIR
"""

import math
import os
import sys

from PIL import Image, ImageDraw, ImageFilter

SS = 4  # supersampling factor for smooth edges

ACCENT = (59, 130, 246)
CAT_COLORS = {
    "windows": (37, 99, 235),
    "winpe": (14, 116, 144),
    "linux": (217, 119, 6),
    "rescue": (220, 38, 38),
    "diagnostics": (22, 163, 74),
    "virtualization": (124, 58, 237),
    "other": (75, 85, 99),
    "image": (75, 85, 99),
}
SERVICE_COLOR = (55, 65, 81)
WARN_COLOR = (202, 138, 4)


def save(img, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.save(path, optimize=True)


def background(out):
    """Light, calm gradient with a faint blue glow in the top left corner."""
    w, h = 1920, 1080
    img = Image.new("RGB", (w, h))
    px = img.load()
    top = (246, 248, 251)
    bottom = (231, 235, 241)
    cx, cy = w * 0.2, 0.0
    for y in range(h):
        t = y / (h - 1)
        base = [top[i] + (bottom[i] - top[i]) * t for i in range(3)]
        for x in range(w):
            d = math.hypot(x - cx, (y - cy) * 1.3) / (w * 0.9)
            glow = max(0.0, 1.0 - d) ** 2 * 10
            px[x, y] = (int(base[0] - glow * 0.8), int(base[1] - glow * 0.3),
                        min(255, int(base[2] + glow * 0.2)))
    save(img, os.path.join(out, "background.png"))


def rounded(size, radius, fill):
    s = size * SS
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((0, 0, s - 1, s - 1), radius * SS,
                                          fill=fill)
    return img


def logo(out, size=64, name="logo.png"):
    s = 64 * SS
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    # gradient rounded square
    grad = Image.new("RGBA", (s, s))
    gp = grad.load()
    c1, c2 = (59, 130, 246), (139, 92, 246)
    for y in range(s):
        for x in range(s):
            t = (x + y) / (2 * s)
            gp[x, y] = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)) + (255,)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), 14 * SS, fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    # three stacked "discs" = several images on one stick
    white = (255, 255, 255, 255)
    for i, yy in enumerate((18, 30, 42)):
        alpha = 255 - i * 60
        d.rounded_rectangle((14 * SS, yy * SS, 50 * SS, (yy + 8) * SS), 4 * SS,
                            fill=(255, 255, 255, alpha))
    d.ellipse((42 * SS, 20 * SS, 46 * SS, 24 * SS), fill=c1 + (255,))
    img = img.resize((size, size), Image.LANCZOS)
    save(img, os.path.join(out, name))


def nine_slice(out, prefix, size, radius, fill, border=None, border_w=1):
    """Write prefix_{nw,n,ne,w,c,e,sw,s,se}.png for a GRUB styled box."""
    s = size
    img = Image.new("RGBA", (s * SS, s * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, s * SS - 1, s * SS - 1), radius * SS, fill=fill,
                        outline=border, width=SS * border_w if border else 0)
    img = img.resize((s, s), Image.LANCZOS)
    r = radius
    parts = {
        "nw": (0, 0, r, r), "n": (r, 0, s - r, r), "ne": (s - r, 0, s, r),
        "w": (0, r, r, s - r), "c": (r, r, s - r, s - r), "e": (s - r, r, s, s - r),
        "sw": (0, s - r, r, s), "s": (r, s - r, s - r, s), "se": (s - r, s - r, s, s),
    }
    for name, box in parts.items():
        save(img.crop(box), os.path.join(out, f"{prefix}_{name}.png"))


def icon_base(color):
    s = 32 * SS
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((0, 0, s - 1, s - 1), 8 * SS,
                                          fill=color + (255,))
    return img, ImageDraw.Draw(img)


def P(*v):
    return [c * SS for c in v]


W = (255, 255, 255, 255)


def draw_icon(name, size=32):
    color = CAT_COLORS.get(name, SERVICE_COLOR)
    if name == "warning":
        color = WARN_COLOR
    img, d = icon_base(color)
    lw = 2 * SS
    if name == "windows":
        for x, y in ((8, 8), (17, 8), (8, 17), (17, 17)):
            d.rectangle(P(x, y, x + 7, y + 7), fill=W)
    elif name == "winpe":
        d.rounded_rectangle(P(7, 9, 25, 23), 2 * SS, outline=W, width=lw)
        d.line(P(7, 13, 25, 13), fill=W, width=lw)
        d.rectangle(P(13, 23, 19, 26), fill=W)
    elif name == "linux":  # terminal prompt
        d.line(P(9, 11, 15, 16, 9, 21), fill=W, width=lw * 3 // 2, joint="curve")
        d.line(P(17, 22, 24, 22), fill=W, width=lw * 3 // 2)
    elif name == "rescue":  # shield with cross
        d.polygon(P(16, 6, 25, 9, 24, 18, 16, 26, 8, 18, 7, 9), fill=W)
        d.rectangle(P(15, 11, 17, 21), fill=color + (255,))
        d.rectangle(P(11, 15, 21, 17), fill=color + (255,))
    elif name == "diagnostics":  # pulse line
        d.line(P(6, 17, 11, 17, 14, 9, 18, 24, 21, 15, 26, 15), fill=W, width=lw,
               joint="curve")
    elif name == "virtualization":  # stacked layers
        for i, y in enumerate((8, 13, 18)):
            d.rounded_rectangle(P(8 + i * 0, y, 24, y + 6), SS * 2, outline=W, width=lw)
    elif name in ("other", "image"):  # disc
        d.ellipse(P(7, 7, 25, 25), outline=W, width=lw)
        d.ellipse(P(14, 14, 18, 18), fill=W)
    elif name == "search":
        d.ellipse(P(8, 8, 20, 20), outline=W, width=lw)
        d.line(P(18, 18, 25, 25), fill=W, width=lw * 3 // 2)
    elif name == "sort":
        for i, w in enumerate((16, 12, 8)):
            d.rectangle(P(8, 9 + i * 5, 8 + w, 10 + i * 5 + 1), fill=W)
        d.line(P(23, 9, 23, 23), fill=W, width=lw)
        d.polygon(P(20, 20, 26, 20, 23, 25), fill=W)
    elif name == "timer":
        d.ellipse(P(8, 9, 24, 25), outline=W, width=lw)
        d.line(P(16, 12, 16, 17, 20, 19), fill=W, width=lw)
        d.line(P(13, 6, 19, 6), fill=W, width=lw)
    elif name == "info":
        d.ellipse(P(14, 7, 18, 11), fill=W)
        d.rectangle(P(14, 13, 18, 25), fill=W)
    elif name == "firmware":  # chip
        d.rectangle(P(10, 10, 22, 22), outline=W, width=lw)
        for k in (12, 16, 20):
            d.line(P(k, 6, k, 9), fill=W, width=SS)
            d.line(P(k, 23, k, 26), fill=W, width=SS)
            d.line(P(6, k, 9, k), fill=W, width=SS)
            d.line(P(23, k, 26, k), fill=W, width=SS)
    elif name == "reboot":
        d.arc(P(8, 8, 24, 24), 300, 240, fill=W, width=lw)
        d.polygon(P(18, 5, 24, 9, 18, 12), fill=W)
    elif name == "poweroff":
        d.arc(P(8, 9, 24, 25), 300, 240, fill=W, width=lw)
        d.line(P(16, 6, 16, 16), fill=W, width=lw)
    elif name == "warning":
        d.rectangle(P(15, 8, 17, 19), fill=W)
        d.rectangle(P(15, 22, 17, 24), fill=W)
    elif name == "help":
        d.arc(P(11, 7, 21, 17), 180, 90, fill=W, width=lw)
        d.line(P(16, 17, 16, 20), fill=W, width=lw)
        d.rectangle(P(15, 23, 17, 25), fill=W)
    return img.resize((size, size), Image.LANCZOS)


ICONS = ["windows", "winpe", "linux", "rescue", "diagnostics", "virtualization",
         "other", "image", "search", "sort", "timer", "info", "firmware",
         "reboot", "poweroff", "warning", "help"]


# Interface scales: factor and the pixel sizes ui.cfg uses for logo and icons.
SCALES = {1: (1.0, 64, 28), 2: (1.35, 86, 38), 3: (1.8, 115, 50), 4: (2.5, 160, 70)}

ACCENT_FILL = (37, 99, 235, 255)      # selected item
ACCENT_EDGE = (29, 78, 216, 255)
PANEL_FILL = (255, 255, 255, 240)
PANEL_EDGE = (209, 213, 219, 255)
TRACK = (229, 231, 235, 255)
THUMB = (156, 163, 175, 255)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    out = sys.argv[1]
    background(out)
    logo(out)
    for name in ICONS:
        save(draw_icon(name), os.path.join(out, "icons", f"{name}.png"))
    for n, (f, logo_px, icon_px) in SCALES.items():
        r = lambda v: max(1, round(v * f))  # noqa: E731
        logo(out, logo_px, f"logo{n}.png")
        nine_slice(out, f"select{n}", r(24), r(8), ACCENT_FILL, border=ACCENT_EDGE)
        nine_slice(out, f"panel{n}", r(24), r(10), PANEL_FILL, border=PANEL_EDGE)
        # frame around the text window (messages, F5, command line): the same
        # white card as the menu panel, its border is the text padding.
        nine_slice(out, f"tbox{n}", r(48), r(16), (255, 255, 255, 255), border=PANEL_EDGE)
        nine_slice(out, f"scroll{n}", r(8), r(2), TRACK)
        nine_slice(out, f"thumb{n}", r(8), r(2), THUMB)
        for name in ICONS:
            save(draw_icon(name, icon_px), os.path.join(out, f"icons{n}", f"{name}.png"))
    print(f"theme assets written to {out}")


if __name__ == "__main__":
    main()
