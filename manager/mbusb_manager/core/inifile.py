"""settings.ini / images.ini: read, write with CRC32 header, atomic replace.

The format is what the GRUB module (boot/grub-module/mbusb/ini.c) reads:

    ; mbusb-checksum: crc32=XXXXXXXX     <- first line, CRC32 of all bytes after it
    [section]
    key = value

Writing goes to FILE.tmp, is flushed to disk, the previous FILE becomes
FILE.bak, then FILE.tmp is renamed to FILE. If the power goes away in the
middle, either FILE or FILE.bak is complete, and GRUB falls back to FILE.bak
when FILE fails the CRC check.
"""

from __future__ import annotations

import os
import zlib

CRC_TAG = "; mbusb-checksum: crc32="


class IniError(ValueError):
    pass


def _strip_value(v: str) -> str:
    v = v.strip()
    if v.startswith('"'):
        end = v.rfind('"')
        if end > 0:
            return v[1:end]
    for i, ch in enumerate(v):
        if ch in ";#" and i > 0 and v[i - 1] in " \t":
            return v[:i].strip()
    return v


def parse(text: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """Return sections in file order: [(section, [(key, value), ...]), ...].

    Keys before the first section belong to section "".
    """
    if text.startswith("﻿"):
        text = text[1:]
    sections: list[tuple[str, list[tuple[str, str]]]] = [("", [])]
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line[0] in ";#":
            continue
        if line.startswith("["):
            end = line.rfind("]")
            if end <= 1:
                raise IniError(f"line {no}: bad section header")
            sections.append((line[1:end].strip(), []))
            continue
        if "=" not in line or line.startswith("="):
            raise IniError(f"line {no}: expected key = value")
        key, value = line.split("=", 1)
        sections[-1][1].append((key.strip(), _strip_value(value)))
    if not sections[0][1]:
        sections.pop(0)
    return sections


def verify_crc(raw: bytes) -> bool | None:
    """True/False if a checksum line is present, None if there is none."""
    data = raw[3:] if raw.startswith(b"\xef\xbb\xbf") else raw
    if not data.startswith(CRC_TAG.encode()):
        return None
    nl = data.find(b"\n")
    if nl < 0:
        return False
    try:
        want = int(data[len(CRC_TAG):nl].strip(), 16)
    except ValueError:
        return False
    return zlib.crc32(data[nl + 1:]) & 0xFFFFFFFF == want


def _quote(v: str) -> str:
    if v != v.strip() or any(c in v for c in ";#\"") or v == "":
        if '"' in v:
            raise IniError(f'value must not contain double quotes: {v!r}')
        return f'"{v}"'
    if "\n" in v or "\r" in v:
        raise IniError("value must be a single line")
    return v


def render(sections: list[tuple[str, list[tuple[str, str]]]], header: str = "") -> str:
    out = []
    if header:
        out.extend(f"; {line}".rstrip() for line in header.splitlines())
        out.append("")
    for name, items in sections:
        if any(c in name for c in "[]\n"):
            raise IniError(f"bad section name: {name!r}")
        if name:
            out.append(f"[{name}]")
        for k, v in items:
            out.append(f"{k} = {_quote(v)}")
        out.append("")
    return "\n".join(out)


def with_crc(body: str) -> bytes:
    data = body.encode("utf-8")
    crc = zlib.crc32(data) & 0xFFFFFFFF
    return f"{CRC_TAG}{crc:08x}\n".encode() + data


def read(path: str) -> tuple[list[tuple[str, list[tuple[str, str]]]], str]:
    """Read FILE, falling back to FILE.bak like the boot menu does.

    Returns (sections, source) where source is "file", "bak" or "missing".
    """
    for cand, src in ((path, "file"), (path + ".bak", "bak")):
        try:
            with open(cand, "rb") as f:
                raw = f.read()
        except FileNotFoundError:
            continue
        if verify_crc(raw) is False:
            continue
        try:
            return parse(raw.decode("utf-8")), src
        except (IniError, UnicodeDecodeError):
            continue
    if os.path.exists(path) or os.path.exists(path + ".bak"):
        raise IniError(f"{path}: damaged and no usable backup")
    return [], "missing"


def write_atomic(path: str, content: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(path):
        bak = path + ".bak"
        if os.path.exists(bak):
            os.remove(bak)
        os.replace(path, bak)
    os.replace(tmp, path)
    try:  # make the rename durable where the platform allows it
        fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def write(path: str, sections, header: str = "") -> None:
    write_atomic(path, with_crc(render(sections, header)))
