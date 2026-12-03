"""Command-line interface.

Linux (root):
  mbusb image create OUT.img --size 2G [--scheme mbr|gpt] [--fs exfat|ntfs|fat32]
                     --payload out/payload [--add SRC=DEST ...]
  mbusb image add    IMG SRC=DEST [SRC=DEST ...]      copy files to the MBUSB partition
  mbusb image esp    IMG SRC=DEST [SRC=DEST ...]      copy files to the MBUSB-EFI partition
  mbusb device prepare /dev/sdX --payload out/payload [--scheme ...] [--fs ...]
                     --confirm sdX                     (refuses non-USB/system disks)
  mbusb layout --size 64G [--scheme ...]               print the partition layout
"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .core import layout as L


def parse_size(s: str) -> int:
    units = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}
    s = s.strip().upper().rstrip("B").rstrip("I")
    if s and s[-1] in units:
        return int(float(s[:-1]) * units[s[-1]])
    return int(s)


def pairs(items: list[str]) -> list[tuple[str, str]]:
    out = []
    for it in items or []:
        if "=" not in it:
            raise SystemExit(f"expected SRC=DEST, got {it!r}")
        src, dest = it.split("=", 1)
        out.append((src, dest))
    return out


def print_layout(lay: L.Layout) -> None:
    print(f"scheme {lay.scheme}, data fs {lay.data_fs}, {lay.disk_sectors} sectors")
    for p in sorted(lay.partitions, key=lambda p: p.start):
        t = f"0x{p.mbr_type:02x}" if p.mbr_type is not None else p.gpt_type
        print(f"  #{p.number} {p.name:9} start {p.start:>12} size {p.size:>12} "
              f"({p.size * L.SECTOR / (1 << 20):.0f} MiB) type {t}{' active' if p.active else ''}")
    print(f"  core.img at LBA {lay.core_lba}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mbusb", description=f"MultiBoot USB Manager {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    lp = sub.add_parser("layout")
    lp.add_argument("--size", required=True)
    lp.add_argument("--scheme", choices=L.SCHEMES)
    lp.add_argument("--fs", choices=L.FILESYSTEMS, default="exfat")

    ip = sub.add_parser("image")
    isub = ip.add_subparsers(dest="icmd", required=True)
    ic = isub.add_parser("create")
    ic.add_argument("out")
    ic.add_argument("--size", required=True)
    ic.add_argument("--scheme", choices=L.SCHEMES, default="mbr")
    ic.add_argument("--fs", choices=L.FILESYSTEMS, default="exfat")
    ic.add_argument("--payload", required=True)
    ic.add_argument("--add", action="append")
    ia = isub.add_parser("add")
    ia.add_argument("image")
    ia.add_argument("items", nargs="+")
    ie = isub.add_parser("esp")
    ie.add_argument("image")
    ie.add_argument("items", nargs="+")

    dp = sub.add_parser("device")
    dsub = dp.add_subparsers(dest="dcmd", required=True)
    dpp = dsub.add_parser("prepare")
    dpp.add_argument("device")
    dpp.add_argument("--payload", required=True)
    dpp.add_argument("--scheme", choices=L.SCHEMES)
    dpp.add_argument("--fs", choices=L.FILESYSTEMS, default="exfat")
    dpp.add_argument("--confirm", required=True,
                     help="repeat the device name (e.g. sdb) to confirm erasing it")

    a = ap.parse_args(argv)

    if a.cmd == "layout":
        size = parse_size(a.size)
        print_layout(L.compute(size, a.scheme or L.recommended_scheme(size), a.fs))
        return 0

    from .platform.linux import disk as D

    if a.cmd == "image":
        if a.icmd == "create":
            lay = D.create_image(a.out, parse_size(a.size), a.scheme, a.fs, a.payload, pairs(a.add))
            print_layout(lay)
            print(f"image ready: {a.out}")
        else:
            with D.image_partition(a.image, "data" if a.icmd == "add" else "esp") as m:
                for src, dest in pairs(a.items):
                    D.place(m, src, dest)
        return 0

    if a.cmd == "device" and a.dcmd == "prepare":
        import os
        info = D.check_device_safe(a.device)
        name = os.path.basename(os.path.realpath(a.device))
        if a.confirm != name:
            raise SystemExit(f"--confirm must be {name!r}")
        size = int(info["size"])
        lay = L.compute(size, a.scheme or L.recommended_scheme(size), a.fs)
        print(f"Erasing {info['path']}: {info.get('model')} serial {info.get('serial')} "
              f"{size / 1e9:.1f} GB")
        print_layout(lay)
        D.prepare(info["path"], lay, a.payload)
        print("done")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
