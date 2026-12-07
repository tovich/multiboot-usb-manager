#!/usr/bin/env python3
"""Pictures for the Secure Boot first-boot guide of the Windows program.

Input: screenshots of the real shim 16.1 / MokManager screens, taken in QEMU
(OVMF with Secure Boot, tests/vm/qemu.py firmware "uefi-sb", 1280x800) while
enrolling the project key from the drive. Output:
manager/mbusb_manager/gui/sbguide/stepN.png — the blue frame cropped, the
item to choose outlined in red.

Usage: make-sb-guide.py SCREENSHOT_DIR
"""

import os
import sys

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
DST = os.path.join(HERE, "..", "manager", "mbusb_manager", "gui", "sbguide")
CROP = (240, 104, 1040, 672)  # the blue frame of MokManager at 1280x800

# screenshot, box of the item to choose (full-screen coordinates) or None
STEPS = [
    ("step-01-start.png", (630, 370, 662, 389)),           # OK
    ("step-02-ok.png", None),                              # Press any key
    ("step-03-mm.png", (552, 371, 734, 389)),              # Enroll key from disk
    ("step-04-keyfromdisk.png", (600, 370, 688, 389)),     # MBUSB-EFI
    ("step-05-vol.png", (504, 390, 784, 408)),             # ENROLL_THIS_KEY...cer
    ("step-06-file.png", (608, 390, 688, 408)),            # Continue
    ("step-07-cont.png", (624, 390, 664, 408)),            # Yes
    ("step-08-yes.png", (606, 352, 674, 370)),             # Reboot
]


def main() -> int:
    src = sys.argv[1]
    os.makedirs(DST, exist_ok=True)
    for i, (name, box) in enumerate(STEPS, 1):
        im = Image.open(os.path.join(src, name)).convert("RGB")
        if box:
            d = ImageDraw.Draw(im)
            x0, y0, x1, y1 = box
            # 2 px, exactly around the menu row (rows are 19 px apart)
            d.rectangle((x0, y0, x1, y1), outline=(255, 48, 48), width=2)
        im = im.crop(CROP)
        im = im.quantize(colors=32)
        im.save(os.path.join(DST, f"step{i}.png"), optimize=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
