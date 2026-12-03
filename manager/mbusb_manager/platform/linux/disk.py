"""Linux backend: prepare a disk image or a real USB drive.

Used for building test images for QEMU and as a Linux command-line tool.
Needs root (losetup, mkfs, mount) and: util-linux (sfdisk, losetup), gdisk
(sgdisk), exfatprogs, ntfs-3g (mkfs.ntfs), dosfstools.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
import time

from ...core import bootcode, layout as L


class DiskError(RuntimeError):
    pass


def run(*cmd: str, input: str | None = None) -> str:
    p = subprocess.run(cmd, input=input, capture_output=True, text=True)
    if p.returncode != 0:
        raise DiskError(f"{' '.join(cmd)} failed ({p.returncode}): {p.stderr.strip()}")
    return p.stdout


# ---------------------------------------------------------------- safety

def _sysfs_block(dev: str) -> str:
    return os.path.join("/sys/class/block", os.path.basename(os.path.realpath(dev)))


def device_info(dev: str) -> dict:
    out = run("lsblk", "-J", "-b", "-d", "-o",
              "NAME,PATH,SIZE,MODEL,SERIAL,TRAN,RM,TYPE,HOTPLUG", dev)
    import json
    return json.loads(out)["blockdevices"][0]


def check_device_safe(dev: str) -> dict:
    """Refuse anything that is not a whole, removable/USB, unused disk."""
    real = os.path.realpath(dev)
    info = device_info(real)
    if info.get("type") != "disk":
        raise DiskError(f"{dev} is not a whole disk")
    if info.get("tran") != "usb" and not info.get("rm") and not info.get("hotplug"):
        raise DiskError(f"{dev} is not a USB/removable drive (transport: {info.get('tran')})")
    # the disk that holds / or /boot is never acceptable
    for mnt in ("/", "/boot", "/boot/efi"):
        src = subprocess.run(["findmnt", "-n", "-o", "SOURCE", mnt],
                             capture_output=True, text=True).stdout.strip()
        if src:
            parent = subprocess.run(["lsblk", "-n", "-o", "PKNAME", src],
                                    capture_output=True, text=True).stdout.strip()
            if parent and os.path.basename(real) in parent.split():
                raise DiskError(f"{dev} contains {mnt} of this system")
    mounted = run("lsblk", "-n", "-o", "MOUNTPOINTS", real).split()
    if mounted:
        raise DiskError(f"{dev} has mounted file systems: {', '.join(mounted)}")
    return info


# ---------------------------------------------------------------- steps

def _partition(target: str, lay: L.Layout) -> None:
    if lay.scheme == "mbr":
        lines = ["label: dos", "unit: sectors", ""]
        for p in sorted(lay.partitions, key=lambda p: p.number):
            boot = ", bootable" if p.active else ""
            lines.append(f"start={p.start}, size={p.size}, type={p.mbr_type:x}{boot}")
        run("sfdisk", "--no-reread", "--no-tell-kernel", "-q", "--wipe", "always",
            target, input="\n".join(lines) + "\n")
        return
    run("sgdisk", "--zap-all", target)
    args = ["sgdisk"]
    names = {"data": L.DATA_LABEL, "esp": L.ESP_LABEL, "biosboot": "BIOSBOOT"}
    for p in sorted(lay.partitions, key=lambda p: p.number):
        args += ["-n", f"{p.number}:{p.start}:{p.end}", "-t", f"{p.number}:{p.gpt_type}",
                 "-c", f"{p.number}:{names[p.name]}"]
    run(*args, target)


@contextlib.contextmanager
def _loop(image: str):
    dev = run("losetup", "-P", "--show", "-f", image).strip()
    try:
        run("udevadm", "settle")
        yield dev
    finally:
        subprocess.run(["losetup", "-d", dev])


def _part_dev(disk: str, n: int) -> str:
    base = os.path.realpath(disk)
    sep = "p" if base[-1].isdigit() else ""
    path = f"{base}{sep}{n}"
    for _ in range(50):
        if os.path.exists(path):
            return path
        time.sleep(0.1)
    raise DiskError(f"partition device {path} did not appear")


def _mkfs(dev: str, fs: str, label: str) -> None:
    if fs == "exfat":
        run("mkfs.exfat", "-L", label, dev)
    elif fs == "ntfs":
        run("mkfs.ntfs", "-Q", "-F", "-L", label, dev)
    elif fs == "fat32":
        run("mkfs.fat", "-F", "32", "-n", label, dev)
    else:
        raise DiskError(f"unknown fs {fs}")


@contextlib.contextmanager
def mounted(dev: str, fs: str):
    d = tempfile.mkdtemp(prefix="mbusb-")
    try:
        if fs == "ntfs":
            run("mount", "-t", "ntfs-3g", dev, d)
        else:
            run("mount", dev, d)
        try:
            yield d
        finally:
            run("sync")
            run("umount", d)
    finally:
        os.rmdir(d)


def copy_tree(src: str, dst: str) -> None:
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        tdir = os.path.join(dst, rel) if rel != "." else dst
        os.makedirs(tdir, exist_ok=True)
        for f in files:
            shutil.copyfile(os.path.join(root, f), os.path.join(tdir, f))


def _write_bootcode(disk: str, lay: L.Layout, payload: str) -> None:
    with open(os.path.join(payload, "bios", "boot.img"), "rb") as f:
        boot_img = f.read()
    core_name = "core-mbr.img" if lay.scheme == "mbr" else "core-gpt.img"
    with open(os.path.join(payload, "bios", core_name), "rb") as f:
        core_img = f.read()
    fd = os.open(disk, os.O_RDWR)
    try:
        sector0 = os.pread(fd, L.SECTOR, 0)
        for off, data in bootcode.build(lay, boot_img, core_img, sector0):
            if os.pwrite(fd, data, off) != len(data):
                raise DiskError("short write")
        os.fsync(fd)
    finally:
        os.close(fd)


def prepare(target: str, lay: L.Layout, payload: str, extra: list[tuple[str, str]] = ()) -> None:
    """Partition, format and populate TARGET (whole-disk device or image)."""
    _partition(target, lay)
    is_image = os.path.isfile(target)
    cm = _loop(target) if is_image else contextlib.nullcontext(target)
    with cm as disk:
        if not is_image:
            run("partprobe", disk)
            run("udevadm", "settle")
        data_dev = _part_dev(disk, lay.data.number)
        esp_dev = _part_dev(disk, lay.esp.number)
        _mkfs(data_dev, lay.data_fs, L.DATA_LABEL)
        _mkfs(esp_dev, "fat32", L.ESP_LABEL)
        with mounted(esp_dev, "vfat") as m:
            copy_tree(os.path.join(payload, "esp"), m)
        with mounted(data_dev, lay.data_fs) as m:
            copy_tree(os.path.join(payload, "data"), m)
            for src, dest in extra:
                place(m, src, dest)
        _write_bootcode(disk, lay, payload)


def place(mountpoint: str, src: str, dest: str) -> None:
    target = os.path.join(mountpoint, dest.lstrip("/"))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if os.path.isdir(src):
        copy_tree(src, target)
    else:
        shutil.copyfile(src, target)


def create_image(path: str, size_bytes: int, scheme: str, fs: str, payload: str,
                 extra: list[tuple[str, str]] = ()) -> L.Layout:
    lay = L.compute(size_bytes, scheme, fs)
    with open(path, "wb") as f:
        f.truncate(size_bytes)
    prepare(path, lay, payload, extra)
    return lay


@contextlib.contextmanager
def image_partition(path: str, which: str):
    """Mount the data ('data') or ESP ('esp') partition of an image."""
    with _loop(path) as disk:
        fs = run("blkid", "-o", "value", "-s", "TYPE", _part_dev(disk, 1 if which == "data" else 2)).strip()
        dev = _part_dev(disk, 1 if which == "data" else 2)
        with mounted(dev, "ntfs" if fs == "ntfs" else fs) as m:
            yield m
