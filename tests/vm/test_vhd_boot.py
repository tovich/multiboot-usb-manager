#!/usr/bin/env python3
"""Boot the VHD disks that the Windows program prepared (GitHub Actions,
tests/windows/test-vhd.ps1) in QEMU: proves that what Windows wrote boots.

Usage: test_vhd_boot.py DIR_WITH_VHDS
For every mbusb-*.vhd: convert to raw (qemu-img, format "vpc"), start
/ISO/Diagnostics/memtest.iso from the GRUB command line in UEFI and BIOS;
with Secure Boot (uefi-sb) the menu must refuse the unsigned Memtest86+.
"""

from __future__ import annotations

import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import test_iso  # noqa: E402


def main() -> int:
    src = sys.argv[1]
    case = next(c for c in test_iso.CASES if c[0] == "memtest86plus-9.00")
    results = []
    for vhd in sorted(glob.glob(os.path.join(src, "mbusb-*.vhd"))):
        name = os.path.basename(vhd)[len("mbusb-"):-4]
        raw = os.path.join(test_iso.OUT, "vhd-boot", name + ".img")
        os.makedirs(os.path.dirname(raw), exist_ok=True)
        subprocess.run(["qemu-img", "convert", "-f", "vpc", "-O", "raw", vhd, raw], check=True)
        for fw in ("uefi", "bios", "uefi-sb"):
            r = test_iso.run(case, fw, name, prebuilt=(raw, "/ISO/Diagnostics/memtest.iso"),
                             tag=f"windows-{name}-{fw}")
            results.append((f"windows-{name}-{fw}", r["passed"]))
    for n, ok in results:
        print(f"{'PASS' if ok else 'FAIL'}  {n}")
    return 0 if results and all(ok for _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
