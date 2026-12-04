"""Stage 4 core: partition tables, FAT32, payload, drive plan, safety, images."""

from __future__ import annotations

import json
import os
import re
import struct
import zlib

import pytest

from mbusb_manager.core import drive, fat32, images as I, layout as L, payload as P, ptable, safety
from mbusb_manager.platform.windows.backend import parse_disk_list

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
MIB = 1 << 20


class Disk:
    """A sparse in-memory disk for plans."""

    def __init__(self, size: int):
        self.size = size
        self.blocks: dict[int, bytearray] = {}

    def write(self, off: int, data: bytes):
        pos = 0
        while pos < len(data):
            b, o = divmod(off + pos, MIB)
            blk = self.blocks.setdefault(b, bytearray(MIB))
            n = min(MIB - o, len(data) - pos)
            blk[o:o + n] = data[pos:pos + n]
            pos += n

    def read(self, off: int, n: int) -> bytes:
        out = bytearray()
        while n > 0:
            b, o = divmod(off, MIB)
            k = min(MIB - o, n)
            blk = self.blocks.get(b)
            out += blk[o:o + k] if blk else bytes(k)
            off += k
            n -= k
        return bytes(out)


def fake_payload() -> P.Payload:
    boot = bytearray(512)
    boot[510:512] = b"\x55\xaa"
    core = bytearray(512 * 3)
    struct.pack_into("<QHH", core, 512 - 12, 2, 2, 0x820)
    esp = {"EFI/BOOT/BOOTX64.EFI": b"MZ" + b"x" * 5000, "EFI/BOOT/grubx64.efi": b"MZ" + b"g" * 4000,
           "EFI/BOOT/mmx64.efi": b"MZ" + b"m" * 3000, "ENROLL_THIS_KEY_IN_MOKMANAGER.cer": b"0" * 900,
           "boot/grub/grub.cfg": b"menuentry x {}\n",
           "multiboot/VERSION": b"9.9.9\n", P.GRUBENV: P.empty_grubenv()}
    import hashlib
    man = "".join(f"{hashlib.sha256(v).hexdigest()}  esp/{k}\n" for k, v in esp.items()
                  if k != P.GRUBENV)
    esp["multiboot/manifest.sha256"] = man.encode()
    return P.Payload("9.9.9", esp=esp, bios={"boot.img": bytes(boot), "core-mbr.img": bytes(core),
                                              "core-gpt.img": bytes(core)},
                     data={"multiboot/config/settings.ini": b"[menu]\ntimeout = 5\n"},
                     data_dirs=["ISO", "ISO/Linux"])


# ------------------------------------------------------------------ ptable

@pytest.mark.parametrize("scheme", ["mbr", "gpt"])
def test_ptable_roundtrip(scheme):
    size = 8 << 30
    lay = L.compute(size, scheme, "exfat")
    d = Disk(size)
    for w in ptable.build(lay, disk_signature=0x1234):
        d.write(w.offset, w.data)
    got_scheme, entries = ptable.parse(d.read)
    assert got_scheme == scheme
    by = {e.number: e for e in entries}
    for p in lay.partitions:
        assert by[p.number].start == p.start and by[p.number].size == p.size
    if scheme == "gpt":
        # backup header in the last sector, pointing back to LBA 1
        last = d.read(size - 512, 512)
        assert last[:8] == b"EFI PART"
        cur, other = struct.unpack_from("<QQ", last, 24)
        assert cur == size // 512 - 1 and other == 1
        h = bytearray(last[:92])
        crc = struct.unpack_from("<I", h, 16)[0]
        struct.pack_into("<I", h, 16, 0)
        assert zlib.crc32(bytes(h)) & 0xFFFFFFFF == crc
        assert by[2].name == "MBUSB-EFI"
    else:
        assert by[1].active and by[2].mbr_type == 0xEF


def test_ptable_damaged_gpt_is_none():
    lay = L.compute(8 << 30, "gpt", "exfat")
    d = Disk(8 << 30)
    for w in ptable.build(lay):
        d.write(w.offset, w.data)
    d.write(512 + 100, b"\xff" * 4)  # inside the header... beyond 92 bytes: harmless
    assert ptable.parse(d.read)[0] == "gpt"
    d.write(512 + 40, b"\xff" * 4)  # first usable LBA: CRC breaks
    assert ptable.parse(d.read)[0] == "none"


# ------------------------------------------------------------------ fat32

