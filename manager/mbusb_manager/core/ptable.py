"""Partition tables (MBR and GPT) for a Layout, as raw sectors.

The Windows tool writes these sectors to \\\\.\\PhysicalDriveN itself, so the
result does not depend on what diskpart/Storage cmdlets allow (they cannot
create an MBR partition of type 0xEF). The Linux backend uses the same code,
so the QEMU tests check exactly what the Windows tool writes.

MBR: sector 0 with an empty boot code area (bootcode.py fills it later),
     disk signature at 0x1B8, four entries at 0x1BE, 0x55AA.
GPT: protective MBR (one 0xEE entry), primary header at LBA 1, 128 entries
     of 128 bytes at LBA 2..33, backup entries at the end of the disk and
     the backup header in the last sector (UEFI 2.10, chapter 5).

Also parses sector 0 / the GPT header back, to recognise a prepared drive.
"""

from __future__ import annotations

import struct
import uuid
import zlib
from dataclasses import dataclass

from .layout import SECTOR, Layout

GPT_ENTRIES = 128
GPT_ENTRY_SIZE = 128
GPT_ENTRY_SECTORS = GPT_ENTRIES * GPT_ENTRY_SIZE // SECTOR  # 32
GPT_SIGNATURE = b"EFI PART"
GPT_REVISION = 0x00010000
GPT_HEADER_SIZE = 92

NAMES = {"data": "MBUSB", "esp": "MBUSB-EFI", "biosboot": "BIOSBOOT"}


class PartitionTableError(ValueError):
    pass


@dataclass
class Write:
    """Bytes to put at a byte offset of the disk."""
    offset: int
    data: bytes


