"""Raw disk and volume access on Windows (ctypes, kernel32).

* PhysicalDrive: sector-aligned reads/writes of \\\\.\\PhysicalDriveN.
* VolumeLock: FSCTL_LOCK_VOLUME + FSCTL_DISMOUNT_VOLUME on every volume of
  the disk for the time of the write (Windows refuses writes to sectors of
  a mounted volume; Rufus and diskpart do the same).
* file_extents: number of fragments of a file (FSCTL_GET_RETRIEVAL_POINTERS),
  shown next to each image because method M3 maps the file by its extents.

Only importable on Windows.
"""

from __future__ import annotations

import ctypes
import struct
import time
from ctypes import wintypes

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 1
FILE_SHARE_WRITE = 2
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_FLAG_WRITE_THROUGH = 0x80000000
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
FILE_BEGIN = 0

FSCTL_LOCK_VOLUME = 0x00090018
FSCTL_UNLOCK_VOLUME = 0x0009001C
FSCTL_DISMOUNT_VOLUME = 0x00090020
FSCTL_ALLOW_EXTENDED_DASD_IO = 0x00090083
FSCTL_GET_RETRIEVAL_POINTERS = 0x00090073
IOCTL_DISK_UPDATE_PROPERTIES = 0x00070140
IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x000700A0
IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x002D1080
ERROR_MORE_DATA = 234
ERROR_HANDLE_EOF = 38

k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.DWORD,
                                ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                         ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
                          ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
                                 ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]


class WinIOError(OSError):
    pass


def _err(what: str) -> WinIOError:
    code = ctypes.get_last_error()
    return WinIOError(code, f"{what}: {ctypes.FormatError(code).strip()} (код {code})")


def _open(path: str, write: bool, flags: int = FILE_ATTRIBUTE_NORMAL) -> int:
    access = GENERIC_READ | (GENERIC_WRITE if write else 0)
    h = k32.CreateFileW(path, access, FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                        OPEN_EXISTING, flags, None)
    if h == INVALID_HANDLE_VALUE or h is None:
        raise _err(f"не удалось открыть {path}")
    return h


def _ioctl(h: int, code: int, inbuf: bytes | None = None, outsize: int = 0,
           allow_more: bool = False) -> bytes:
    out = ctypes.create_string_buffer(outsize) if outsize else None
    inb = ctypes.create_string_buffer(inbuf, len(inbuf)) if inbuf else None
    ret = wintypes.DWORD(0)
    ok = k32.DeviceIoControl(h, code, inb, len(inbuf) if inbuf else 0, out, outsize,
                             ctypes.byref(ret), None)
    if not ok:
        if allow_more and ctypes.get_last_error() == ERROR_MORE_DATA:
            return out.raw[:ret.value] if out else b""
        raise _err(f"DeviceIoControl 0x{code:08X}")
    return out.raw[:ret.value] if out else b""