def test_fat32_roundtrip_names():
    files = {"EFI/BOOT/BOOTX64.EFI": b"a" * 3000, "grub.cfg": b"x",
             "Кириллица и пробелы.txt": b"ru", "abcdefghijklm.txt": b"", "abcdefghijklm": b"13",
             "dir with many/" + "f" * 40 + ".bin": b"z" * 10}
    for i in range(60):  # a directory larger than one cluster
        files[f"many/file-number-{i:03d}.mod"] = bytes([i]) * (i + 1)
    img = fat32.build_image(70 * 2048, files, label="MBUSB-EFI", volume_id=1)
    r = fat32.Reader(lambda o, n: img[o:o + n])
    assert r.label == "MBUSB-EFI"
    for k, v in files.items():
        assert r.read_file(k) == v, k
    assert r.read_file("efi/boot/bootx64.efi") == files["EFI/BOOT/BOOTX64.EFI"]
    assert r.read_file("missing") is None
    assert {n for n, *_ in r.listdir(r.root)} >= {"EFI", "grub.cfg", "Кириллица и пробелы.txt"}


def test_fat32_errors():
    with pytest.raises(fat32.FatError):
        fat32.geometry(20 * 2048)  # 20 MiB: too few clusters for FAT32
    with pytest.raises(fat32.FatError):
        fat32.build_image(70 * 2048, {"a": b"1", "A": b"2"})
    with pytest.raises(fat32.FatError):
        fat32.build_image(70 * 2048, {"big": b"x" * (80 << 20)})


def test_fat32_short_names_unique():
    used: set[bytes] = set()
    names = []
    for i in range(12):  # the builder adds every name to USED, as here
        n = fat32._make_short(f"long-name-{i}.cfg", used)
        used.add(n)
        names.append(n)
    assert len(set(names)) == 12 and names[0] == b"LONG-N~1CFG" and names[9] == b"LONG-~10CFG"
    assert fat32._make_short("BOOTX64.EFI", set()) == b"BOOTX64 EFI"


# ------------------------------------------------------------------ payload

def test_payload_dir_and_zip(tmp_path):
    pl = fake_payload()
    src = tmp_path / "p"
    for top, files in (("esp", pl.esp), ("bios", pl.bios), ("data", pl.data)):
        for k, v in files.items():
            f = src / top / k
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(v)
    (src / "data" / "ISO" / "Linux").mkdir(parents=True)
    import hashlib
    man = "".join(f"{hashlib.sha256(v).hexdigest()}  {top}/{k}\n"
                  for top, files in (("esp", pl.esp), ("bios", pl.bios)) for k, v in files.items()
                  if k not in (P.GRUBENV, "multiboot/manifest.sha256"))
    (src / "manifest.sha256").write_text(man)
    (src / "esp/multiboot/manifest.sha256").write_text(man)
    a = P.load(str(src))
    assert a.version == "9.9.9" and "ISO/Linux" in a.data_dirs
    P.make_zip(str(src), str(tmp_path / "p.zip"))
    b = P.load(str(tmp_path / "p.zip"))
    assert b.esp == a.esp and b.bios == a.bios and "ISO/Linux" in b.data_dirs
    (src / "esp/boot/grub/grub.cfg").write_bytes(b"tampered")
    with pytest.raises(P.PayloadError, match="damaged"):
        P.load(str(src))


def test_payload_without_secure_boot_chain_refused(tmp_path):
    """A payload whose ESP lacks grubx64.efi (shim would have nothing to
    start) is not accepted."""
    import hashlib
    pl = fake_payload()
    src = tmp_path / "p"
    for part, files in (("esp", pl.esp), ("bios", pl.bios), ("data", pl.data)):
        for k, v in files.items():
            if k == "EFI/BOOT/grubx64.efi" or k == "multiboot/manifest.sha256":
                continue
            f = src / part / k
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(v)
    man = "".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.relative_to(src).as_posix()}\n"
                  for f in sorted(src.rglob("*")) if f.is_file() and f.name != "grubenv")
    (src / "manifest.sha256").write_text(man)
    (src / "esp/multiboot/manifest.sha256").write_text(man)
    with pytest.raises(P.PayloadError, match="grubx64.efi"):
        P.load(str(src))


@pytest.mark.skipif(not os.path.isdir(os.environ.get("OUT", os.path.join(ROOT, "out")) + "/payload"),
                    reason="payload not built")
