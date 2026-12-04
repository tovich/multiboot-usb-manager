"""Protection against erasing the wrong disk (docs/ARCHITECTURE.md §10).

The rules are separate from the OS code so that they are unit-tested. All of
them are always on; nothing in the program can switch them off:

1. Refused: the system disk, the boot disk, a disk with the Windows folder
   (%SystemDrive%), a page file, a hibernation file or a BitLocker-protected
   volume; disk number 0 unless it is a USB disk; offline or read-only disks;
   sector size other than 512 bytes (the boot code is built for 512).
2. Only BusType USB is allowed. SD/MMC card readers are allowed only when
   the user turned on "show memory cards", with a separate warning.
   A VHD file disk (BusType "File Backed Virtual"; on Linux a loop device)
   is allowed only for the automated tests, and only when its backing file
   path equals the environment variable MBUSB_TEST_VHD; a real disk never
   has such a bus type.
3. The confirmation dialog shows number, model, serial number, size, drive
   letters and partitions, and the user must type the disk number.
4. Right before writing the disk list is read again and the disk must be
   the same (number, serial number, size, model, unique id), else nothing
   is written (same_disk).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

BUS_NAMES = {0: "Unknown", 1: "SCSI", 2: "ATAPI", 3: "ATA", 4: "IEEE 1394", 5: "SSA",
             6: "Fibre Channel", 7: "USB", 8: "RAID", 9: "iSCSI", 10: "SAS", 11: "SATA",
             12: "SD", 13: "MMC", 14: "Virtual", 15: "File Backed Virtual",
             16: "Storage Spaces", 17: "NVMe", 18: "SCM", 19: "UFS"}


def bus_name(bus) -> str:
    if isinstance(bus, int):
        return BUS_NAMES.get(bus, f"bus {bus}")
    s = str(bus).strip()
    if s.isdigit():
        return BUS_NAMES.get(int(s), f"bus {s}")
    for v in BUS_NAMES.values():
        if v.replace(" ", "").lower() == s.replace(" ", "").lower():
            return v
    return s or "Unknown"


@dataclass
class PartInfo:
    number: int
    offset: int
    size: int
    letter: str = ""
    fs: str = ""
    label: str = ""
    type: str = ""
    volume_paths: list[str] = field(default_factory=list)
    is_system: bool = False
    is_boot: bool = False
    hiberfile: bool = False


@dataclass
class DiskInfo:
    number: int
    path: str
    model: str
    serial: str
    size: int
    bus: str
    is_system: bool = False
    is_boot: bool = False
    offline: bool = False
    readonly: bool = False
    sector_size: int = 512
    location: str = ""
    unique_id: str = ""
    partitions: list[PartInfo] = field(default_factory=list)
    # facts about volumes on this disk, filled by the backend
    system_root: bool = False
    pagefile: bool = False
    bitlocker: bool = False

    @property
    def letters(self) -> list[str]:
        return [p.letter for p in self.partitions if p.letter]

    def describe(self) -> str:
        gb = self.size / 1e9
        letters = ", ".join(f"{l}:" for l in self.letters) or "нет букв"
        return (f"Диск {self.number}: {self.model or 'без названия'}, "
                f"{gb:.1f} ГБ, {self.bus}, серийный номер {self.serial or 'не сообщается'}, "
                f"{letters}")


def refusals(d: DiskInfo, *, allow_cards: bool = False,
             test_vhd: str | None = None) -> list[str]:
    """Reasons why D must not be erased (empty list = allowed)."""
    r = []
    if test_vhd is None:
        test_vhd = os.environ.get("MBUSB_TEST_VHD") or None
    bus = d.bus
    is_test_vhd = (bus in ("File Backed Virtual", "Loop") and test_vhd is not None and d.location
                   and os.path.normcase(os.path.abspath(d.location))
                   == os.path.normcase(os.path.abspath(test_vhd)))
    if d.is_system:
        r.append("это системный диск компьютера")
    if d.is_boot:
        r.append("с этого диска загружена операционная система")
    if d.system_root:
        r.append("на диске находится папка Windows или корневой раздел системы")
    if d.pagefile:
        r.append("на диске находится файл подкачки")
    if any(p.hiberfile for p in d.partitions):
        r.append("на диске находится файл гибернации")
    if d.bitlocker:
        r.append("на диске есть том, защищённый BitLocker (сначала отключите BitLocker)")
    if any(p.is_system or p.is_boot for p in d.partitions):
        r.append("на диске есть системный или загрузочный раздел")
    if d.number == 0 and bus != "USB" and not is_test_vhd:
        r.append("диск 0 не USB: обычно это системный диск")
    if bus == "USB" or is_test_vhd:
        pass
    elif bus in ("SD", "MMC"):
        if not allow_cards:
            r.append("это карта памяти (включите «Показывать карты памяти», если это действительно она)")
    else:
        r.append(f"диск подключён не по USB (шина {bus})")
    if d.offline:
        r.append("диск отключён (offline) в «Управлении дисками»")
    if d.readonly:
        r.append("диск защищён от записи")
    if d.sector_size != 512:
        r.append(f"размер сектора {d.sector_size} байт (поддерживается только 512)")
    if d.size < 1 << 30:
        r.append("объём меньше 1 ГБ")
    return r


def card_warning(d: DiskInfo) -> str | None:
    if d.bus in ("SD", "MMC"):
        return ("Это карта памяти в кардридере. Убедитесь, что это не встроенная "
                "память компьютера (eMMC) — с неё может загружаться система.")
    return None


def same_disk(a: DiskInfo, b: DiskInfo) -> bool:
    """True when B (read again before writing) is the disk the user confirmed."""
    return (a.number == b.number and a.serial == b.serial and a.size == b.size
            and a.model == b.model and a.unique_id == b.unique_id and a.bus == b.bus)
