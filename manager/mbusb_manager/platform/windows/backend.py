"""Windows backend: list disks, prepare a drive, update the boot files.

Disk information comes from the Storage module (Get-Disk, Get-Partition,
Get-Volume) through one PowerShell call that returns JSON. Writing is done
by this program itself (winio.PhysicalDrive) from the plan in core.drive;
only the exFAT/NTFS file system of the MBUSB partition is made by Windows
(Format-Volume), because Windows must be able to read it anyway.

Order of a "prepare":
  1. read the disk list again; the disk must be the one the user confirmed
     (core.safety.same_disk) and still pass every safety rule;
  2. lock and dismount every volume of the disk;
  3. write the plan (tables, ESP, boot code) to \\\\.\\PhysicalDriveN,
     flush, read sector 0 back and compare;
  4. unlock, let Windows re-read the table, wait for partition 1;
  5. Format-Volume for exFAT/NTFS (FAT32 is already written), give it a
     drive letter, copy the initial data files.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import time
from typing import Callable

from ...core import drive, payload as payload_mod, safety
from ...core import layout as L
from ...core.safety import DiskInfo, PartInfo

Log = Callable[[str], None]
Progress = Callable[[int, int], None]

CREATE_NO_WINDOW = 0x08000000


class BackendError(RuntimeError):
    pass


class _LazyWinio:
    """winio needs kernel32: imported on first use (the parser is tested on Linux)."""

    def __getattr__(self, name):
        from . import winio as w
        return getattr(w, name)


winio = _LazyWinio()


def powershell(script: str, timeout: int = 300) -> str:
    """Run SCRIPT in Windows PowerShell 5.1 and return its stdout (UTF-8)."""
    full = ("$ErrorActionPreference = 'Stop'\n"
            "$ProgressPreference = 'SilentlyContinue'\n"
            "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false\n" + script)
    enc = base64.b64encode(full.encode("utf-16-le")).decode()
    p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                        "Bypass", "-EncodedCommand", enc],
                       capture_output=True, timeout=timeout,
                       creationflags=CREATE_NO_WINDOW)
    out = p.stdout.decode("utf-8", "replace")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace") or p.stderr.decode("cp866", "replace")
        raise BackendError(f"PowerShell: {err.strip() or out.strip()}")
    return out


LIST_SCRIPT = r"""
function AsNum($v) { try { return [int]$v } catch { return [string]$v } }
$sys = ([string]$env:SystemDrive).TrimEnd(':').ToUpper()
$pf = @()
try { $pf = @(Get-CimInstance Win32_PageFileUsage -ErrorAction Stop | ForEach-Object { ([string]$_.Name).Substring(0,1).ToUpper() }) } catch {}
$bl = @()
try {
  $bl = @(Get-CimInstance -Namespace 'root\cimv2\Security\MicrosoftVolumeEncryption' -ClassName Win32_EncryptableVolume -ErrorAction Stop |
    Where-Object { $_.ProtectionStatus -ne 0 -and $_.DriveLetter } |
    ForEach-Object { ([string]$_.DriveLetter).Substring(0,1).ToUpper() })
} catch {}
$out = @()
foreach ($d in @(Get-Disk)) {
  $parts = @()
  foreach ($p in @(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue)) {
    $v = $null
    try { $v = Get-Volume -Partition $p -ErrorAction Stop } catch {}
    $letter = ''
    if ($p.DriveLetter -and [int][char]$p.DriveLetter -ne 0) { $letter = ([string]$p.DriveLetter).ToUpper() }
    $hib = $false
    if ($letter) { $hib = Test-Path -LiteralPath ($letter + ':\hiberfil.sys') }
    $parts += [pscustomobject]@{
      number = [int]$p.PartitionNumber; letter = $letter; offset = [int64]$p.Offset; size = [int64]$p.Size
      type = [string]$p.Type; is_system = [bool]$p.IsSystem; is_boot = [bool]$p.IsBoot
      fs = $(if ($v) { [string]$v.FileSystem } else { '' })
      label = $(if ($v) { [string]$v.FileSystemLabel } else { '' })
      paths = @($p.AccessPaths | ForEach-Object { [string]$_ })
      hiber = [bool]$hib
    }
  }
  $out += [pscustomobject]@{
    number = [int]$d.Number; model = ([string]$d.Model).Trim(); friendly = [string]$d.FriendlyName
    serial = ([string]$d.SerialNumber).Trim(); size = [int64]$d.Size; bus = (AsNum $d.BusType)
    is_system = [bool]$d.IsSystem; is_boot = [bool]$d.IsBoot; offline = [bool]$d.IsOffline
    readonly = [bool]$d.IsReadOnly; location = [string]$d.Location; unique_id = [string]$d.UniqueId
    sector = [int]$d.LogicalSectorSize; parts = $parts
  }
}
ConvertTo-Json -Depth 6 -Compress -InputObject ([pscustomobject]@{ system = $sys; pagefile = $pf; bitlocker = $bl; disks = $out })
"""


def _as_list(v) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def parse_disk_list(text: str) -> list[DiskInfo]:
    """Turn the JSON of LIST_SCRIPT into DiskInfo (tested on Linux too)."""
    j = json.loads(text)
    sysl = (j.get("system") or "").upper()
    pf = {x.upper() for x in _as_list(j.get("pagefile")) if x}
    bl = {x.upper() for x in _as_list(j.get("bitlocker")) if x}
    disks = []
    for d in _as_list(j.get("disks")):
        parts = []
        for p in _as_list(d.get("parts")):
            parts.append(PartInfo(
                number=int(p.get("number") or 0), offset=int(p.get("offset") or 0),
                size=int(p.get("size") or 0), letter=(p.get("letter") or "").strip().upper()[:1],
                fs=p.get("fs") or "", label=p.get("label") or "", type=p.get("type") or "",
                volume_paths=[x for x in _as_list(p.get("paths")) if x and x.startswith("\\\\?\\Volume")],
                is_system=bool(p.get("is_system")), is_boot=bool(p.get("is_boot")),
                hiberfile=bool(p.get("hiber"))))
        letters = {p.letter for p in parts if p.letter}
        disks.append(DiskInfo(
            number=int(d["number"]), path=rf"\\.\PhysicalDrive{int(d['number'])}",
            model=(d.get("model") or d.get("friendly") or "").strip(),
            serial=(d.get("serial") or "").strip(), size=int(d.get("size") or 0),
            bus=safety.bus_name(d.get("bus")), is_system=bool(d.get("is_system")),
            is_boot=bool(d.get("is_boot")), offline=bool(d.get("offline")),
            readonly=bool(d.get("readonly")), sector_size=int(d.get("sector") or 512),
            location=d.get("location") or "", unique_id=d.get("unique_id") or "",
            partitions=sorted(parts, key=lambda p: p.offset),
            system_root=sysl in letters, pagefile=bool(pf & letters), bitlocker=bool(bl & letters)))
    return sorted(disks, key=lambda d: d.number)


class WindowsBackend:
    name = "windows"

    def list_disks(self) -> list[DiskInfo]:
        return parse_disk_list(powershell(LIST_SCRIPT))

    def find(self, number: int) -> DiskInfo | None:
        return next((d for d in self.list_disks() if d.number == number), None)

    # -------------------------------------------------------------- reading

    def inspect(self, d: DiskInfo) -> drive.DriveState:
        with winio.PhysicalDrive(d.number) as pd:
            return drive.inspect(pd.read, pd.size)

    def data_root(self, d: DiskInfo, state: drive.DriveState, assign: bool = True) -> str | None:
        """Drive letter path ("E:\\") of the MBUSB partition, assigning one if needed."""
        off = state.layout.data.start * L.SECTOR
        part = next((p for p in d.partitions if p.offset == off), None)
        if part is None:
            return None
        if part.letter:
            return part.letter + ":\\"
        if not assign:
            return None
        letter = powershell(
            f"Add-PartitionAccessPath -DiskNumber {d.number} -PartitionNumber {part.number} "
            f"-AssignDriveLetter\n"
            f"([string](Get-Partition -DiskNumber {d.number} -PartitionNumber {part.number}).DriveLetter).Trim()"
        ).strip()
        return letter[:1] + ":\\" if letter and letter[0].isalpha() else None

    def hide_esp(self, d: DiskInfo, state: drive.DriveState, log: Log = print) -> None:
        """Remove a drive letter Windows gave MBUSB-EFI (it does so on MBR for
        removable drives): the boot files must not look like a user folder."""
        off = state.layout.esp.start * L.SECTOR
        for p in d.partitions:
            if p.offset == off and p.letter:
                powershell(f"Remove-PartitionAccessPath -DiskNumber {d.number} "
                           f"-PartitionNumber {p.number} -AccessPath '{p.letter}:\\'")
                log(f"Буква {p.letter}: снята с раздела MBUSB-EFI")

    def fragments(self, path: str) -> int | None:
        try:
            return winio.file_extents(path)
        except OSError:
            return None

    # -------------------------------------------------------------- writing

    def _recheck(self, confirmed: DiskInfo, allow_cards: bool) -> DiskInfo:
        now = self.find(confirmed.number)
        if now is None or not safety.same_disk(confirmed, now):
            raise BackendError("Диск изменился после подтверждения (отключён или заменён). "
                               "Ничего не записано. Выберите диск заново.")
        bad = safety.refusals(now, allow_cards=allow_cards)
        if bad:
            raise BackendError("Запись запрещена: " + "; ".join(bad))
        return now

    def _write(self, d: DiskInfo, writes, total: int, progress: Progress | None, log: Log,
               volumes: list[str]) -> None:
        paths = [vp for p in d.partitions for vp in p.volume_paths]
        if volumes is not None:
            paths = volumes
        log(f"Блокировка томов диска {d.number}: {len(paths)}")
        with winio.VolumeLock(paths):
            with winio.PhysicalDrive(d.number, write=True) as pd:
                if pd.sector_size != 512:
                    raise BackendError(f"размер сектора {pd.sector_size}, нужен 512")
                if pd.size != d.size:
                    raise BackendError("объём диска не совпадает с прочитанным ранее")
                done = 0
                first = None
                for off, data in writes:
                    if off == 0:
                        first = data
                    pd.write(off, data)
                    done += len(data)
                    if progress:
                        progress(min(done, total), total)
                pd.flush()
                if first is not None:
                    back = pd.read_aligned(0, 512)
                    if back != first[:512]:
                        raise BackendError("сектор 0 после записи не совпадает с записанным")
                pd.update_properties()
        log("Запись завершена, Windows перечитывает таблицу разделов")

    def _wait_partition(self, number: int, offset: int, timeout: float = 60) -> PartInfo:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                powershell(f"Update-Disk -Number {number}")
            except BackendError:
                pass
            d = self.find(number)
            if d:
                for p in d.partitions:
                    if p.offset == offset:
                        return p
            time.sleep(2)
        raise BackendError("Windows не увидела новый раздел MBUSB за 60 с. "
                           "Отключите и снова подключите флешку и повторите подготовку.")

    def prepare(self, confirmed: DiskInfo, scheme: str, fs: str, pl: payload_mod.Payload, *,
                allow_cards: bool = False, progress: Progress | None = None,
                log: Log = print) -> str:
        d = self._recheck(confirmed, allow_cards)
        lay = L.compute(d.size, scheme, fs)
        writes = list(drive.prepare_writes(lay, pl))
        total = sum(len(x) for _, x in writes)
        log(f"Разметка {scheme.upper()}, раздел MBUSB: {fs}, запись {total / 1e6:.1f} МБ")
        self._write(d, writes, total, progress, log, None)
        part = self._wait_partition(d.number, lay.data.start * L.SECTOR)
        if fs in ("exfat", "ntfs"):
            log(f"Форматирование раздела MBUSB в {fs} (Format-Volume)")
            fsname = "exFAT" if fs == "exfat" else "NTFS"
            powershell(f"Format-Volume -Partition (Get-Partition -DiskNumber {d.number} "
                       f"-PartitionNumber {part.number}) -FileSystem {fsname} "
                       f"-NewFileSystemLabel {L.DATA_LABEL} -Confirm:$false -Force | Out-Null",
                       timeout=1800)
        d2 = self.find(d.number)
        state = self.inspect(d2)
        root = None
        for _ in range(15):
            root = self.data_root(d2, state)
            if root and os.path.isdir(root):
                break
            time.sleep(2)
            d2 = self.find(d.number)
        if not root or not os.path.isdir(root):
            raise BackendError("Раздел MBUSB не получил букву диска")
        log(f"Раздел MBUSB: {root}")
        write_data_files(root, pl)
        try:
            self.hide_esp(self.find(d.number), state, log)
        except BackendError as e:
            log(f"Не удалось снять букву с MBUSB-EFI: {e}")
        return root

    def update(self, confirmed: DiskInfo, pl: payload_mod.Payload, *,
               progress: Progress | None = None, log: Log = print) -> drive.DriveState:
        d = self.find(confirmed.number)
        if d is None or not safety.same_disk(confirmed, d):
            raise BackendError("Диск изменился. Ничего не записано.")
        if d.is_system or d.is_boot or d.system_root or d.pagefile:
            raise BackendError("Это системный диск. Ничего не записано.")
        with winio.PhysicalDrive(d.number) as pd:
            state = drive.inspect(pd.read, pd.size)
            writes = list(drive.update_writes(state, pl, pd.read))
        total = sum(len(x) for _, x in writes)
        esp_off = state.layout.esp.start * L.SECTOR
        vols = [vp for p in d.partitions if p.offset == esp_off for vp in p.volume_paths]
        log(f"Обновление загрузчика {state.version or '?'} → {pl.version}, раздел MBUSB не изменяется")
        self._write(d, writes, total, progress, log, vols)
        try:
            self.hide_esp(self.find(d.number), state, log)
        except BackendError as e:
            log(f"Не удалось снять букву с MBUSB-EFI: {e}")
        return state


def write_data_files(root: str, pl: payload_mod.Payload) -> None:
    for rel in pl.data_dirs:
        os.makedirs(os.path.join(root, rel.replace("/", os.sep)), exist_ok=True)
    for rel, data in pl.data.items():
        t = os.path.join(root, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(t), exist_ok=True)
        if not os.path.exists(t):  # never overwrite the user's settings
            with open(t, "wb") as f:
                f.write(data)
