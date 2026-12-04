"""Linux backend with the same interface as the Windows one (GUI, CLI, tests).

Disks come from lsblk; writing uses core.drive like on Windows. A loop
device counts as a disk only for tests (core.safety: MBUSB_TEST_VHD must be
its backing file), which lets the whole GUI path be tested on an image file.
Needs root.
"""

from __future__ import annotations

import json
import os
import subprocess
import time

from ...core import drive, payload as payload_mod, safety
from ...core import layout as L
from ...core.safety import DiskInfo, PartInfo
from . import disk as D


class BackendError(RuntimeError):
    pass


def _run(*cmd: str) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise BackendError(f"{' '.join(cmd)}: {p.stderr.strip()}")
    return p.stdout


def _sys_mount_sources() -> set[str]:
    out = set()
    for mnt in ("/", "/boot", "/boot/efi", "/usr", "/var"):
        p = subprocess.run(["findmnt", "-n", "-o", "SOURCE", mnt], capture_output=True, text=True)
        if p.stdout.strip():
            out.add(os.path.realpath(p.stdout.strip()))
    return out


def _swaps() -> set[str]:
    try:
        with open("/proc/swaps") as f:
            return {os.path.realpath(line.split()[0]) for line in f.readlines()[1:] if line.strip()}
    except OSError:
        return set()


class LinuxBackend:
    name = "linux"

    def list_disks(self) -> list[DiskInfo]:
        j = json.loads(_run("lsblk", "-J", "-b", "-o",
                            "NAME,PATH,SIZE,MODEL,SERIAL,TRAN,RM,TYPE,RO,LOG-SEC,WWN,"
                            "MOUNTPOINTS,FSTYPE,LABEL,PARTN"))
        sysdev, swaps = _sys_mount_sources(), _swaps()
        disks = []
        for n, b in enumerate(j.get("blockdevices", [])):
            if b.get("type") not in ("disk", "loop"):
                continue
            name = b["name"]
            location = ""
            if b["type"] == "loop":
                try:
                    with open(f"/sys/block/{name}/loop/backing_file") as f:
                        location = f.read().strip()
                except OSError:
                    continue
            parts = []
            sys_here = swap_here = False
            for c in b.get("children") or []:
                mps = [m for m in (c.get("mountpoints") or []) if m]
                try:
                    with open(f"/sys/class/block/{c['name']}/start") as f:
                        start = int(f.read()) * 512
                except OSError:
                    start = 0
                real = os.path.realpath(c["path"])
                sys_here |= real in sysdev
                swap_here |= real in swaps
                parts.append(PartInfo(number=int(c.get("partn") or 0), offset=start,
                                      size=int(c.get("size") or 0),
                                      letter="", fs=c.get("fstype") or "",
                                      label=c.get("label") or "",
                                      volume_paths=mps))
            bus = {"usb": "USB", "sata": "SATA", "nvme": "NVMe", "mmc": "MMC",
                   "ata": "ATA", "scsi": "SCSI"}.get((b.get("tran") or "").lower(),
                                                     "Loop" if b["type"] == "loop" else "Unknown")
            # The number is the position in lsblk output: stable within a session.
            disks.append(DiskInfo(
                number=n, path=b["path"], model=(b.get("model") or "").strip(),
                serial=(b.get("serial") or "").strip(), size=int(b.get("size") or 0), bus=bus,
                is_system=sys_here, is_boot=sys_here, readonly=bool(b.get("ro")),
                sector_size=int(b.get("log-sec") or 512), location=location,
                unique_id=b.get("wwn") or b["path"], partitions=sorted(parts, key=lambda p: p.offset),
                system_root=sys_here, pagefile=swap_here))
        return disks

    def find(self, number: int) -> DiskInfo | None:
        return next((d for d in self.list_disks() if d.number == number), None)

    def inspect(self, d: DiskInfo) -> drive.DriveState:
        fd = os.open(d.path, os.O_RDONLY)
        try:
            return drive.inspect(lambda o, n: os.pread(fd, n, o), d.size)
        finally:
            os.close(fd)

    def data_root(self, d: DiskInfo, state: drive.DriveState, assign: bool = True) -> str | None:
        off = state.layout.data.start * L.SECTOR
        part = next((p for p in d.partitions if p.offset == off), None)
        if part is None:
            return None
        if part.volume_paths:
            return part.volume_paths[0]
        if not assign:
            return None
        dev = D._part_dev(d.path, part.number)
        mp = f"/run/mbusb/{os.path.basename(dev)}"
        os.makedirs(mp, exist_ok=True)
        fs = part.fs or _run("blkid", "-o", "value", "-s", "TYPE", dev).strip()
        if fs == "ntfs":
            _run("mount", "-t", "ntfs-3g", dev, mp)
        else:
            _run("mount", dev, mp)
        return mp

    def fragments(self, path: str) -> int | None:
        p = subprocess.run(["filefrag", path], capture_output=True, text=True)
        try:
            return int(p.stdout.rsplit(":", 1)[1].split()[0])
        except (IndexError, ValueError):
            return None

    def _unmount_all(self, d: DiskInfo) -> None:
        for p in d.partitions:
            for m in p.volume_paths:
                _run("umount", m)

    def prepare(self, confirmed: DiskInfo, scheme: str, fs: str, pl: payload_mod.Payload, *,
                allow_cards: bool = False, progress=None, log=print) -> str:
        now = self.find(confirmed.number)
        if now is None or not safety.same_disk(confirmed, now):
            raise BackendError("Диск изменился после подтверждения. Ничего не записано.")
        bad = safety.refusals(now, allow_cards=allow_cards)
        if bad:
            raise BackendError("Запись запрещена: " + "; ".join(bad))
        self._unmount_all(now)
        lay = L.compute(now.size, scheme, fs)
        writes = list(drive.prepare_writes(lay, pl))
        total = sum(len(x) for _, x in writes)
        done = 0
        fd = os.open(now.path, os.O_RDWR)
        try:
            for off, data in writes:
                os.pwrite(fd, data, off)
                done += len(data)
                if progress:
                    progress(done, total)
            os.fsync(fd)
        finally:
            os.close(fd)
        _run("partprobe", now.path)
        subprocess.run(["udevadm", "settle"])
        dev = D._part_dev(now.path, 1)
        if fs != "fat32":
            D._mkfs(dev, fs, L.DATA_LABEL)
        time.sleep(0.5)
        d2 = self.find(now.number)
        root = self.data_root(d2, self.inspect(d2))
        D.write_data_files(root, pl)
        return root

    def update(self, confirmed: DiskInfo, pl: payload_mod.Payload, *, progress=None, log=print):
        d = self.find(confirmed.number)
        if d is None or not safety.same_disk(confirmed, d):
            raise BackendError("Диск изменился. Ничего не записано.")
        if d.system_root or d.pagefile:
            raise BackendError("Это системный диск. Ничего не записано.")
        fd = os.open(d.path, os.O_RDWR)
        try:
            read = lambda o, n: os.pread(fd, n, o)  # noqa: E731
            state = drive.inspect(read, d.size)
            esp_off = state.layout.esp.start * L.SECTOR
            for p in d.partitions:
                if p.offset == esp_off:
                    for m in p.volume_paths:
                        _run("umount", m)
            writes = list(drive.update_writes(state, pl, read))
            total, done = sum(len(x) for _, x in writes), 0
            for off, data in writes:
                os.pwrite(fd, data, off)
                done += len(data)
                if progress:
                    progress(done, total)
            os.fsync(fd)
        finally:
            os.close(fd)
        return state