def test_real_payload_loads():
    pl = P.load(os.path.join(os.environ.get("OUT", os.path.join(ROOT, "out")), "payload"))
    assert pl.version and "EFI/BOOT/BOOTX64.EFI" in pl.esp
    # Secure Boot chain: shim (Microsoft-signed) -> grubx64.efi signed with
    # the project key, whose certificate is the one users enroll.
    assert pl.esp["EFI/BOOT/BOOTX64.EFI"] == open(
        os.path.join(ROOT, "third_party", "shim", "shimx64.efi"), "rb").read()
    assert pl.esp["ENROLL_THIS_KEY_IN_MOKMANAGER.cer"] == open(
        os.path.join(ROOT, "boot", "secureboot", "mbusb-sb.cer"), "rb").read()
    assert b".sbat" in pl.esp["EFI/BOOT/grubx64.efi"][:4096]


# ------------------------------------------------------------------ drive plan

@pytest.mark.parametrize("scheme,fs", [("mbr", "exfat"), ("gpt", "ntfs"), ("mbr", "fat32")])
def test_prepare_inspect_update(scheme, fs):
    size = 2 << 30
    d = Disk(size)
    d.write(size - 512, b"OLD GPT BACKUP".ljust(512, b"\0"))
    lay = L.compute(size, scheme, fs)
    pl = fake_payload()
    for off, data in drive.prepare_writes(lay, pl, seed=1):
        assert off % 512 == 0 and len(data) % 512 == 0
        d.write(off, data)
    if scheme == "mbr":
        assert d.read(size - 512, 512) == bytes(512)  # old signature wiped
    st = drive.inspect(d.read, size)
    assert st.version == "9.9.9" and st.scheme == scheme and st.esp_label == "MBUSB-EFI"
    assert st.layout.esp.start == lay.esp.start
    seen = []
    assert drive.verify_esp(d.read, st, progress=lambda a, b: seen.append((a, b))) == []
    assert seen and seen[-1][0] == seen[-1][1] > 0  # progress reaches 100 %
    assert all(a <= b for a, b in seen)
    calls = []

    def cancel():
        calls.append(1)
        return len(calls) > 1  # stop before the second file

    with pytest.raises(I.Cancelled):
        drive.verify_esp(d.read, st, cancel=cancel)
    assert drive.verify_bootcode(d.read, st, pl) == []
    if fs == "fat32":
        r = fat32.Reader(lambda o, n: d.read(lay.data.start * 512 + o, n))
        assert r.label == "MBUSB"
    # GRUB changed grubenv; an update keeps it, data partition untouched
    head = P.empty_grubenv()[:P.empty_grubenv().index(b"!!!\n") + 4]
    body = b"mbusb_last=/ISO/x\n"
    env = head + body + b"#" * (1024 - len(head) - len(body))
    esp = fat32.Reader(lambda o, n: d.read(lay.esp.start * 512 + o, n))
    c, sz, _ = esp.stat(P.GRUBENV)
    off = lay.esp.start * 512 + (esp.data_start + (c - 2) * esp.spc) * 512
    d.write(off, bytes(env))
    data_before = d.read(lay.data.start * 512, 4 * MIB)
    pl2 = fake_payload()
    pl2.version = "10.0.0"
    pl2.esp["multiboot/VERSION"] = b"10.0.0\n"
    for o, data in drive.update_writes(drive.inspect(d.read, size), pl2, d.read):
        assert not (lay.data.start * 512 <= o < (lay.data.end + 1) * 512)
        d.write(o, data)
    st2 = drive.inspect(d.read, size)
    assert st2.version == "10.0.0" and st2.grubenv == bytes(env)
    assert d.read(lay.data.start * 512, 4 * MIB) == data_before
    # damage a boot file: the check finds it
    esp = fat32.Reader(lambda o, n: d.read(lay.esp.start * 512 + o, n))
    c, sz, _ = esp.stat("boot/grub/grub.cfg")
    d.write(lay.esp.start * 512 + (esp.data_start + (c - 2) * esp.spc) * 512, b"X" * 512)
    assert any("grub.cfg" in p for p in drive.verify_esp(d.read, st2))


def test_inspect_foreign_disk():
    d = Disk(1 << 30)
    with pytest.raises(drive.NotPrepared):
        drive.inspect(d.read, 1 << 30)
    # a normal one-partition stick
    e = ptable._mbr_entry(False, 0x07, 2048, 100000)
    d.write(0, ptable.mbr_sector([e], 1))
    with pytest.raises(drive.NotPrepared):
        drive.inspect(d.read, 1 << 30)


# ------------------------------------------------------------------ safety

def usb(**kw) -> safety.DiskInfo:
    base = dict(number=2, path=r"\\.\PhysicalDrive2", model="SanDisk Ultra", serial="4C53",
                size=32 << 30, bus="USB")
    base.update(kw)
    return safety.DiskInfo(**base)


