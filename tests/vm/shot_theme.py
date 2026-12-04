#!/usr/bin/env python3
"""Screenshots of the boot menu at several native screen sizes.

Usage: shot_theme.py [WxH ...]
       (default 800x600 1024x768 1280x800 1600x900 1920x1080 2560x1440)
1366x768 is not in the list: QEMU's std VGA rounds the width to 1360 while
OVMF reports 1366, so the screendump is sheared (an emulator artefact).
UEFI: the firmware itself starts in this mode (OVMF PlatformConfig), as a
laptop firmware does with the native mode of its panel; GRUB "auto" keeps
it. BIOS: the screen reports the mode through EDID (VBE DDC). Output: $OUT/theme-shots/<fw>-<WxH>-{menu,console}.png
Checks that GRUB picked the native mode (mbusb_screen_w/h) and the scale.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from qemu import VM  # noqa: E402

OUT = os.environ.get("OUT", os.path.join(HERE, "..", "..", "out"))


def expected_scale(h: int) -> str:
    return "1" if h < 900 else "2" if h < 1300 else "3" if h < 2000 else "4"


def main() -> int:
    sizes = sys.argv[1:] or ["800x600", "1024x768", "1280x800", "1600x900", "1920x1080",
                             "2560x1440"]
    work = os.path.join(OUT, "theme-shots")
    os.makedirs(work, exist_ok=True)
    image = os.path.join(work, "disk.img")
    subprocess.run([os.path.join(HERE, "build-image.sh"), image, "mbr", "exfat", "512M"],
                   check=True, stdout=subprocess.DEVNULL, env=dict(os.environ, OUT=OUT))
    bad = 0
    for fw in ("uefi", "bios"):
        for size in sizes:
            w, h = (int(x) for x in size.split("x"))
            name = f"{fw}-{size}"
            vm = VM(image, work, fw, "xhci", name=name, vga=f"VGA,xres={w},yres={h}")
            vm.fw_resolution = (w, h)  # UEFI: the firmware starts in this mode
            with vm:
                vm.wait_serial("GNU GRUB  version", timeout=300)
                time.sleep(4)
                os.replace(vm.screenshot("menu"), os.path.join(work, f"{name}-menu.png"))
                vm.keys("c")
                time.sleep(1)
                vm.type_text("echo SCREEN=[$mbusb_screen_w x $mbusb_screen_h] SCALE=[$mbusb_scale]")
                vm.keys("ret")
                time.sleep(2)
                log = open(vm.serial, errors="replace").read()
                got = log.rsplit("SCREEN=[", 1)[-1][:40]
                # VBE (BIOS) has no 1366-wide mode: GRUB takes the largest
                # mode not bigger than the native one, 1280x768.
                ww = 1280 if (fw == "bios" and w == 1366) else w
                want = f"{ww} x {h}] SCALE=[{expected_scale(h)}]"
                ok = got.startswith(want)
                bad += not ok
                print(f"{'PASS' if ok else 'FAIL'}  {name}: SCREEN=[{got.split(chr(10))[0]}")
                os.replace(vm.screenshot("console"), os.path.join(work, f"{name}-console.png"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
