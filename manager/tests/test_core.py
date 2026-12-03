"""Unit tests for the platform-independent core (run: cd manager && python3 -m pytest)."""

import os
import struct
import zlib

import pytest

from mbusb_manager.core import bootcode, inifile, layout as L

GIB = 1 << 30


# ------------------------------------------------------------------ layout

@pytest.mark.parametrize("size", [512 << 20, 8 * GIB, 64 * GIB, 2047 * GIB])
def test_mbr_layout(size):
    lay = L.compute(size, "mbr", "exfat")
    d, e = lay.data, lay.esp
    assert d.number == 1 and e.number == 2
    assert d.start == 2048 and d.active
    assert d.mbr_type == 0x07 and e.mbr_type == 0xEF
    assert e.size == 128 * 2048
    assert d.end + 1 == e.start  # contiguous
    assert e.end < lay.disk_sectors
    assert all(p.start % 2048 == 0 and p.size % 2048 == 0 for p in lay.partitions)
    assert lay.core_lba == 1


@pytest.mark.parametrize("size", [512 << 20, 64 * GIB, 3 * 1024 * GIB])
def test_gpt_layout(size):
    lay = L.compute(size, "gpt", "ntfs")
    b = lay.by_name("biosboot")
    assert b.number == 3 and b.start == 2048 and b.size == 2048
    assert lay.data.number == 1 and lay.data.start == 4096
    assert lay.esp.number == 2
    # 1 MiB at the end is left for the backup GPT
    assert lay.esp.end <= lay.disk_sectors - 2048 - 1 + 1
    assert lay.disk_sectors - (lay.esp.end + 1) >= 33
    assert lay.core_lba == 2048


def test_mbr_refuses_over_2tib():
    with pytest.raises(L.LayoutError):
        L.compute(3 * 1024 * GIB, "mbr", "exfat")
    assert L.recommended_scheme(3 * 1024 * GIB) == "gpt"
    assert L.recommended_scheme(64 * GIB) == "mbr"


def test_too_small():
    with pytest.raises(L.LayoutError):
        L.compute(150 << 20, "mbr", "exfat")


def test_fat32_type():
    assert L.compute(8 * GIB, "mbr", "fat32").data.mbr_type == 0x0C


# ------------------------------------------------------------------ boot code

def fake_boot_img():
    b = bytearray(512)
    struct.pack_into("<Q", b, 0x5C, 1)
    b[0x66:0x68] = b"\xeb\x05"
    b[510:512] = b"\x55\xaa"
    return bytes(b)


def fake_core_img(nsec=57):
    b = bytearray(nsec * 512 - 100)
    struct.pack_into("<QHH", b, 512 - 12, 2, nsec - 1, 0x820)
    return bytes(b)


def fake_sector0():
    s = bytearray(512)
    s[0x1B8:0x1BC] = b"SIGN"
    s[0x1BE] = 0x80
    s[510:512] = b"\x55\xaa"
    return bytes(s)


def test_bootcode_mbr():
    lay = L.compute(8 * GIB, "mbr", "exfat")
    writes = dict(bootcode.build(lay, fake_boot_img(), fake_core_img(), fake_sector0()))
    s0 = writes[0]
    assert struct.unpack_from("<Q", s0, 0x5C)[0] == 1
    assert s0[0x66:0x68] == b"\x90\x90"
    assert s0[0x1B8:0x1BC] == b"SIGN" and s0[0x1BE] == 0x80  # table preserved
    core = writes[512]
    assert struct.unpack_from("<QHH", core, 500) == (2, 56, 0x820)
    assert len(core) % 512 == 0


def test_bootcode_gpt():
    lay = L.compute(8 * GIB, "gpt", "exfat")
    writes = dict(bootcode.build(lay, fake_boot_img(), fake_core_img(), fake_sector0()))
    assert struct.unpack_from("<Q", writes[0], 0x5C)[0] == 2048
    assert struct.unpack_from("<QHH", writes[2048 * 512], 500)[0] == 2049


def test_bootcode_rejects_oversized_core():
    lay = L.compute(8 * GIB, "mbr", "exfat")
    with pytest.raises(bootcode.BootCodeError):
        bootcode.build(lay, fake_boot_img(), fake_core_img(3000), fake_sector0())


def test_bootcode_real_grub_images():
    """With the real GRUB images when the payload has been built."""
    out = os.environ.get("OUT", os.path.join(os.path.dirname(__file__), "..", "..", "out"))
    bios = os.path.join(out, "payload", "bios")
    if not os.path.isdir(bios):
        pytest.skip("payload not built")
    boot = open(os.path.join(bios, "boot.img"), "rb").read()
    for scheme, core in (("mbr", "core-mbr.img"), ("gpt", "core-gpt.img")):
        lay = L.compute(8 * GIB, scheme, "exfat")
        bootcode.build(lay, boot, open(os.path.join(bios, core), "rb").read(), fake_sector0())


# ------------------------------------------------------------------ ini

SAMPLE = [
    ("/ISO/Linux/ubuntu.iso", [("title", "Ubuntu 24.04 ; LTS"), ("priority", "10")]),
    ("/ISO/Другие/образ.iso", [("category", "other"), ("params", " quiet ")]),
]


def test_ini_roundtrip_and_crc(tmp_path):
    p = str(tmp_path / "images.ini")
    inifile.write(p, SAMPLE, header="test")
    raw = open(p, "rb").read()
    assert raw.startswith(b"; mbusb-checksum: crc32=")
    assert inifile.verify_crc(raw) is True
    secs, src = inifile.read(p)
    assert src == "file"
    assert secs == SAMPLE


def test_ini_crc_matches_grub_definition(tmp_path):
    p = str(tmp_path / "x.ini")
    inifile.write(p, SAMPLE)
    raw = open(p, "rb").read()
    first, body = raw.split(b"\n", 1)
    assert int(first.split(b"=")[1], 16) == zlib.crc32(body)


def test_ini_backup_on_corruption(tmp_path):
    p = str(tmp_path / "images.ini")
    inifile.write(p, SAMPLE)
    inifile.write(p, SAMPLE + [("/new.iso", [("title", "new")])])
    assert os.path.exists(p + ".bak")
    data = bytearray(open(p, "rb").read())
    data[-5] ^= 0x20  # damage the newest copy
    open(p, "wb").write(data)
    secs, src = inifile.read(p)
    assert src == "bak" and secs == SAMPLE


def test_ini_inline_comment_and_quotes():
    secs = inifile.parse('[a]\nk = v ; comment\nq = "x ; y"\nh = a#b\n')
    assert secs == [("a", [("k", "v"), ("q", "x ; y"), ("h", "a#b")])]


def test_ini_syntax_error():
    with pytest.raises(inifile.IniError):
        inifile.parse("[a]\nnot a pair\n")


def test_ini_hand_edit_without_checksum(tmp_path):
    p = tmp_path / "settings.ini"
    p.write_text("[menu]\ntimeout = 5\n", encoding="utf-8")
    assert inifile.verify_crc(p.read_bytes()) is None
    assert inifile.read(str(p))[0] == [("menu", [("timeout", "5")])]