def test_safety_rules():
    assert safety.refusals(usb(), test_vhd="") == []
    assert safety.refusals(usb(is_system=True), test_vhd="")
    assert safety.refusals(usb(is_boot=True), test_vhd="")
    assert safety.refusals(usb(system_root=True), test_vhd="")
    assert safety.refusals(usb(pagefile=True), test_vhd="")
    assert safety.refusals(usb(bitlocker=True), test_vhd="")
    assert safety.refusals(usb(partitions=[safety.PartInfo(1, 0, 1, hiberfile=True)]), test_vhd="")
    assert safety.refusals(usb(bus="SATA"), test_vhd="")
    assert safety.refusals(usb(bus="NVMe"), test_vhd="")
    assert safety.refusals(usb(number=0, bus="SATA"), test_vhd="")
    assert safety.refusals(usb(number=0), test_vhd="") == []  # USB disk 0 (no internal disks)
    assert safety.refusals(usb(bus="SD"), test_vhd="")
    assert safety.refusals(usb(bus="SD"), allow_cards=True, test_vhd="") == []
    assert safety.refusals(usb(sector_size=4096), test_vhd="")
    assert safety.refusals(usb(size=512 << 20), test_vhd="")
    assert safety.refusals(usb(readonly=True), test_vhd="")
    vhd = usb(bus="File Backed Virtual", location=r"C:\t\test.vhd")
    assert safety.refusals(vhd, test_vhd="")
    assert safety.refusals(vhd, test_vhd=r"C:\t\other.vhd")
    assert safety.refusals(vhd, test_vhd=r"C:\t\test.vhd") == []
    # a test VHD path never makes a real disk acceptable
    assert safety.refusals(usb(bus="SATA", location=r"C:\t\test.vhd"), test_vhd=r"C:\t\test.vhd")


def test_same_disk():
    a = usb()
    assert safety.same_disk(a, usb())
    assert not safety.same_disk(a, usb(serial="other"))
    assert not safety.same_disk(a, usb(size=64 << 30))
    assert not safety.same_disk(a, usb(number=3))


def test_parse_windows_disk_list():
    j = {"system": "C", "pagefile": "C", "bitlocker": None, "disks": [
        {"number": 0, "model": "Samsung SSD 980", "serial": "S1", "size": 500107862016, "bus": 17,
         "is_system": True, "is_boot": True, "offline": False, "readonly": False, "location": "",
         "unique_id": "u0", "sector": 512, "parts": [
             {"number": 1, "letter": "", "offset": 1048576, "size": 104857600, "type": "System",
              "is_system": True, "is_boot": False, "fs": "FAT32", "label": "",
              "paths": ["\\\\?\\Volume{1}\\"], "hiber": False},
             {"number": 3, "letter": "C", "offset": 122683392, "size": 499000000000, "type": "Basic",
              "is_system": False, "is_boot": True, "fs": "NTFS", "label": "", "paths":
              ["C:\\", "\\\\?\\Volume{3}\\"], "hiber": True}]},
        {"number": 1, "model": "Kingston DataTraveler", "serial": "AB12", "size": 31004295168,
         "bus": "USB", "is_system": False, "is_boot": False, "offline": False, "readonly": False,
         "location": "", "unique_id": "u1", "sector": 512,
         "parts": {"number": 1, "letter": "E", "offset": 1048576, "size": 31000000000,
                   "type": "IFS", "is_system": False, "is_boot": False, "fs": "exFAT",
                   "label": "STICK", "paths": ["E:\\", "\\\\?\\Volume{9}\\"], "hiber": False}}]}
    disks = parse_disk_list(json.dumps(j))
    sysd, stick = disks
    assert sysd.bus == "NVMe" and sysd.system_root and sysd.pagefile
    assert safety.refusals(sysd, test_vhd="")
    assert stick.bus == "USB" and stick.letters == ["E"] and stick.partitions[0].volume_paths == ["\\\\?\\Volume{9}\\"]
    assert safety.refusals(stick, test_vhd="") == []


# ------------------------------------------------------------------ images

def test_category_rules_match_grub_module():
    src = open(os.path.join(ROOT, "boot/grub-module/mbusb/category.c"), encoding="utf-8").read()
    rules = [(c.lower(), k) for c, k in re.findall(r'\{MBUSB_CAT_(\w+), "([^"]+)"\}', src)]
    assert rules == I.RULES
    for cid, folder, ru, en, aliases in I.CATEGORIES:
        assert f'"{cid}", "{ru}"' in src, cid
        assert f'"{en}"' in src, cid


