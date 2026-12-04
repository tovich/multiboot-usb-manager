"""What to write to a drive, independent of the OS.

prepare_writes()  partition table + ESP volume + BIOS boot code (+ an empty
                  FAT32 data volume); the OS backend then formats the data
                  partition as exFAT/NTFS and copies the data files.
update_writes()   new ESP volume + boot code; the MBUSB partition with the
                  user's images is not touched. grubenv (timer, last image)
                  is carried over from the old ESP.
inspect()         recognise a prepared drive from its raw sectors.

All functions take/return byte offsets on the whole disk, so the same plan
is written by Linux (image file, /dev/sdX) and Windows (\\\\.\\PhysicalDriveN).
"""

from __future__ import annotations

import datetime as _dt
import random
from dataclasses import dataclass
from typing import Callable, Iterator

from . import bootcode, fat32, ptable
from . import layout as L
from .payload import GRUBENV, Payload

MIB = 1 << 20
Read = Callable[[int, int], bytes]


def _zeros(offset: int, length: int, chunk: int = MIB) -> Iterator[tuple[int, bytes]]:
    z = b"\0" * min(chunk, length)
    pos = 0
    while pos < length:
        n = min(chunk, length - pos)
        yield offset + pos, z[:n]
        pos += n


def _esp_writes(lay: L.Layout, payload: Payload, grubenv: bytes | None,
                volume_id: int) -> Iterator[tuple[int, bytes]]:
    esp = lay.esp
    base = esp.start * L.SECTOR
    for off, data in fat32.build(esp.size, payload.esp_files(grubenv), label=L.ESP_LABEL,
                                 volume_id=volume_id, hidden_sectors=esp.start,
                                 timestamp=_dt.datetime.now()):
        yield base + off, data


def _boot_writes(lay: L.Layout, payload: Payload, sector0: bytes) -> list[tuple[int, bytes]]:
    core = payload.bios["core-mbr.img" if lay.scheme == "mbr" else "core-gpt.img"]
    return list(bootcode.build(lay, payload.bios["boot.img"], core, sector0))


def prepare_writes(lay: L.Layout, payload: Payload, *,
                   seed: int | None = None) -> Iterator[tuple[int, bytes]]:
    """Everything to write for a new drive, in order.

    Old signatures are wiped first: the first and last MiB of the disk (MBR,
    GPT and its backup) and of the data partition (old file system headers,
    the NTFS backup boot sector at its end).
    """
    rnd = random.Random(seed)
    total = lay.disk_sectors * L.SECTOR
    yield from _zeros(0, MIB)
    yield from _zeros(total - MIB, MIB)
    d = lay.data
    yield from _zeros(d.start * L.SECTOR, MIB)
    yield from _zeros((d.end + 1) * L.SECTOR - MIB, MIB)
    import uuid
    writes = ptable.build(lay, disk_signature=rnd.getrandbits(32) or 1,
                          disk_guid=uuid.UUID(int=rnd.getrandbits(128), version=4),
                          part_guids={n: uuid.UUID(int=rnd.getrandbits(128), version=4)
                                      for n in ("data", "esp", "biosboot")})
    sector0 = writes[0].data
    for w in writes:
        yield w.offset, w.data
    yield from _esp_writes(lay, payload, None, rnd.getrandbits(32))
    if lay.data_fs == "fat32":
        base = d.start * L.SECTOR
        for off, data in fat32.build(d.size, {}, label=L.DATA_LABEL,
                                     volume_id=rnd.getrandbits(32), hidden_sectors=d.start):
            yield base + off, data
    yield from _boot_writes(lay, payload, sector0)


# ------------------------------------------------------------------ inspect

@dataclass
class DriveState:
    scheme: str
    layout: L.Layout
    version: str | None  # payload version on the ESP, None if unreadable
    grubenv: bytes | None
    esp_label: str


class NotPrepared(Exception):
    pass


