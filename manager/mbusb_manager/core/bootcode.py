"""BIOS boot code: GRUB boot.img (MBR) and core.img at fixed sectors.

This reproduces what grub-bios-setup does for an embedded core image, for
the fixed layout in layout.py, so that the Windows tool can install it with
plain sector writes:

* boot.img (512 bytes, from GRUB i386-pc):
    0x5c  u64  KERNEL_SECTOR  LBA of the first core.img sector
    0x66  2 b  DRIVE_CHECK    "jmp" that trusts DL only for floppies; replaced
                              with two NOPs for hard disks (grub-bios-setup
                              does the same for non-floppy targets), because
                              some BIOSes pass a wrong DL for USB sticks
  Only bytes 0..439 are written: the disk signature (0x1b8) and the partition
  table (0x1be..0x1fd) and 0x55AA stay as the partitioning step wrote them.

* core.img: its first sector is diskboot.img, whose last 12 bytes are a
  block list entry {u64 start, u16 len, u16 segment}. grub-mkimage fills len
  and leaves start = 2, which is right for core.img at LBA 1 (MBR gap). For
  GPT core.img lives in the BIOS boot partition at LBA 2048, so start = 2049.

The values are verified against GRUB 2.12 headers (include/grub/i386/pc/boot.h)
and tested by booting the result in QEMU/SeaBIOS (tests/vm).
"""

from __future__ import annotations

import struct

from .layout import SECTOR, Layout

KERNEL_SECTOR_OFF = 0x5C
DRIVE_CHECK_OFF = 0x66
MBR_CODE_SIZE = 440
BLOCKLIST_SIZE = 12


class BootCodeError(ValueError):
    pass


def patch_boot_img(boot_img: bytes, core_lba: int) -> bytes:
    if len(boot_img) != SECTOR or boot_img[510:512] != b"\x55\xaa":
        raise BootCodeError("boot.img is not a 512-byte boot sector")
    b = bytearray(boot_img)
    struct.pack_into("<Q", b, KERNEL_SECTOR_OFF, core_lba)
    b[DRIVE_CHECK_OFF:DRIVE_CHECK_OFF + 2] = b"\x90\x90"
    return bytes(b)


def patch_core_img(core_img: bytes, core_lba: int, max_sectors: int) -> bytes:
    nsec = (len(core_img) + SECTOR - 1) // SECTOR
    if nsec > max_sectors:
        raise BootCodeError(f"core.img needs {nsec} sectors, only {max_sectors} available")
    b = bytearray(core_img)
    off = SECTOR - BLOCKLIST_SIZE
    start, length, seg = struct.unpack_from("<QHH", b, off)
    if start != 2 or length != nsec - 1:
        raise BootCodeError(
            f"unexpected core.img block list (start={start}, len={length}, sectors={nsec})")
    struct.pack_into("<QHH", b, off, core_lba + 1, length, seg)
    # pad to whole sectors
    b += b"\0" * (nsec * SECTOR - len(b))
    return bytes(b)


def build(layout: Layout, boot_img: bytes, core_img: bytes, mbr_sector: bytes):
    """Return [(byte_offset, data), ...] to write to the raw disk.

    mbr_sector is the current sector 0 (after partitioning); its bytes from
    440 on are preserved.
    """
    if len(mbr_sector) != SECTOR:
        raise BootCodeError("sector 0 must be 512 bytes")
    if layout.scheme == "mbr":
        max_sec = layout.data.start - layout.core_lba
    else:
        max_sec = layout.by_name("biosboot").size
    boot = patch_boot_img(boot_img, layout.core_lba)
    core = patch_core_img(core_img, layout.core_lba, max_sec)
    sector0 = boot[:MBR_CODE_SIZE] + mbr_sector[MBR_CODE_SIZE:]
    if sector0[510:512] != b"\x55\xaa":
        raise BootCodeError("sector 0 has no partition table signature")
    return [(0, sector0), (layout.core_lba * SECTOR, core)]