class PhysicalDrive:
    """\\\\.\\PhysicalDriveN opened for sector I/O."""

    def __init__(self, number: int, write: bool = False):
        self.path = rf"\\.\PhysicalDrive{int(number)}"
        self.h = _open(self.path, write, FILE_ATTRIBUTE_NORMAL |
                       (FILE_FLAG_WRITE_THROUGH if write else 0))
        self.write_mode = write
        try:
            self.size = struct.unpack("<q", _ioctl(self.h, IOCTL_DISK_GET_LENGTH_INFO, outsize=8))[0]
            geo = _ioctl(self.h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, outsize=256)
            self.sector_size = struct.unpack_from("<I", geo, 20)[0]
        except Exception:
            self.close()
            raise
        self._cache: tuple[int, bytes] | None = None

    def close(self) -> None:
        if self.h:
            k32.CloseHandle(self.h)
            self.h = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _seek(self, off: int) -> None:
        if not k32.SetFilePointerEx(self.h, off, None, FILE_BEGIN):
            raise _err("SetFilePointerEx")

    def read_aligned(self, off: int, n: int) -> bytes:
        self._seek(off)
        buf = ctypes.create_string_buffer(n)
        got = wintypes.DWORD(0)
        if not k32.ReadFile(self.h, buf, n, ctypes.byref(got), None):
            raise _err(f"чтение {self.path} @ {off}")
        return buf.raw[:got.value]

    def read(self, off: int, n: int) -> bytes:
        """Any offset/length: whole sectors are read and cut (with a small cache)."""
        ss = self.sector_size
        start = off - off % ss
        end = -(-(off + n) // ss) * ss
        if self._cache and self._cache[0] <= start and end <= self._cache[0] + len(self._cache[1]):
            base, data = self._cache
            return data[off - base:off - base + n]
        length = max(end - start, 64 * 1024)
        if start + length > self.size:
            length = end - start
        data = self.read_aligned(start, length)
        self._cache = (start, data)
        return data[off - start:off - start + n]

    def write(self, off: int, data: bytes) -> None:
        ss = self.sector_size
        if off % ss or len(data) % ss:
            raise WinIOError(0, f"невыровненная запись: {off}+{len(data)}")
        self._cache = None
        self._seek(off)
        done = wintypes.DWORD(0)
        if not k32.WriteFile(self.h, data, len(data), ctypes.byref(done), None) \
                or done.value != len(data):
            raise _err(f"запись {self.path} @ {off}")

    def flush(self) -> None:
        if not k32.FlushFileBuffers(self.h):
            raise _err("FlushFileBuffers")

    def update_properties(self) -> None:
        """Make Windows re-read the partition table."""
        _ioctl(self.h, IOCTL_DISK_UPDATE_PROPERTIES)


class VolumeLock:
    """Lock and dismount volumes (paths like \\\\?\\Volume{GUID}) until closed."""

    def __init__(self, volume_paths: list[str], tries: int = 20):
        self.handles: list[int] = []
        try:
            for p in volume_paths:
                p = p.rstrip("\\")
                h = _open(p, True)
                self.handles.append(h)
                for i in range(tries):
                    ret = wintypes.DWORD(0)
                    if k32.DeviceIoControl(h, FSCTL_LOCK_VOLUME, None, 0, None, 0,
                                           ctypes.byref(ret), None):
                        break
                    if i == tries - 1:
                        raise _err(f"том {p} занят другой программой (закройте окна "
                                   f"Проводника и программы, открывшие файлы на флешке)")
                    time.sleep(0.5)
                _ioctl(h, FSCTL_DISMOUNT_VOLUME)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for h in self.handles:
            ret = wintypes.DWORD(0)
            k32.DeviceIoControl(h, FSCTL_UNLOCK_VOLUME, None, 0, None, 0, ctypes.byref(ret), None)
            k32.CloseHandle(h)
        self.handles = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def file_extents(path: str) -> int:
    """Number of physically separate pieces of a file (0 for an empty file)."""
    h = _open(path, False)
    try:
        vcn = 0
        count = 0
        last_end = None  # (next_vcn_lcn_end) to merge physically adjacent runs
        while True:
            out = ctypes.create_string_buffer(16 + 16 * 512)
            ret = wintypes.DWORD(0)
            inb = struct.pack("<q", vcn)
            ok = k32.DeviceIoControl(h, FSCTL_GET_RETRIEVAL_POINTERS, inb, 8, out, len(out),
                                     ctypes.byref(ret), None)
            err = 0 if ok else ctypes.get_last_error()
            if not ok and err == ERROR_HANDLE_EOF:
                return count
            if not ok and err != ERROR_MORE_DATA:
                raise _err(f"FSCTL_GET_RETRIEVAL_POINTERS {path}")
            n, start_vcn = struct.unpack_from("<I4xq", out.raw, 0)
            prev = start_vcn
            for i in range(n):
                next_vcn, lcn = struct.unpack_from("<qq", out.raw, 16 + 16 * i)
                length = next_vcn - prev
                if lcn >= 0:
                    if last_end is None or lcn != last_end:
                        count += 1
                    last_end = lcn + length
                prev = next_vcn
            if ok:
                return count
            vcn = prev
    finally:
        k32.CloseHandle(h)
