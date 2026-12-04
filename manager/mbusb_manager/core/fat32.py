"""FAT32 file system: build a complete volume from a file tree, and read files.

Used for the MBUSB-EFI partition (and for a FAT32 MBUSB partition): the
tool writes the whole volume as raw sectors, so it does not need Windows to
mount or format an EFI System Partition (Windows does not give it a drive
letter, and Format-Volume cannot make FAT32 larger than 32 GB).

Layout written (Microsoft FAT specification, "FAT32 File System"):
    sector 0         boot sector / BPB (jump, no boot code: not bootable by itself)
    sector 1         FSInfo
    sector 6, 7      backup boot sector, backup FSInfo
    32 reserved sectors, 2 FATs, data area starting with the root directory
Files are stored contiguously (one extent each) right after their directory.
Every name that is not an upper-case 8.3 name gets long-name (VFAT) entries.

The reader handles any FAT32 volume (fragmented chains, LFN), enough to read
back VERSION and grubenv from a drive before updating it.
"""

from __future__ import annotations

import datetime as _dt
import struct
from dataclasses import dataclass, field
from typing import Callable, Iterator

SECTOR = 512
RESERVED = 32
NUM_FATS = 2
EOC = 0x0FFFFFFF
MIN_CLUSTERS = 65525
SHORT_OK = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&'()-@^_`{}~")
ATTR_RO, ATTR_HIDDEN, ATTR_SYSTEM, ATTR_VOLUME, ATTR_DIR, ATTR_ARCHIVE = 1, 2, 4, 8, 16, 32
ATTR_LFN = 0x0F


class FatError(ValueError):
    pass


def cluster_size_for(part_bytes: int) -> int:
    """Sectors per cluster, as Windows chooses them for FAT32."""
    mib = part_bytes >> 20
    if mib <= 260:
        return 1
    if mib <= 8 * 1024:
        return 8
    if mib <= 16 * 1024:
        return 16
    if mib <= 32 * 1024:
        return 32
    return 64


@dataclass
class Geometry:
    sectors: int
    spc: int
    fat_sectors: int
    clusters: int

    @property
    def cluster_bytes(self) -> int:
        return self.spc * SECTOR

    @property
    def data_start(self) -> int:
        return RESERVED + NUM_FATS * self.fat_sectors

    def cluster_offset(self, c: int) -> int:
        return (self.data_start + (c - 2) * self.spc) * SECTOR


def geometry(sectors: int, spc: int | None = None) -> Geometry:
    spc = spc or cluster_size_for(sectors * SECTOR)
    fat = 1
    while True:
        clusters = (sectors - RESERVED - NUM_FATS * fat) // spc
        need = ((clusters + 2) * 4 + SECTOR - 1) // SECTOR
        if need <= fat:
            break
        fat = need
    if clusters < MIN_CLUSTERS:
        raise FatError(f"too small for FAT32: {clusters} clusters of {spc * SECTOR} bytes")
    if clusters > 0x0FFFFFF5:
        raise FatError("too large for FAT32")
    return Geometry(sectors, spc, fat, clusters)


# ------------------------------------------------------------------ names

def _is_short(name: str) -> bool:
    if name in (".", ".."):
        return True
    base, dot, ext = name.partition(".")
    return (0 < len(base) <= 8 and len(ext) <= 3 and "." not in ext
            and (dot == "" or ext != "")
            and all(c in SHORT_OK for c in base + ext))


def _short_field(name: str) -> bytes:
    base, _, ext = name.partition(".")
    return (base.ljust(8) + ext.ljust(3)).encode("ascii")


def _make_short(name: str, used: set[bytes]) -> bytes:
    if _is_short(name.upper()) and _short_field(name.upper()) not in used:
        return _short_field(name.upper())
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""

    def clean(s: str) -> str:
        return "".join(c if c in SHORT_OK else "_" for c in s.upper()
                       if c not in " .")
    base, ext = clean(stem) or "_", clean(ext)[:3]
    for n in range(1, 1000000):
        tail = f"~{n}"
        cand = (base[:8 - len(tail)] + tail).ljust(8) + ext.ljust(3)
        b = cand.encode("ascii")
        if b not in used:
            return b
    raise FatError("too many similar names")


