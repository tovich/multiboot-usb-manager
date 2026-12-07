"""Images on the MBUSB partition: listing, categories, images.ini, settings.ini,
copying with progress and SHA256.

Works on a directory (the mounted MBUSB partition: a drive letter on
Windows, a mount point on Linux), so it is the same on both systems.
The rules follow the GRUB module, so the tool shows what the boot menu will
show:
* scanning: boot/grub-module/mbusb/scan.c (skipped folders, depth, extensions);
* categories: boot/grub-module/mbusb/category.c (keywords in the file name
  first, then the nearest parent folder); tests/test_images.py checks that
  the keyword table below equals the one in category.c.
"""

from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass, field
from typing import Callable

from . import inifile

CONFIG_DIR = "multiboot/config"
IMAGES_INI = CONFIG_DIR + "/images.ini"
SETTINGS_INI = CONFIG_DIR + "/settings.ini"

# id, folder name on the drive, Russian label, English label, folder aliases
CATEGORIES = [
    ("windows", "Windows", "Windows", "Windows", ("win",)),
    ("winpe", "WinPE", "Windows PE", "Windows PE", ("pe", "win-pe")),
    ("linux", "Linux", "Linux", "Linux", ()),
    ("rescue", "Rescue", "Антивирусы и Rescue", "Antivirus & Rescue",
     ("antivirus", "utilities", "tools")),
    ("diagnostics", "Diagnostics", "Диагностика", "Diagnostics", ("diag", "test", "tests")),
    ("virtualization", "Virtualization", "Виртуализация", "Virtualization",
     ("virt", "hypervisor")),
    ("other", "Other", "Другие", "Other", ("misc",)),
]
CATEGORY_IDS = [c[0] for c in CATEGORIES]

# (category, keyword in the lower-case file name), checked in this order.
RULES = [
    ("winpe", "winpe"), ("winpe", "win_pe"), ("winpe", "win-pe"), ("winpe", "hbcd"),
    ("winpe", "hiren"), ("winpe", "strelec"), ("winpe", "sergei"), ("winpe", "pe_x64"),
    ("winpe", "pex64"), ("winpe", "pe-x64"), ("winpe", "medicat"),
    ("winpe", "gandalf"), ("winpe", "anhdv"), ("winpe", "bootpe"),
    ("virtualization", "esxi"), ("virtualization", "vmvisor"),
    ("virtualization", "vmware"), ("virtualization", "proxmox"),
    ("virtualization", "pve-"), ("virtualization", "pve_"),
    ("virtualization", "xcp-ng"), ("virtualization", "xenserver"),
    ("virtualization", "citrix-hypervisor"), ("virtualization", "hyper-v"),
    ("virtualization", "hyperv"), ("virtualization", "harvester"),
    ("virtualization", "ovirt"), ("diagnostics", "memtest"), ("diagnostics", "mt86"),
    ("diagnostics", "hdat2"), ("diagnostics", "victoria"), ("diagnostics", "mhdd"),
    ("diagnostics", "ubcd"), ("diagnostics", "ultimatebootcd"),
    ("diagnostics", "passmark"), ("diagnostics", "diag"), ("diagnostics", "hwinfo"),
    ("diagnostics", "stresslinux"), ("diagnostics", "burnin"), ("diagnostics", "aida"),
    ("rescue", "rescue"), ("rescue", "sysresccd"), ("rescue", "kaspersky"),
    ("rescue", "krd"), ("rescue", "drweb"), ("rescue", "eset_"), ("rescue", "eset-"),
    ("rescue", "eset "), ("rescue", "avira"), ("rescue", "bitdefender"),
    ("rescue", "sophos"), ("rescue", "avast"), ("rescue", "clonezilla"),
    ("rescue", "gparted"), ("rescue", "boot-repair"), ("rescue", "supergrub"),
    ("rescue", "super_grub"), ("rescue", "testdisk"), ("rescue", "trinity"),
    ("rescue", "ophcrack"), ("rescue", "partedmagic"), ("rescue", "pmagic"),
    ("rescue", "macrium"), ("rescue", "acronis"), ("rescue", "aomei"),
    ("rescue", "paragon"), ("rescue", "veeam"), ("windows", "windows"),
    ("windows", "win10"), ("windows", "win11"), ("windows", "win7"),
    ("windows", "win8"), ("windows", "winserver"), ("windows", "win_server"),
    ("windows", "_server_20"), ("windows", "x64fre"), ("windows", "x86fre"),
    ("windows", "amd64fre"), ("windows", "consumer_editions"),
    ("windows", "business_editions"), ("windows", "_ltsc"), ("linux", "linux"),
    ("linux", "ubuntu"), ("linux", "debian"), ("linux", "mint"), ("linux", "rocky"),
    ("linux", "alma"), ("linux", "centos"), ("linux", "fedora"),
    ("linux", "archlinux"), ("linux", "manjaro"), ("linux", "kali"),
    ("linux", "opensuse"), ("linux", "sles"), ("linux", "rhel"),
    ("linux", "oraclelinux"), ("linux", "astra"), ("linux", "redos"),
    ("linux", "red-os"), ("linux", "alt-workstation"), ("linux", "alt-server"),
    ("linux", "alt-education"), ("linux", "alt-kworkstation"), ("linux", "elementary"),
    ("linux", "pop-os"), ("linux", "pop_os"), ("linux", "zorin"), ("linux", "gentoo"),
    ("linux", "slackware"), ("linux", "nixos"), ("linux", "endeavouros"),
    ("linux", "tails-"), ("linux", "parrot"), ("linux", "deepin"), ("linux", "garuda"),
    ("linux", "nobara"), ("linux", "cachyos"), ("linux", "rosa"),
    ("linux", "calculate"), ("linux", "mx-"), ("linux", "void-live"),
    ("linux", "kubuntu"), ("linux", "xubuntu"),
]