def layout_from_table(read: Read, disk_bytes: int) -> L.Layout:
    """Our layout as found on the disk (positions are taken from the table)."""
    scheme, entries = ptable.parse(read)
    if scheme == "none":
        raise NotPrepared("no partition table")
    by_no = {e.number: e for e in entries}
    data, esp = by_no.get(1), by_no.get(2)
    if not data or not esp:
        raise NotPrepared("partitions 1 and 2 are missing")
    parts = []
    if scheme == "mbr":
        if esp.mbr_type != L.TYPE_MBR_ESP or len(entries) != 2:
            raise NotPrepared("not a MultiBoot USB partition table")
        fs = "fat32" if data.mbr_type == L.TYPE_MBR_FAT32_LBA else "exfat"
        parts = [L.Partition(1, "data", data.start, data.size, mbr_type=data.mbr_type,
                             active=data.active),
                 L.Partition(2, "esp", esp.start, esp.size, mbr_type=esp.mbr_type)]
        core_lba = 1
        if data.start < 2048:
            raise NotPrepared("no room for the boot code before partition 1")
    else:
        bb = by_no.get(3)
        if (esp.gpt_type != L.GUID_ESP or not bb or bb.gpt_type != L.GUID_BIOS_BOOT):
            raise NotPrepared("not a MultiBoot USB partition table")
        fs = "exfat"
        parts = [L.Partition(1, "data", data.start, data.size, gpt_type=data.gpt_type),
                 L.Partition(2, "esp", esp.start, esp.size, gpt_type=esp.gpt_type),
                 L.Partition(3, "biosboot", bb.start, bb.size, gpt_type=bb.gpt_type)]
        core_lba = bb.start
    return L.Layout(scheme, fs, disk_bytes // L.SECTOR, parts, core_lba=core_lba)


def inspect(read: Read, disk_bytes: int) -> DriveState:
    lay = layout_from_table(read, disk_bytes)
    base = lay.esp.start * L.SECTOR
    try:
        r = fat32.Reader(lambda o, n: read(base + o, n))
    except fat32.FatError as e:
        raise NotPrepared(f"MBUSB-EFI is not readable: {e}") from None
    v = r.read_file("multiboot/VERSION")
    env = r.read_file(GRUBENV)
    if v is None and r.label != L.ESP_LABEL:
        raise NotPrepared("not a MultiBoot USB drive")
    return DriveState(lay.scheme, lay, v.decode(errors="replace").strip() if v else None,
                      env, r.label)


def update_writes(state: DriveState, payload: Payload,
                  read: Read) -> Iterator[tuple[int, bytes]]:
    """New boot files on an existing drive; MBUSB and the table stay."""
    lay = state.layout
    yield from _esp_writes(lay, payload, state.grubenv, random.getrandbits(32))
    yield from _boot_writes(lay, payload, read(0, L.SECTOR))


def verify_esp(read: Read, state: DriveState,
               progress: Callable[[int, int], None] | None = None,
               cancel: Callable[[], bool] | None = None) -> list[str]:
    """Check the boot files on the drive against the manifest stored with them.

    Returns a list of problems (empty: all files present and intact).
    PROGRESS(done bytes, total bytes) is called after every file; when
    CANCEL() returns true, images.Cancelled is raised between files.
    """
    import hashlib
    from .images import Cancelled
    base = state.layout.esp.start * L.SECTOR
    r = fat32.Reader(lambda o, n: read(base + o, n))
    man = r.read_file("multiboot/manifest.sha256")
    if man is None:
        return ["нет multiboot/manifest.sha256 на разделе MBUSB-EFI"]
    files = []
    for line in man.decode(errors="replace").splitlines():
        digest, _, path = line.strip().partition("  ")
        if path.startswith("esp/"):  # bios/ files: checked by comparing the boot sectors
            st = r.stat(path[4:])
            files.append((digest, path[4:], st[1] if st and not st[2] else 0))
    total, done = sum(f[2] for f in files), 0
    problems = []
    for digest, path, size in files:
        if cancel and cancel():
            raise Cancelled()
        data = r.read_file(path)
        if data is None:
            problems.append(f"нет файла {path}")
        elif hashlib.sha256(data).hexdigest() != digest:
            problems.append(f"файл повреждён: {path}")
        done += size
        if progress:
            progress(done, total)
    env = r.read_file(GRUBENV)
    if env is None or len(env) != 1024:
        problems.append("повреждён boot/grub/grubenv")
    return problems


def verify_bootcode(read: Read, state: DriveState, payload: Payload) -> list[str]:
    """Compare the BIOS boot code on the drive with what PAYLOAD would write."""
    sector0 = read(0, L.SECTOR)
    problems = []
    for off, data in _boot_writes(state.layout, payload, sector0):
        if read(off, len(data)) != data:
            problems.append("загрузочный код BIOS " + ("в MBR" if off == 0 else "(core.img)")
                            + " отличается от этой версии программы")
    return problems
