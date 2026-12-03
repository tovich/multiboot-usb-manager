"""Partition layout of a MultiBoot USB drive.

The layout is fixed so that the BIOS boot code can be written to known
sectors without recomputing anything (see docs/ARCHITECTURE.md §2):

MBR:
    LBA 0                MBR: GRUB boot.img + partition table
    LBA 1 .. 2047        GRUB core.img (post-MBR gap)
    #1 MBUSB             1 MiB .. end-128 MiB   type 0x07 (exFAT/NTFS) or 0x0C (FAT32)
    #2 MBUSB-EFI         last 128 MiB           type 0xEF, FAT32

GPT:
    LBA 0                protective MBR + boot.img
    #3 BIOSBOOT          1 MiB .. 2 MiB         EF02, holds core.img
    #1 MBUSB             2 MiB .. end-129 MiB   Microsoft basic data
    #2 MBUSB-EFI         128 MiB before the last MiB, EFI System
    last MiB             backup GPT (needs 33 sectors, 1 MiB keeps alignment)

All boundaries are 1 MiB aligned. Sizes are in 512-byte sectors.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SECTOR = 512
MIB = 1024 * 1024
MIB_SECTORS = MIB // SECTOR
ESP_SIZE_MIB = 128
MIN_DATA_MIB = 64
MBR_MAX_SECTORS = 2**32  # MBR can address 2 TiB with 512-byte sectors

TYPE_MBR_NTFS_EXFAT = 0x07
TYPE_MBR_FAT32_LBA = 0x0C
TYPE_MBR_ESP = 0xEF

GUID_BASIC_DATA = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
GUID_ESP = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
GUID_BIOS_BOOT = "21686148-6449-6E6F-744E-656564454649"

DATA_LABEL = "MBUSB"
ESP_LABEL = "MBUSB-EFI"

FILESYSTEMS = ("exfat", "ntfs", "fat32")
SCHEMES = ("mbr", "gpt")


class LayoutError(ValueError):
    pass


@dataclass(frozen=True)
class Partition:
    number: int  # partition table entry number (1-based)
    name: str
    start: int  # first sector
    size: int  # sectors
    mbr_type: int | None = None
    gpt_type: str | None = None
    active: bool = False

    @property
    def end(self) -> int:  # last sector, inclusive
        return self.start + self.size - 1


@dataclass(frozen=True)
class Layout:
    scheme: str
    data_fs: str
    disk_sectors: int
    partitions: list[Partition] = field(default_factory=list)
    core_lba: int = 1  # where core.img starts

    def by_name(self, name: str) -> Partition:
        for p in self.partitions:
            if p.name == name:
                return p
        raise KeyError(name)

    @property
    def data(self) -> Partition:
        return self.by_name("data")

    @property
    def esp(self) -> Partition:
        return self.by_name("esp")


def recommended_scheme(disk_bytes: int) -> str:
    return "gpt" if disk_bytes // SECTOR > MBR_MAX_SECTORS else "mbr"


def compute(disk_bytes: int, scheme: str = "mbr", data_fs: str = "exfat") -> Layout:
    if scheme not in SCHEMES:
        raise LayoutError(f"unknown partition scheme: {scheme}")
    if data_fs not in FILESYSTEMS:
        raise LayoutError(f"unknown file system: {data_fs}")
    sectors = disk_bytes // SECTOR
    # Use whole MiB only: the tail that is not a full MiB stays unused.
    total_mib = sectors // MIB_SECTORS
    esp_sz = ESP_SIZE_MIB * MIB_SECTORS

    if scheme == "mbr":
        if sectors > MBR_MAX_SECTORS:
            raise LayoutError("drive is larger than 2 TiB: use GPT")
        data_start = 1 * MIB_SECTORS
        esp_start = (total_mib - ESP_SIZE_MIB) * MIB_SECTORS
        data_size = esp_start - data_start
        if data_size < MIN_DATA_MIB * MIB_SECTORS:
            raise LayoutError("drive is too small")
        parts = [
            Partition(1, "data", data_start, data_size,
                      mbr_type=TYPE_MBR_FAT32_LBA if data_fs == "fat32"
                      else TYPE_MBR_NTFS_EXFAT, active=True),
            Partition(2, "esp", esp_start, esp_sz, mbr_type=TYPE_MBR_ESP),
        ]
        return Layout("mbr", data_fs, sectors, parts, core_lba=1)

    bios_start = 1 * MIB_SECTORS
    data_start = 2 * MIB_SECTORS
    esp_start = (total_mib - 1 - ESP_SIZE_MIB) * MIB_SECTORS
    data_size = esp_start - data_start
    if data_size < MIN_DATA_MIB * MIB_SECTORS:
        raise LayoutError("drive is too small")
    parts = [
        Partition(1, "data", data_start, data_size, gpt_type=GUID_BASIC_DATA),
        Partition(2, "esp", esp_start, esp_sz, gpt_type=GUID_ESP),
        Partition(3, "biosboot", bios_start, MIB_SECTORS, gpt_type=GUID_BIOS_BOOT),
    ]
    return Layout("gpt", data_fs, sectors, parts, core_lba=bios_start)