SYSTEM_DIRS = {"system volume information", "$recycle.bin", "recycler", "$extend",
               "found.000", "lost+found"}
DEFAULT_EXTENSIONS = ".iso,.img"
DEFAULT_DEPTH = 8
FAT32_MAX_FILE = (1 << 32) - 1


def category_label(cat: str, lang: str = "ru") -> str:
    for c in CATEGORIES:
        if c[0] == cat:
            return c[2] if lang == "ru" else c[3]
    return category_label("other", lang)


def category_folder(cat: str) -> str:
    for c in CATEGORIES:
        if c[0] == cat:
            return c[1]
    return "Other"


def _folder_category(folder: str) -> str | None:
    f = folder.casefold()
    for cid, _, ru, en, aliases in CATEGORIES:
        if f in (cid.casefold(), ru.casefold(), en.casefold()) or f in aliases:
            return cid
    return None


def guess_category(rel_path: str) -> str:
    """Category the boot menu gives a file at REL_PATH (without images.ini)."""
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    low = parts[-1].lower() if parts else ""
    for cat, kw in RULES:
        if kw in low:
            return cat
    for folder in reversed(parts[:-1]):
        c = _folder_category(folder)
        if c:
            return c
    return "other"


def norm_key(rel_path: str) -> str:
    """images.ini section name for a file: "/" + path with forward slashes."""
    return "/" + rel_path.replace("\\", "/").lstrip("/")


# ------------------------------------------------------------------ settings

@dataclass
class Settings:
    values: dict[str, str] = field(default_factory=dict)
    source: str = "missing"  # "file", "bak", "missing" or "damaged"

    DEFAULTS = {"language": "ru", "timeout": "10", "sort": "name", "remember_last": "yes",
                "resolution": "auto", "graphics": "yes",
                "extensions": DEFAULT_EXTENSIONS, "scan_depth": str(DEFAULT_DEPTH),
                "serial": "no"}
    SECTIONS = {"language": "menu", "timeout": "menu", "sort": "menu", "remember_last": "menu",
                "resolution": "display", "graphics": "display", "extensions": "scan",
                "scan_depth": "scan", "serial": "debug"}

    def get(self, key: str) -> str:
        return self.values.get(key, self.DEFAULTS.get(key, ""))


LEGACY_RESOLUTION = "1024x768,auto"  # default of 0.1.x, now "auto"


def read_settings(root: str) -> Settings:
    path = os.path.join(root, SETTINGS_INI)
    s = Settings()
    try:
        sections, s.source = inifile.read(path)
    except inifile.IniError:
        s.source = "damaged"
        return s
    for _, items in sections:
        for k, v in items:
            s.values[k.lower()] = v
    if s.values.get("resolution", "").replace(" ", "") == LEGACY_RESOLUTION:
        s.values["resolution"] = "auto"
    return s


def write_settings(root: str, s: Settings) -> None:
    order = ["menu", "display", "scan", "debug"]
    secs: dict[str, list[tuple[str, str]]] = {o: [] for o in order}
    for k in Settings.DEFAULTS:
        secs[Settings.SECTIONS[k]].append((k, s.get(k)))
    for k, v in s.values.items():
        if k not in Settings.DEFAULTS:
            secs["menu"].append((k, v))
    os.makedirs(os.path.join(root, CONFIG_DIR), exist_ok=True)
    inifile.write(os.path.join(root, SETTINGS_INI), [(o, secs[o]) for o in order])