def _lfn_checksum(short: bytes) -> int:
    s = 0
    for c in short:
        s = (((s & 1) << 7) + (s >> 1) + c) & 0xFF
    return s


def _lfn_entries(name: str, short: bytes) -> list[bytes]:
    u = name.encode("utf-16-le")
    chars = [u[i:i + 2] for i in range(0, len(u), 2)]
    if len(chars) > 255:
        raise FatError(f"name too long: {name}")
    if len(chars) % 13:  # a full last entry needs no terminator
        chars.append(b"\0\0")
        while len(chars) % 13:
            chars.append(b"\xff\xff")
    n = len(chars) // 13
    ck = _lfn_checksum(short)
    out = []
    for i in range(n):
        part = chars[i * 13:(i + 1) * 13]
        seq = i + 1 | (0x40 if i == n - 1 else 0)
        e = (bytes((seq,)) + b"".join(part[0:5]) + bytes((ATTR_LFN, 0, ck))
             + b"".join(part[5:11]) + b"\0\0" + b"".join(part[11:13]))
        out.append(e)
    return list(reversed(out))


def _stamp(ts: _dt.datetime) -> tuple[int, int]:
    y = min(max(ts.year, 1980), 2107)
    return ((y - 1980) << 9) | (ts.month << 5) | ts.day, \
        (ts.hour << 11) | (ts.minute << 5) | (ts.second // 2)


def _dirent(short: bytes, attr: int, cluster: int, size: int, ts: _dt.datetime) -> bytes:
    d, t = _stamp(ts)
    return struct.pack("<11sBBBHHHHHHHI", short, attr, 0, 0, t, d, d,
                       cluster >> 16, t, d, cluster & 0xFFFF, size)


# ------------------------------------------------------------------ builder

@dataclass
class _Node:
    name: str
    data: bytes | None = None  # None: directory
    children: list["_Node"] = field(default_factory=list)
    cluster: int = 0
    nclusters: int = 0
    entries: list[tuple[str, bytes]] = field(default_factory=list)  # (name, short)


def _tree(files: dict[str, bytes]) -> _Node:
    root = _Node("")
    for path in sorted(files, key=lambda p: p.lower()):
        parts = [p for p in path.replace("\\", "/").split("/") if p]
        if not parts:
            raise FatError(f"bad path {path!r}")
        node = root
        for d in parts[:-1]:
            nxt = next((c for c in node.children
                        if c.data is None and c.name.lower() == d.lower()), None)
            if nxt is None:
                nxt = _Node(d)
                node.children.append(nxt)
            node = nxt
        if any(c.name.lower() == parts[-1].lower() for c in node.children):
            raise FatError(f"duplicate name {path!r}")
        node.children.append(_Node(parts[-1], data=files[path]))
    return root


def _dir_entry_count(node: _Node, is_root: bool, label: bool) -> int:
    n = (1 if label else 0) if is_root else 2
    used: set[bytes] = set()
    node.entries = []
    for c in node.children:
        short = _make_short(c.name, used)
        used.add(short)
        node.entries.append((c.name, short))
        n += 1 + (0 if c.name == short_to_name(short) else len(_lfn_entries(c.name, short)))
    return n + 1  # end marker (an empty entry)


def short_to_name(short: bytes) -> str:
    base = short[:8].decode("ascii").rstrip()
    ext = short[8:].decode("ascii").rstrip()
    return base + ("." + ext if ext else "")


def build(sectors: int, files: dict[str, bytes], label: str = "NO NAME",
          volume_id: int = 0x12345678, spc: int | None = None,
          timestamp: _dt.datetime | None = None, hidden_sectors: int = 0,
          chunk: int = 1 << 20) -> Iterator[tuple[int, bytes]]:
    """Yield (byte offset in the partition, data) that form the volume.

    Covers the reserved area, both FATs and every used cluster; free clusters
    are not written (their old contents do not matter).
    """
    g = geometry(sectors, spc)
    ts = timestamp or _dt.datetime(2026, 1, 1)
    cb = g.cluster_bytes
    lab = label.upper().encode("ascii", "replace")[:11].ljust(11)
    root = _tree(files)

    # --- allocate: each directory, then its files, then its subdirectories
    nxt = 2

    def alloc(node: _Node, is_root: bool):
        nonlocal nxt
        ents = _dir_entry_count(node, is_root, True)
        node.nclusters = max(1, (ents * 32 + cb - 1) // cb)
        node.cluster, nxt = nxt, nxt + node.nclusters
        for c in node.children:
            if c.data is not None:
                c.nclusters = (len(c.data) + cb - 1) // cb
                if c.nclusters:
                    c.cluster, nxt = nxt, nxt + c.nclusters
        for c in node.children:
            if c.data is None:
                alloc(c, False)

    alloc(root, True)
    used = nxt - 2
    if used > g.clusters:
        raise FatError(f"files need {used} clusters, the volume has {g.clusters}")

    # --- boot sector, FSInfo
    bs = bytearray(SECTOR)
    bs[0:3] = b"\xeb\x58\x90"
    bs[3:11] = b"MSWIN4.1"
    struct.pack_into("<HBHBHHBHHHII", bs, 11, SECTOR, g.spc, RESERVED, NUM_FATS,
                     0, 0, 0xF8, 0, 63, 255, hidden_sectors, sectors)
    struct.pack_into("<IHHIHH12sBBBI11s8s", bs, 36, g.fat_sectors, 0, 0, 2, 1, 6,
                     b"\0" * 12, 0x80, 0, 0x29, volume_id & 0xFFFFFFFF, lab, b"FAT32   ")
    # Not bootable by itself: print nothing, just hang (int 18h -> next device).
    bs[90:93] = b"\xcd\x18\xf4"
    bs[510:512] = b"\x55\xaa"
    fsi = bytearray(SECTOR)
    struct.pack_into("<I", fsi, 0, 0x41615252)
    struct.pack_into("<I", fsi, 484, 0x61417272)
    struct.pack_into("<II", fsi, 488, g.clusters - used, nxt)
    fsi[510:512] = b"\x55\xaa"
    reserved = bytearray(RESERVED * SECTOR)
    reserved[0:SECTOR] = bs
    reserved[SECTOR:2 * SECTOR] = fsi
    reserved[6 * SECTOR:7 * SECTOR] = bs
    reserved[7 * SECTOR:8 * SECTOR] = fsi
    yield 0, bytes(reserved)

    # --- FAT
    fat = bytearray(g.fat_sectors * SECTOR)
    struct.pack_into("<II", fat, 0, 0x0FFFFFF8, EOC)

    def chain(node: _Node):
        for i in range(node.nclusters):
            c = node.cluster + i
            struct.pack_into("<I", fat, c * 4, EOC if i == node.nclusters - 1 else c + 1)

    def walk(node: _Node):
        chain(node)
        for c in node.children:
            if c.data is None:
                walk(c)
            elif c.nclusters:
                chain(c)
    walk(root)
    fat = bytes(fat)
    for k in range(NUM_FATS):
        base = (RESERVED + k * g.fat_sectors) * SECTOR
        for off in range(0, len(fat), chunk):
            yield base + off, fat[off:off + chunk]

    # --- directories and files
    def emit(node: _Node, parent: _Node | None) -> Iterator[tuple[int, bytes]]:
        d = bytearray()
        if parent is None:
            d += _dirent(lab, ATTR_VOLUME | ATTR_ARCHIVE, 0, 0, ts)
        else:
            d += _dirent(b".          ", ATTR_DIR, node.cluster, 0, ts)
            d += _dirent(b"..         ", ATTR_DIR,
                         0 if parent.name == "" and parent.cluster == 2 else parent.cluster, 0, ts)
        for c, (name, short) in zip(node.children, node.entries):
            if name != short_to_name(short):
                for e in _lfn_entries(name, short):
                    d += e
            if c.data is None:
                d += _dirent(short, ATTR_DIR, c.cluster, 0, ts)
            else:
                d += _dirent(short, ATTR_ARCHIVE, c.cluster if c.nclusters else 0,
                             len(c.data), ts)
        d += b"\0" * (node.nclusters * cb - len(d))
        yield g.cluster_offset(node.cluster), bytes(d)
        for c in node.children:
            if c.data is not None and c.nclusters:
                pad = c.nclusters * cb - len(c.data)
                yield g.cluster_offset(c.cluster), c.data + b"\0" * pad
        for c in node.children:
            if c.data is None:
                yield from emit(c, node)

    yield from emit(root, None)


def build_image(sectors: int, files: dict[str, bytes], **kw) -> bytes:
    """The whole volume in memory (tests, small volumes)."""
    img = bytearray(sectors * SECTOR)
    for off, data in build(sectors, files, **kw):
        img[off:off + len(data)] = data
    return bytes(img)


# ------------------------------------------------------------------ reader

class Reader:
    """Read files of a FAT32 volume through READ(offset, length) -> bytes."""

    def __init__(self, read: Callable[[int, int], bytes]):
        self.read = read
        bs = read(0, SECTOR)
        if len(bs) != SECTOR or bs[510:512] != b"\x55\xaa" or bs[82:87] != b"FAT32":
            raise FatError("not a FAT32 volume")
        bps, spc, res, nfats = struct.unpack_from("<HBHB", bs, 11)
        if bps != SECTOR or spc == 0:
            raise FatError("unsupported FAT32 geometry")
        self.spc, self.res, self.nfats = spc, res, nfats
        self.fat_sectors = struct.unpack_from("<I", bs, 36)[0]
        self.root = struct.unpack_from("<I", bs, 44)[0]
        self.volume_id = struct.unpack_from("<I", bs, 67)[0]
        self.label = bs[71:82].decode("ascii", "replace").rstrip()
        self.cb = spc * SECTOR
        self.data_start = res + nfats * self.fat_sectors

    def _next(self, c: int) -> int:
        off = self.res * SECTOR + c * 4
        return struct.unpack("<I", self.read(off, 4))[0] & 0x0FFFFFFF

    def _chain(self, c: int) -> Iterator[int]:
        seen = 0
        while 2 <= c < 0x0FFFFFF8:
            yield c
            seen += 1
            if seen > 1 << 28:
                raise FatError("cluster chain loop")
            c = self._next(c)

    def _clusters_data(self, first: int, size: int | None) -> bytes:
        out = bytearray()
        for c in self._chain(first):
            out += self.read((self.data_start + (c - 2) * self.spc) * SECTOR, self.cb)
            if size is not None and len(out) >= size:
                break
        return bytes(out[:size] if size is not None else out)

    def listdir(self, cluster: int) -> list[tuple[str, int, int, bool]]:
        """[(name, first cluster, size, is_dir)] of the directory at CLUSTER."""
        raw = self._clusters_data(cluster, None)
        out, lfn = [], {}
        for i in range(0, len(raw), 32):
            e = raw[i:i + 32]
            if e[0] == 0:
                break
            if e[0] == 0xE5:
                lfn = {}
                continue
            if e[11] == ATTR_LFN:
                seq = e[0] & 0x1F
                lfn[seq] = e[1:11] + e[14:26] + e[28:32]
                continue
            if e[11] & ATTR_VOLUME:
                lfn = {}
                continue
            name = short_to_name(e[:11])
            if lfn:
                u = b"".join(lfn[k] for k in sorted(lfn))
                long_ = u.decode("utf-16-le", "replace").split("\0")[0]
                if long_:
                    name = long_
            lfn = {}
            hi, lo = struct.unpack_from("<H", e, 20)[0], struct.unpack_from("<H", e, 26)[0]
            size = struct.unpack_from("<I", e, 28)[0]
            if name in (".", ".."):
                continue
            out.append((name, (hi << 16) | lo, size, bool(e[11] & ATTR_DIR)))
        return out

    def stat(self, path: str) -> tuple[int, int, bool] | None:
        cluster, size, is_dir = self.root, 0, True
        for part in [p for p in path.replace("\\", "/").split("/") if p]:
            if not is_dir:
                return None
            for name, c, s, d in self.listdir(cluster):
                if name.lower() == part.lower():
                    cluster, size, is_dir = c, s, d
                    break
            else:
                return None
        return cluster, size, is_dir

    def read_file(self, path: str) -> bytes | None:
        st = self.stat(path)
        if st is None or st[2]:
            return None
        cluster, size, _ = st
        return self._clusters_data(cluster, size) if size else b""