def _chs(lba: int) -> bytes:
    """CHS for 255 heads / 63 sectors, clamped to 1023/254/63 (as fdisk)."""
    heads, spt = 255, 63
    c = lba // (heads * spt)
    if c > 1023:
        return bytes((254, 0xFF, 0xFF))
    h = (lba // spt) % heads
    s = lba % spt + 1
    return bytes((h, ((c >> 2) & 0xC0) | s, c & 0xFF))


def _mbr_entry(active: bool, ptype: int, start: int, size: int) -> bytes:
    if start >= 2**32 or size >= 2**32:
        raise PartitionTableError("partition beyond 2 TiB in an MBR table")
    return (bytes((0x80 if active else 0x00,)) + _chs(start) + bytes((ptype,))
            + _chs(start + size - 1) + struct.pack("<II", start, size))


def mbr_sector(entries: list[bytes], disk_signature: int) -> bytes:
    if len(entries) > 4:
        raise PartitionTableError("an MBR holds at most 4 partitions")
    b = bytearray(SECTOR)
    struct.pack_into("<I", b, 0x1B8, disk_signature & 0xFFFFFFFF)
    for i, e in enumerate(entries):
        b[0x1BE + 16 * i:0x1BE + 16 * (i + 1)] = e
    b[510:512] = b"\x55\xaa"
    return bytes(b)


def _guid_bytes(g: str | uuid.UUID) -> bytes:
    return (g if isinstance(g, uuid.UUID) else uuid.UUID(g)).bytes_le


def _gpt_header(current: int, backup: int, first_usable: int, last_usable: int,
                disk_guid: uuid.UUID, entries_lba: int, entries_crc: int) -> bytes:
    h = bytearray(struct.pack(
        "<8sIIIIQQQQ16sQIII",
        GPT_SIGNATURE, GPT_REVISION, GPT_HEADER_SIZE, 0, 0,
        current, backup, first_usable, last_usable,
        disk_guid.bytes_le, entries_lba, GPT_ENTRIES, GPT_ENTRY_SIZE, entries_crc))
    struct.pack_into("<I", h, 16, zlib.crc32(bytes(h)) & 0xFFFFFFFF)
    return bytes(h) + b"\0" * (SECTOR - len(h))


def build(lay: Layout, disk_signature: int | None = None,
          disk_guid: uuid.UUID | None = None,
          part_guids: dict[str, uuid.UUID] | None = None) -> list[Write]:
    """Sectors that make up the partition table of LAY.

    For GPT the list also contains the backup at the end of the disk. Random
    identifiers are used unless given (tests pass fixed ones).
    """
    import random
    total = lay.disk_sectors
    if lay.scheme == "mbr":
        sig = disk_signature if disk_signature is not None else random.getrandbits(32) or 1
        entries = [_mbr_entry(p.active, p.mbr_type, p.start, p.size)
                   for p in sorted(lay.partitions, key=lambda p: p.number)]
        return [Write(0, mbr_sector(entries, sig))]

    disk_guid = disk_guid or uuid.uuid4()
    part_guids = part_guids or {}
    first_usable = 2 + GPT_ENTRY_SECTORS  # 34
    last_usable = total - 1 - GPT_ENTRY_SECTORS - 1
    table = bytearray(GPT_ENTRIES * GPT_ENTRY_SIZE)
    for p in lay.partitions:
        if p.start < first_usable or p.end > last_usable:
            raise PartitionTableError(f"partition {p.name} outside the usable area")
        name = NAMES[p.name].encode("utf-16-le")
        e = struct.pack("<16s16sQQQ72s", _guid_bytes(p.gpt_type),
                        part_guids.get(p.name, uuid.uuid4()).bytes_le,
                        p.start, p.end, 0, name.ljust(72, b"\0"))
        off = (p.number - 1) * GPT_ENTRY_SIZE
        table[off:off + GPT_ENTRY_SIZE] = e
    table = bytes(table)
    crc = zlib.crc32(table) & 0xFFFFFFFF
    backup_entries = total - 1 - GPT_ENTRY_SECTORS
    primary = _gpt_header(1, total - 1, first_usable, last_usable, disk_guid, 2, crc)
    backup = _gpt_header(total - 1, 1, first_usable, last_usable, disk_guid,
                         backup_entries, crc)
    pmbr = mbr_sector([_mbr_entry(False, 0xEE, 1, min(total - 1, 0xFFFFFFFF))], 0)
    return [Write(0, pmbr), Write(SECTOR, primary), Write(2 * SECTOR, table),
            Write(backup_entries * SECTOR, table), Write((total - 1) * SECTOR, backup)]


# ------------------------------------------------------------------ parsing

@dataclass
class Entry:
    number: int
    start: int
    size: int
    mbr_type: int | None = None
    gpt_type: str | None = None
    name: str = ""
    active: bool = False


def parse(read) -> tuple[str, list[Entry]]:
    """Read the partition table with READ(offset, length) -> bytes.

    Returns ("mbr"|"gpt"|"none", entries). Only checks what is needed to
    recognise our own layout; a damaged GPT header is reported as "none".
    """
    s0 = read(0, SECTOR)
    if len(s0) != SECTOR or s0[510:512] != b"\x55\xaa":
        return "none", []
    mbr = []
    for i in range(4):
        e = s0[0x1BE + 16 * i:0x1BE + 16 * (i + 1)]
        ptype = e[4]
        start, size = struct.unpack_from("<II", e, 8)
        if ptype and size:
            mbr.append(Entry(i + 1, start, size, mbr_type=ptype, active=e[0] == 0x80))
    if not any(e.mbr_type == 0xEE for e in mbr):
        return ("mbr", mbr) if mbr else ("none", [])
    h = read(SECTOR, SECTOR)
    if h[:8] != GPT_SIGNATURE:
        return "none", []
    hsize = struct.unpack_from("<I", h, 12)[0]
    hdr = bytearray(h[:hsize])
    crc = struct.unpack_from("<I", hdr, 16)[0]
    struct.pack_into("<I", hdr, 16, 0)
    if zlib.crc32(bytes(hdr)) & 0xFFFFFFFF != crc:
        return "none", []
    lba, count, esize, tcrc = struct.unpack_from("<QIII", h, 72)
    table = read(lba * SECTOR, count * esize)
    if zlib.crc32(table) & 0xFFFFFFFF != tcrc:
        return "none", []
    out = []
    for i in range(count):
        e = table[i * esize:(i + 1) * esize]
        t = uuid.UUID(bytes_le=bytes(e[:16]))
        if t.int == 0:
            continue
        first, last = struct.unpack_from("<QQ", e, 32)
        name = e[56:128].decode("utf-16-le", "replace").rstrip("\0")
        out.append(Entry(i + 1, first, last - first + 1, gpt_type=str(t).upper(), name=name))
    return "gpt", out