# ------------------------------------------------------------------ images.ini

IMAGE_KEYS = ("title", "category", "priority", "profile", "params", "sha256", "hidden")


def read_images_ini(root: str) -> dict[str, dict[str, str]]:
    """{normalised lower-case key: {key: value}} (other sections are kept)."""
    out: dict[str, dict[str, str]] = {}
    sections, _ = inifile.read(os.path.join(root, IMAGES_INI))
    for sec, items in sections:
        if not sec:
            continue
        out.setdefault(norm_key(sec).lower(), {}).update({k.lower(): v for k, v in items})
    return out


def images_ini_state(root: str) -> str:
    """"file", "bak" (the main file is damaged), "missing" or "damaged"."""
    try:
        return inifile.read(os.path.join(root, IMAGES_INI))[1]
    except inifile.IniError:
        return "damaged"


def write_images_ini(root: str, data: dict[str, dict[str, str]],
                     names: dict[str, str] | None = None) -> None:
    """Write images.ini; NAMES maps a lower-case key to the path as shown."""
    names = names or {}
    sections = []
    for key in sorted(data):
        items = [(k, v) for k, v in data[key].items() if v != ""]
        if items:
            sections.append((names.get(key, key), items))
    os.makedirs(os.path.join(root, CONFIG_DIR), exist_ok=True)
    inifile.write(os.path.join(root, IMAGES_INI), sections)


# ------------------------------------------------------------------ listing

@dataclass
class Image:
    rel: str            # path from the partition root, "/" separators, leading "/"
    size: int
    category: str       # effective category (images.ini, else guessed)
    title: str
    hidden: bool
    options: dict[str, str]

    @property
    def name(self) -> str:
        return self.rel.rsplit("/", 1)[-1]


def list_images(root: str, settings: Settings | None = None) -> list[Image]:
    settings = settings or read_settings(root)
    exts = [e.strip().lower() for e in settings.get("extensions").split(",") if e.strip()]
    try:
        depth = max(1, min(32, int(settings.get("scan_depth"))))
    except ValueError:
        depth = DEFAULT_DEPTH
    try:
        ini = read_images_ini(root)
    except inifile.IniError:
        ini = {}
    out: list[Image] = []

    def walk(d: str, rel: str, level: int):
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name.lower())
        except OSError:
            return
        for e in entries:
            if e.is_dir(follow_symlinks=False):
                n = e.name
                if (n[0] in ".$" or n.lower() in SYSTEM_DIRS
                        or (level == 0 and n.lower() == "multiboot")):
                    continue
                if level + 1 < depth:
                    walk(e.path, rel + "/" + n, level + 1)
            elif e.is_file(follow_symlinks=False):
                dot = e.name.rfind(".")
                if dot <= 0 or e.name[dot:].lower() not in exts:
                    continue
                r = rel + "/" + e.name
                opt = ini.get(r.lower(), {})
                cat = opt.get("category", "").lower()
                if cat not in CATEGORY_IDS:
                    cat = guess_category(r)
                out.append(Image(r, e.stat().st_size, cat,
                                 opt.get("title") or e.name.rsplit(".", 1)[0],
                                 opt.get("hidden", "no").lower() in ("yes", "1", "true"),
                                 opt))
    walk(root, "", 0)
    return out


def set_image_options(root: str, rel: str, **opts: str) -> None:
    """Change keys of one image in images.ini ("" removes a key).

    A damaged images.ini (with no usable backup) is started anew.
    """
    try:
        data = read_images_ini(root)
    except inifile.IniError:
        data = {}
    key = norm_key(rel).lower()
    sec = data.setdefault(key, {})
    for k, v in opts.items():
        if k not in IMAGE_KEYS:
            raise ValueError(f"unknown image option {k}")
        if v == "":
            sec.pop(k, None)
        else:
            sec[k] = v
    names = {norm_key(i.rel).lower(): norm_key(i.rel) for i in list_images(root)}
    write_images_ini(root, data, names)


def forget_image(root: str, rel: str) -> None:
    try:
        data = read_images_ini(root)
    except inifile.IniError:
        return
    if data.pop(norm_key(rel).lower(), None) is not None:
        names = {norm_key(i.rel).lower(): norm_key(i.rel) for i in list_images(root)}
        write_images_ini(root, data, names)


# ------------------------------------------------------------------ copying

class Cancelled(Exception):
    pass


Progress = Callable[[int, int], None]  # (done bytes, total bytes)
CHUNK = 4 << 20
# Written data is forced to the drive every SYNC_EVERY bytes. Without this
# Windows takes the whole image into its write cache at memory speed: the
# progress reaches 100 % at once, then the final fsync waits for minutes and
# "Cancel" cannot be honoured. With it the progress follows the real speed
# of the drive and a cancel takes effect within one block.
SYNC_EVERY = 16 * 1024 * 1024


