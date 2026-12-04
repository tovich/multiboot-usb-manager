"""Command-line interface.

Linux (root):
  mbusb image create OUT.img --size 2G [--scheme mbr|gpt] [--fs exfat|ntfs|fat32]
                     --payload out/payload [--add SRC=DEST ...]
  mbusb image add    IMG SRC=DEST [SRC=DEST ...]      copy files to the MBUSB partition
  mbusb image esp    IMG SRC=DEST [SRC=DEST ...]      copy files to the MBUSB-EFI partition
  mbusb device prepare /dev/sdX --payload out/payload [--scheme ...] [--fs ...]
                     --confirm sdX                     (refuses non-USB/system disks)
  mbusb layout --size 64G [--scheme ...]               print the partition layout

Any system (Windows: run as administrator), through the same backend as the GUI:
  mbusb disks [--json] [--all]                         USB drives (--all: every disk + why refused)
  mbusb prepare --disk N [--scheme mbr|gpt] [--fs exfat|ntfs|fat32] --confirm N
  mbusb update  --disk N                               new boot files, images stay
  mbusb add     --disk N FILE [FILE ...]               copy images (ISO/<category>/), SHA256 to images.ini
  mbusb ls      --disk N                               images as the boot menu sees them
  mbusb check   --disk N                               verify boot files and settings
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
    # Windows: a pipe or file gets the ANSI code page by default, which has no
    # Cyrillic; the console itself is Unicode anyway.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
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

    dk = sub.add_parser("disks")
    dk.add_argument("--json", action="store_true")
    dk.add_argument("--all", action="store_true")
    for name in ("prepare", "update", "add", "ls", "check"):
        sp = sub.add_parser(name)
        sp.add_argument("--disk", type=int, required=True)
        if name == "prepare":
            sp.add_argument("--scheme", choices=L.SCHEMES)
            sp.add_argument("--fs", choices=L.FILESYSTEMS, default="exfat")
            sp.add_argument("--confirm", type=int, required=True,
                            help="repeat the disk number to confirm erasing it")
            sp.add_argument("--cards", action="store_true", help="allow SD/MMC card readers")
        if name == "add":
            sp.add_argument("files", nargs="+")
        sp.add_argument("--payload")

    a = ap.parse_args(argv)
    if a.cmd in ("disks", "prepare", "update", "add", "ls", "check"):
        return device_cmd(a)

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


def device_cmd(a) -> int:
    import json
    import os

    from .core import drive, images as I, payload as P, safety
    from .platform import get_backend, payload_path

    be = get_backend()
    disks = be.list_disks()
    if a.cmd == "disks":
        rows = []
        for d in disks:
            bad = safety.refusals(d)
            if not a.all and d.bus not in ("USB", "SD", "MMC") and bad:
                continue
            rows.append({"number": d.number, "model": d.model, "serial": d.serial,
                         "size": d.size, "bus": d.bus, "letters": d.letters,
                         "location": d.location, "refused": bad})
        if a.json:
            print(json.dumps(rows, ensure_ascii=True, indent=1))
        else:
            for r in rows:
                print(f"{r['number']:3}  {r['bus']:20} {r['size'] / 1e9:8.1f} GB  {r['model']}  "
                      f"serial {r['serial'] or '-'}  {' '.join(x + ':' for x in r['letters'])}"
                      + (f"\n      refused: {'; '.join(r['refused'])}" if r["refused"] else ""))
        return 0
    d = next((x for x in disks if x.number == a.disk), None)
    if d is None:
        print(f"disk {a.disk} not found", file=sys.stderr)
        return 2
    pl_path = a.payload or payload_path()
    if a.cmd == "prepare":
        bad = safety.refusals(d, allow_cards=a.cards)
        if bad:
            print("REFUSED: " + "; ".join(bad), file=sys.stderr)
            return 3
        if a.confirm != d.number:
            print(f"--confirm must be {d.number}", file=sys.stderr)
            return 3
        print("ERASING " + d.describe())
        root = be.prepare(d, a.scheme or L.recommended_scheme(d.size), a.fs, P.load(pl_path),
                          allow_cards=a.cards, log=print)
        print(f"prepared, MBUSB at {root}")
        print("Secure Boot: on first boot enroll ENROLL_THIS_KEY_IN_MOKMANAGER.cer "
              "(MBUSB-EFI) in MokManager: Enroll key from disk (see docs/SECURE-BOOT.md)")
        return 0
    try:
        state = be.inspect(d)
    except drive.NotPrepared as e:
        print(f"disk {d.number} is not a MultiBoot USB drive: {e}", file=sys.stderr)
        return 4
    if a.cmd == "update":
        if safety.refusals(d):
            print("REFUSED: " + "; ".join(safety.refusals(d)), file=sys.stderr)
            return 3
        be.update(d, P.load(pl_path), log=print)
        print("boot files updated")
        return 0
    root = be.data_root(d, state)
    if a.cmd == "add":
        fs = next((p.fs for p in d.partitions if p.offset == state.layout.data.start * 512), "")
        for f in a.files:
            rel = I.target_path(root, f)
            sha = I.copy_image(f, root, rel, fs=fs.lower())
            I.set_image_options(root, rel, sha256=sha)
            print(f"{rel}  sha256 {sha}  fragments {be.fragments(os.path.join(root, rel.lstrip('/')))}")
        return 0
    if a.cmd == "ls":
        print(f"MultiBoot USB {state.version}, {state.scheme}, MBUSB at {root}")
        for img in I.list_images(root):
            print(f"{img.rel}  [{img.category}]  {img.size}  {img.title}"
                  + ("  (hidden)" if img.hidden else ""))
        return 0
    if a.cmd == "check":
        if sys.platform == "win32":
            from .platform.windows.winio import PhysicalDrive
            with PhysicalDrive(d.number) as pd:
                probs = drive.verify_esp(pd.read, state)
                pl = P.load(pl_path)
                if pl.version == state.version:
                    probs += drive.verify_bootcode(pd.read, state, pl)
        else:
            fd = os.open(d.path, os.O_RDONLY)
            try:
                rd = lambda o, n: os.pread(fd, n, o)  # noqa: E731
                probs = drive.verify_esp(rd, state)
                pl = P.load(pl_path)
                if pl.version == state.version:
                    probs += drive.verify_bootcode(rd, state, pl)
            finally:
                os.close(fd)
        for p in probs:
            print("PROBLEM: " + p)
        print("OK" if not probs else f"{len(probs)} problem(s)")
        return 0 if not probs else 5
    return 1


if __name__ == "__main__":
    sys.exit(main())
