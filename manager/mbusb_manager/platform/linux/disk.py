"""Linux backend: prepare a disk image or a real USB drive.

Used for building test images for QEMU and as a Linux command-line tool.
Needs root (losetup, mkfs, mount) and: util-linux (losetup, partprobe),
exfatprogs, ntfs-3g (mkfs.ntfs). The partition table, the ESP and the boot
code are written by core.drive, like on Windows.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
import time

from ...core import drive, layout as L
from ...core import payload as payload_mod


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
# Partition table, ESP and boot code come from core.drive (the same plan the
# Windows tool writes); only the exFAT/NTFS data file system is made by mkfs.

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


def _write_plan(target: str, writes) -> None:
    fd = os.open(target, os.O_RDWR)
    try:
        for off, data in writes:
            if os.pwrite(fd, data, off) != len(data):
                raise DiskError("short write")
        os.fsync(fd)
    finally:
        os.close(fd)


def write_data_files(mountpoint: str, pl: payload_mod.Payload) -> None:
    for d in pl.data_dirs:
        os.makedirs(os.path.join(mountpoint, d), exist_ok=True)
    for rel, data in pl.data.items():
        t = os.path.join(mountpoint, rel)
        os.makedirs(os.path.dirname(t), exist_ok=True)
        with open(t, "wb") as f:
            f.write(data)


def prepare(target: str, lay: L.Layout, payload: str, extra: list[tuple[str, str]] = ()) -> None:
    """Partition, format and populate TARGET (whole-disk device or image)."""
    pl = payload_mod.load(payload)
    _write_plan(target, drive.prepare_writes(lay, pl))
    is_image = os.path.isfile(target)
    cm = _loop(target) if is_image else contextlib.nullcontext(target)
    with cm as disk:
        if not is_image:
            run("partprobe", disk)
            run("udevadm", "settle")
        data_dev = _part_dev(disk, lay.data.number)
        if lay.data_fs != "fat32":
            _mkfs(data_dev, lay.data_fs, L.DATA_LABEL)
        with mounted(data_dev, "vfat" if lay.data_fs == "fat32" else lay.data_fs) as m:
            write_data_files(m, pl)
            for src, dest in extra:
                place(m, src, dest)


def update(target: str, payload: str) -> drive.DriveState:
    """Replace the boot files (ESP, boot code); MBUSB is not touched."""
    pl = payload_mod.load(payload)
    size = _size(target)
    fd = os.open(target, os.O_RDONLY)
    try:
        def read(off, n):
            return os.pread(fd, n, off)
        state = drive.inspect(read, size)
        writes = list(drive.update_writes(state, pl, read))
    finally:
        os.close(fd)
    _write_plan(target, writes)
    return state


def _size(target: str) -> int:
    if os.path.isfile(target):
        return os.path.getsize(target)
    fd = os.open(target, os.O_RDONLY)
    try:
        return os.lseek(fd, 0, os.SEEK_END)
    finally:
        os.close(fd)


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