def test_guess_category():
    assert I.guess_category("/ISO/x/ubuntu-24.04.iso") == "linux"
    assert I.guess_category("/ISO/Rescue/foo.iso") == "rescue"
    assert I.guess_category("/ISO/Антивирусы и Rescue/foo.iso") == "rescue"
    assert I.guess_category("/ISO/Linux/memtest.iso") == "diagnostics"  # name wins
    assert I.guess_category("/foo.iso") == "other"
    assert I.target_path("/x", "C:/dl/HBCD_PE_x64.iso".replace("/", os.sep)) == "/ISO/WinPE/HBCD_PE_x64.iso"


def test_images_listing_and_ini(tmp_path):
    r = str(tmp_path)
    for p in ("ISO/Linux/a.iso", "ISO/Linux/b.img", "ISO/Linux/c.txt", "multiboot/x.iso",
              "$RECYCLE.BIN/d.iso", "System Volume Information/e.iso", ".hidden/f.iso",
              "ISO/Linux/g.iso.part", "1/2/3/4/5/6/7/8/9/deep.iso"):
        f = tmp_path / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 10)
    imgs = I.list_images(r)
    assert [i.rel for i in imgs] == ["/ISO/Linux/a.iso", "/ISO/Linux/b.img"]
    I.set_image_options(r, "/ISO/Linux/a.iso", title="Мой образ", category="rescue", hidden="yes")
    a = I.list_images(r)[0]
    assert a.title == "Мой образ" and a.category == "rescue" and a.hidden
    raw = open(os.path.join(r, I.IMAGES_INI), "rb").read()
    assert raw.startswith(b"; mbusb-checksum: crc32=") and b"[/ISO/Linux/a.iso]" in raw
    I.set_image_options(r, "/iso/linux/A.ISO", hidden="")
    assert not I.list_images(r)[0].hidden and I.list_images(r)[0].title == "Мой образ"
    I.remove_image(r, "/ISO/Linux/a.iso")
    assert [i.rel for i in I.list_images(r)] == ["/ISO/Linux/b.img"]
    assert "a.iso" not in open(os.path.join(r, I.IMAGES_INI), encoding="utf-8").read()


def test_copy_image_cancel_and_fat32(tmp_path):
    src = tmp_path / "src.iso"
    src.write_bytes(os.urandom(3 * I.CHUNK + 5))
    root = tmp_path / "stick"
    root.mkdir()
    sha = I.copy_image(str(src), str(root), "/ISO/Other/src.iso")
    import hashlib
    assert sha == hashlib.sha256(src.read_bytes()).hexdigest()
    assert (root / "ISO/Other/src.iso").read_bytes() == src.read_bytes()
    calls = []
    with pytest.raises(I.Cancelled):
        I.copy_image(str(src), str(root), "/ISO/Other/x.iso", cancel=lambda: calls.append(1) or len(calls) > 2)
    assert not (root / "ISO/Other/x.iso").exists() and not (root / "ISO/Other/x.iso.part").exists()
    big = tmp_path / "big.iso"
    with open(big, "wb") as f:
        f.truncate(I.FAT32_MAX_FILE + 1)
    with pytest.raises(OSError, match="4 GiB"):
        I.copy_image(str(big), str(root), "/ISO/Other/big.iso", fs="fat32")


def test_settings_roundtrip(tmp_path):
    r = str(tmp_path)
    s = I.read_settings(r)
    assert s.get("timeout") == "10" and s.source == "missing"
    s.values["timeout"] = "0"
    s.values["language"] = "en"
    I.write_settings(r, s)
    s2 = I.read_settings(r)
    assert s2.get("timeout") == "0" and s2.get("language") == "en" and s2.source == "file"


def test_legacy_resolution_read_as_auto(tmp_path):
    # 0.1.x wrote its default "1024x768,auto" into every settings.ini; the
    # laptop screen then stretched the menu. It is now read as "auto".
    root = str(tmp_path)
    s = I.Settings()
    s.values["resolution"] = "1024x768,auto"
    I.write_settings(root, s)
    assert I.read_settings(root).get("resolution") == "auto"
    s.values["resolution"] = "1920x1080,auto"  # chosen by the user: kept
    I.write_settings(root, s)
    assert I.read_settings(root).get("resolution") == "1920x1080,auto"
    assert I.read_settings(str(tmp_path / "none")).get("resolution") == "auto"