def target_path(root: str, src: str, category: str | None = None) -> str:
    """Where an image goes: ISO/<category folder>/<file name>."""
    name = os.path.basename(src)
    cat = category or guess_category(name)
    return "/ISO/" + category_folder(cat) + "/" + name


def preallocate(f, size: int) -> None:
    """Reserve SIZE bytes for the open file F without writing them.

    Windows: SetFileInformationByHandle(FileAllocationInfo) only allocates
    clusters (no data is written, the file length stays 0). Python's
    truncate() must not be used there: the C runtime (_chsize_s) extends a
    file by writing zeros, i.e. the whole image size once more, minutes on a
    USB 2.0 drive with no progress and no way to cancel.
    Elsewhere: ftruncate (a sparse extension, also writes nothing).
    Failures are ignored: the copy works without it, only less contiguous.
    """
    try:
        if os.name == "nt":
            import ctypes
            import msvcrt
            from ctypes import wintypes

            class FILE_ALLOCATION_INFO(ctypes.Structure):
                _fields_ = [("AllocationSize", ctypes.c_longlong)]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                       ctypes.c_void_p, wintypes.DWORD]
            k32.SetFileInformationByHandle.restype = wintypes.BOOL
            info = FILE_ALLOCATION_INFO(size)
            FILE_ALLOCATION_INFO_CLASS = 5  # FileAllocationInfo
            k32.SetFileInformationByHandle(msvcrt.get_osfhandle(f.fileno()),
                                           FILE_ALLOCATION_INFO_CLASS,
                                           ctypes.byref(info), ctypes.sizeof(info))
        else:
            f.truncate(size)
            f.seek(0)
    except (OSError, AttributeError, ValueError):
        pass


def copy_image(src: str, root: str, rel: str, *, fs: str = "", progress: Progress | None = None,
               cancel: Callable[[], bool] | None = None, want_sha256: bool = True) -> str | None:
    """Copy SRC to ROOT/REL; returns the SHA256 of the copied data (or None).

    The file is written as REL + ".part" and renamed at the end, so a
    cancelled or failed copy never looks like a complete image in the menu
    (".part" is not an image extension).
    """
    size = os.path.getsize(src)
    if fs.lower() == "fat32" and size > FAT32_MAX_FILE:
        raise OSError(f"{os.path.basename(src)}: files over 4 GiB cannot be stored on FAT32")
    dst = os.path.join(root, rel.lstrip("/").replace("/", os.sep))
    free = disk_free(root)
    if free is not None and size > free:
        raise OSError(f"not enough free space: need {size}, free {free}")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".part"
    h = hashlib.sha256() if want_sha256 else None
    done = 0
    unsynced = 0
    last = 0.0
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            if progress:
                progress(0, size)
            # one allocation up front: fewer fragments (matters for M3/M3l)
            preallocate(fo, size)
            while True:
                if cancel and cancel():
                    raise Cancelled()
                buf = fi.read(CHUNK)
                if not buf:
                    break
                fo.write(buf)
                if h:
                    h.update(buf)
                done += len(buf)
                unsynced += len(buf)
                if unsynced >= SYNC_EVERY:
                    fo.flush()
                    os.fsync(fo.fileno())
                    unsynced = 0
                if progress and (time.monotonic() - last > 0.2 or done == size):
                    last = time.monotonic()
                    progress(done, size)
            fo.flush()
            os.fsync(fo.fileno())
        if done != size:
            raise OSError(f"{src} changed while copying")
        if os.path.exists(dst):
            os.remove(dst)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return h.hexdigest() if h else None


def sha256_file(path: str, progress: Progress | None = None,
                cancel: Callable[[], bool] | None = None) -> str:
    h = hashlib.sha256()
    size = os.path.getsize(path)
    done, last = 0, 0.0
    with open(path, "rb") as f:
        while True:
            if cancel and cancel():
                raise Cancelled()
            buf = f.read(CHUNK)
            if not buf:
                break
            h.update(buf)
            done += len(buf)
            if progress and (time.monotonic() - last > 0.2 or done == size):
                last = time.monotonic()
                progress(done, size)
    return h.hexdigest()


def disk_free(path: str) -> int | None:
    try:
        import shutil
        return shutil.disk_usage(path).free
    except OSError:
        return None


def remove_image(root: str, rel: str) -> None:
    os.remove(os.path.join(root, rel.lstrip("/").replace("/", os.sep)))
    forget_image(root, rel)
