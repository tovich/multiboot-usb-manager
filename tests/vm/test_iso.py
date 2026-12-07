#!/usr/bin/env python3
"""Stage 3 tests: boot real ISO images from the USB drive in QEMU.

For each (ISO, firmware, data file system) a disk image is built with the
ISO in /ISO/<dir>/ and images.ini adding "console=ttyS0,115200", so the
booted system writes to the serial log. The image is started from the GRUB
command line with the same function the menu entry calls (mbusb_launch).

Success = the marker of the booted system on the serial console. For live
systems this is the systemd banner "Welcome to ...": it is printed only after
the initramfs found the ISO on the stick and switched to the root file system
from it, i.e. the whole "find the ISO again from Linux" chain worked.
Failure = a known "medium not found" message, a GRUB error screen, or timeout.

ISO files are expected in $ISO_DIR (default /root/mbusb-build/iso) and are
verified against the official SHA256 sums by the download script.

Systems that write nothing to the serial port (Windows, WinPE) are checked
on screenshots with tesseract OCR (SCREEN). Expected refusals (REFUSE) pass
when GRUB shows the given message.

Secure Boot (OVMF with Microsoft keys, Secure Boot on):
  uefi-sb    the project key and all distribution keys already in the MOK
             list (state after both MokManager steps of docs/SECURE-BOOT.md)
  uefi-sb0   only the project key: distribution kernels must be refused
             with the Secure Boot hint, Debian-signed ones must start
  uefi-sbx   uefi-sb plus the CA of older Windows boot managers in dbx:
             Windows images must be refused with the Secure Boot reason

Usage: test_iso.py [--only SUBSTRING] [--fw uefi|bios] [--fs exfat|ntfs]
                   [--combos uefi:exfat,bios:ntfs] [--fragment] [--space]
"""

from __future__ import annotations

import argparse
import functools
import json
import subprocess
import os
import re
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "manager"))

from qemu import VM  # noqa: E402
from mbusb_manager.core import inifile  # noqa: E402

print = functools.partial(print, flush=True)  # noqa: A001
OUT = os.environ.get("OUT", os.path.join(ROOT, "out"))
ISO_DIR = os.environ.get("ISO_DIR", "/root/mbusb-build/iso")
ANSI = re.compile(r"\x1b\[[0-9;?=]*[A-Za-z]|\x1b[()][A-Z0-9]|\r")

# name, iso file, folder, success markers, failure markers, timeout (s)
#
# Success markers are printed only by the booted system after its initramfs
# found the ISO on the stick (systemd banner, anaconda, installer dialogs).
EL_FAIL = ["Entering emergency mode", "emergency shell", "Could not boot",
           "dracut-initqueue: starting timeout scripts", "Kernel panic"]
LIVE_FAIL = ["Unable to find a medium", "(initramfs)", "Kernel panic"]
CASES = [
    ("ubuntu-server-24.04.3", "ubuntu-24.04.3-live-server-amd64.iso", "Linux",
     ["Welcome to Ubuntu"], ["Could not find the ISO"] + LIVE_FAIL, 1500),
    ("mint-22.3-xfce", "linuxmint-22.3-xfce-64bit.iso", "Linux",
     ["Welcome to Linux Mint"], ["Could not find the ISO"] + LIVE_FAIL, 1800),
    ("debian-live-13.8", "debian-live-13.8.0-amd64-standard.iso", "Linux",
     # The systemd banner may go to tty1 only; the login prompt on ttyS0
     # appears after live-boot switched to the squashfs root of the ISO.
     ["Welcome to Debian", "debian login:"], LIVE_FAIL, 1500),
    ("debian-netinst-13.8", "debian-13.8.0-amd64-netinst.iso", "Linux",
     ["No network interfaces", "Configure the network", "Detect network hardware",
      "network hardware"],
     ["No installation media", "Installation media not found",
      "Incorrect installation media detected", "MBUSB: the image could not",
      "Не удалось запустить образ"], 1500),
    ("systemrescue-13.03", "systemrescue-13.03-amd64.iso", "Rescue",
     ["Welcome to SystemRescue", "Welcome to Arch"],
     ["Failed to mount", "did not show up", "emergency shell", "Emergency"], 1500),
    ("arch-2026.12.01", "archlinux-2026.12.01-x86_64.iso", "Linux",
     ["Welcome to Arch Linux"],
     ["Failed to mount", "did not show up", "emergency shell", "Emergency"], 1500),
    ("clonezilla-3.3.5-3", "clonezilla-live-3.3.5-3-amd64.iso", "Rescue",
     # booted with "quiet loglevel=3": no systemd banner; the shell prompt
     # of the live user appears after the ISO was found and mounted.
     ["user@cl-3.3.5-3", "Welcome to Debian"], LIVE_FAIL, 1500),
    # Quiet boot into X: no systemd banner. live-boot reports the squashfs
    # from the ISO mounted and init-bottom finished = switching to the root.
    ("gparted-1.8.1-6", "gparted-live-1.8.1-6-amd64.iso", "Rescue",
     ["Running /scripts/init-bottom ... done", "Welcome to Debian"], LIVE_FAIL, 1500),
    ("alma-9.9-boot", "AlmaLinux-9.9-x86_64-boot.iso", "Linux",
     ["Starting installer"], EL_FAIL, 2400),
    ("centos-stream-9-boot", "CentOS-Stream-9-20261130.0-x86_64-boot.iso", "Linux",
     ["Starting installer"], EL_FAIL, 2400),
    ("fedora-server-44-netinst", "Fedora-Server-netinst-x86_64-44-1.7.iso", "Linux",
     ["Starting installer"], EL_FAIL, 2400),
    ("proxmox-ve-9.3-1", "proxmox-ve_9.3-1.iso", "Virtualization",
     ["Starting the installer GUI"],
     ["no device with valid ISO found", "unable to find", "Kernel panic",
      "unable to continue", "Initramfs unpacking failed", "No space left on device"], 1800),
    ("memtest86plus-9.00", "memtest.iso", "Diagnostics",
     ["Memtest86+ v"], [], 600),
    # Windows (M4): nothing on the serial port, checked on the screen (OCR).
    ("hirens-pe-x64", "HBCD_PE_x64.iso", "WinPE", [], [], 1500),
    ("winserver-2025-eval", "WinServer2025-eval-26100.1742-x64-en-us.iso",
     "Windows", [], [], 2400),
]

# Screen checks (tesseract OCR of a screenshot every 30 s) for systems that
# write nothing to the serial port: steps [(text on screen, keys to press)]
# done in order, then success when all final texts are on one screen.
# Windows setup: the edition list of "Select Image" is read from install.wim
# on the attached ISO, so it proves the helper (mbusb-pe.exe) worked.
SCREEN = {
    "hirens-pe-x64": ([], ["Hiren's BootCD"]),
    "winserver-2025-eval": ([("Language to install", ["alt-n"]),
                             ("Keyboard or input method", ["alt-n"]),
                             ("Repair my PC", ["tab", "spc", "alt-n"])],
                            ["Standard Evaluation", "Datacenter Evaluation"]),
}
SCREEN_FAIL = ["mbusb-pe.log", "Windows could not", "media driver your computer needs"]

# Expected refusals: the GRUB message is the correct result.
# Proxmox on BIOS: its installer takes the ISO only from the initrd
# (1.8 GB > the 896 MiB GRUB allows there), the hook stops the entry.
REFUSE = {("hirens-pe-x64", "bios"): "слишком велик для режима BIOS",
          ("proxmox-ve-9.3-1", "bios"): "предел около 850 МБ"}
# Refused in BIOS only when the ISO must be copied into RAM (M3r: fragmented
# file); attached from the drive (M3l) it starts.
REFUSE_UNLESS_DIRECT = {("proxmox-ve-9.3-1", "bios")}

# The ISO's own GRUB menu (method M1+): (text that shows the menu is up,
# keys to choose the entry). EL menus default to "Test this media", which
# checks the whole image: the first entry ("Install") is chosen instead.
MENUS = {
    "debian-live-13.8": ("Live system", ["home", "ret"]),
    "clonezilla-3.3.5-3": ("Clonezilla live", ["home", "ret"]),
    "gparted-1.8.1-6": ("GParted Live", ["home", "ret"]),
    "alma-9.9-boot": ("Install AlmaLinux", ["home", "ret"]),
    "centos-stream-9-boot": ("Install CentOS", ["home", "ret"]),
    "fedora-server-44-netinst": ("Install Fedora", ["home", "ret"]),
    # "Terminal UI, Serial Console" is the 4th entry when not automated.
    "proxmox-ve-9.3-1": ("Install Proxmox VE (Graphical)", ["home", "ret"]),
}

# Secure Boot: systems without signed boot files must be refused with the
# hint to switch Secure Boot off (no hang, no start).
SB_UNSIGNED = ("systemrescue-13.03", "arch-2026.12.01", "memtest86plus-9.00")
for _n in SB_UNSIGNED:
    for _fw in ("uefi-sb", "uefi-sb0"):
        REFUSE[(_n, _fw)] = "отключите Secure Boot"
# Only the project key enrolled: kernels signed by Canonical, Red Hat,
# AlmaLinux, Proxmox CAs are refused with the hint to trust their keys.
for _n in ("ubuntu-server-24.04.3", "mint-22.3-xfce", "alma-9.9-boot",
           "centos-stream-9-boot", "fedora-server-44-netinst", "proxmox-ve-9.3-1"):
    REFUSE[(_n, "uefi-sb0")] = "доверять ключам дистрибутивов"

# uefi-sbx: like uefi-sb, plus "Microsoft Windows Production PCA 2011" (the
# CA of Windows boot managers before 2024) in dbx, as on a PC after
# Microsoft's revocation step: the firmware refuses the boot manager of the
# image; the menu must say so (wimboot passes the LoadImage status).
REFUSE[("winserver-2025-eval", "uefi-sbx")] = "запретила загрузчик Windows из образа"

SB_DIR = os.path.join(ROOT, "boot", "secureboot")
SB_CERTS = {"uefi-sb": [os.path.join(SB_DIR, "mbusb-sb.cer")] + sorted(
                os.path.join(SB_DIR, "distro", f)
                for f in os.listdir(os.path.join(SB_DIR, "distro"))),
            "uefi-sb0": [os.path.join(SB_DIR, "mbusb-sb.cer")]}
SB_CERTS["uefi-sbx"] = SB_CERTS["uefi-sb"]


def windows_pca2011(iso: str, work: str) -> str:
    """The CA certificate of the image's Windows boot manager (PEM),
    extracted with grub-fstest (UDF) and pe-listsigs (virt-firmware)."""
    fstest = os.path.join(os.environ.get("OUT", os.path.join(ROOT, "out")),
                          "work", "build-pc", "grub-fstest")
    efi = os.path.join(work, "bootx64.efi")
    subprocess.run([fstest, iso, "cp", "(loop0)/efi/boot/bootx64.efi", efi], check=True)
    tool = os.path.join(os.path.dirname(sys.executable), "pe-listsigs")
    subprocess.run([tool, "-x", efi], check=True, cwd=work, stdout=subprocess.DEVNULL)
    pem = os.path.join(work, "MicrosoftWindowsProductionPCA2011.pem")
    if not os.path.exists(pem):
        raise RuntimeError("the boot manager is not signed by Windows Production PCA 2011")
    return pem

MENU_WAIT = 120

# VM memory (MiB) when the default 3072 is not enough (ISO kept in RAM).
# Images that must be attached straight from the drive (no copy into RAM)
# when the ISO is in one piece on exFAT/NTFS: the marker the helper prints.
# A fragmented ISO (--fragment) must fall back to the copy into RAM.
DIRECT = {"debian-netinst-13.8": "MBUSB: the image is mounted on /cdrom from /dev/loop",
          "proxmox-ve-9.3-1": "MBUSB: the installer reads the image from the drive"}
RAM_MARK = {"debian-netinst-13.8": "MBUSB: installation media mounted on /cdrom",
            "proxmox-ve-9.3-1": "found proxmox ISO image inside initrd image"}

MEMORY = {"proxmox-ve-9.3-1": 6144, "debian-netinst-13.8": 3072,
          "hirens-pe-x64": 4096, "winserver-2025-eval": 4096}


def clean(t: str) -> str:
    return ANSI.sub("", t)


def ocr(png: str) -> str:
    import subprocess
    from PIL import Image
    # Upscaled grayscale reads small UI fonts (1024x768) much better.
    big = png[:-4] + "-x2.png"
    im = Image.open(png).convert("L")
    im.resize((im.width * 2, im.height * 2), Image.LANCZOS).save(big)
    # Automatic layout finds nothing on a mostly dark screen with one
    # window; "--psm 6" (one text block) reads it. Both are used.
    out = ""
    for psm in ("3", "6"):
        r = subprocess.run(["tesseract", big, "-", "--psm", psm],
                           capture_output=True, text=True)
        out += " " + r.stdout
    os.remove(big)
    return " ".join(out.split())


# Cases without "console=ttyS0" (wimboot refuses unknown parameters;
# Windows does not write to the serial port).
NO_CONSOLE = {"hirens-pe-x64", "winserver-2025-eval"}

# Extra kernel parameters per case (written into images.ini "params").
EXTRA = {
    # The installer asks language and keyboard before it looks for media.
    "debian-netinst-13.8": "debian-installer/locale=en_US.UTF-8 "
                           "keyboard-configuration/xkb-keymap=us",
}


FRAG_CHUNK = 8 << 20


def write_fragmented(mount: str, iso: str, rel: str) -> None:
    """Copy ISO so that it ends up in many pieces on the partition.

    Chunks of the ISO and of filler files are written alternately, each
    flushed to disk before the next one, so the allocator places them one
    after another; the fillers are deleted at the end, leaving holes.
    """
    dst = os.path.join(mount, rel.lstrip("/"))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    fillers = []
    with open(iso, "rb") as src, open(dst, "wb") as out:
        i = 0
        while True:
            buf = src.read(FRAG_CHUNK)
            if not buf:
                break
            out.write(buf)
            out.flush()
            os.fsync(out.fileno())
            if i % 4 == 0:  # a hole after every 4th chunk: ~1 extent per 32 MiB
                fp = os.path.join(mount, f"filler-{i:05d}.bin")
                with open(fp, "wb") as f:
                    f.write(b"\xa5" * (1 << 20))
                    f.flush()
                    os.fsync(f.fileno())
                fillers.append(fp)
            i += 1
    for fp in fillers:
        os.remove(fp)


def build_disk(path: str, iso: str, folder: str, fs: str, extra: str = "",
               fragment: bool = False, space: bool = False,
               console: str | None = "console=ttyS0,115200") -> str:
    from mbusb_manager.platform.linux import disk as D
    size = os.path.getsize(iso) + (400 << 20)
    size = (size + (1 << 20) - 1) // (1 << 20) * (1 << 20)
    stage = path + ".cfg"
    os.makedirs(os.path.join(stage, "multiboot", "config"), exist_ok=True)
    rel = f"/ISO/{folder}/{os.path.basename(iso)}"
    if space:
        rel = f"/ISO/{folder}/My images/{os.path.basename(iso).replace('-', ' ', 1)}"
    inifile.write(os.path.join(stage, "multiboot", "config", "images.ini"),
                  [(rel, [("params", extra.strip())])] if console is None else
                  [(rel, [("params", (console + " " + extra).strip())])])
    with open(os.path.join(stage, "multiboot", "config", "settings.ini"), "w") as f:
        f.write("[menu]\ntimeout = 0\n[debug]\nserial = yes\n")
    if not fragment:
        D.create_image(path, size, "mbr", fs, os.path.join(OUT, "payload"),
                       [(stage, "/"), (iso, rel)])
        return rel
    size += 256 << 20
    D.create_image(path, size, "mbr", fs, os.path.join(OUT, "payload"),
                   [(stage, "/")])
    with D.image_partition(path, "data") as m:
        write_fragmented(m, iso, rel)
    return rel


def run(case, fw: str, fs: str, fragment: bool = False, space: bool = False,
        prebuilt: tuple[str, str] | None = None, tag: str | None = None) -> dict:
    """Boot CASE. PREBUILT = (disk image, path of the ISO on it): use a disk
    made elsewhere (by the GUI, by the Windows tool) instead of building one;
    it is not deleted afterwards."""
    name, isofile, folder, ok_marks, bad_marks, timeout = case
    tag = tag or (f"{name}-{fw}-{fs}" + ("-frag" if fragment else "") + ("-space" if space else ""))
    work = os.path.join(OUT, "iso-runs", tag)
    os.makedirs(work, exist_ok=True)
    disk = prebuilt[0] if prebuilt else os.path.join(work, "disk.img")
    print(f"== {tag}")
    res = {"name": tag, "passed": False, "detail": ""}
    t0 = time.time()
    try:
        if prebuilt:
            rel = prebuilt[1]
        else:
            rel = build_disk(disk, os.path.join(ISO_DIR, isofile), folder, fs,
                             EXTRA.get(name, ""), fragment, space,
                             None if name in NO_CONSOLE else "console=ttyS0,115200")
        vm = VM(disk, work, "uefi-sb" if fw in SB_CERTS else fw, "xhci",
                memory=MEMORY.get(name, 3072), name="vm",
                vga="virtio" if name in SCREEN else None)
        vm.mok_certs = tuple(SB_CERTS.get(fw, ()))
        if fw == "uefi-sbx":
            vm.dbx_certs = (windows_pca2011(os.path.join(ISO_DIR, isofile), work),)
        with vm:
            vm.wait_serial("GNU GRUB  version", timeout=300)
            time.sleep(3)
            vm.keys("c")
            time.sleep(1)
            start = len(vm.serial_text())
            vm.type_text(f"mbusb_launch '{rel}'")
            vm.keys("ret")
            end = time.time() + timeout
            verdict = None
            menu = MENUS.get(name)
            refuse = REFUSE.get((name, fw))
            steps, final = SCREEN.get(name, ([], None))
            steps = list(steps)
            seen = ""
            pressed = 0.0
            launched = last_shot = time.time()
            while time.time() < end and verdict is None:
                time.sleep(5)
                t = clean(vm.serial_text()[start:])
                # A native menu drawn only on gfxterm (Debian Live) never
                # reaches the serial port and has no timeout: after
                # MENU_WAIT seconds the keys are sent anyway.
                if menu and (menu[0] in t or time.time() - launched > MENU_WAIT):
                    time.sleep(2)
                    vm.keys(*menu[1])
                    menu = None
                    continue
                if refuse and (name, fw) in REFUSE_UNLESS_DIRECT and DIRECT[name] in t:
                    # M3l: the ISO is not in the initrd, so BIOS boots it too
                    refuse = None
                if refuse:
                    if refuse in " ".join(t.split()):
                        # The message must stay until Enter (no menu
                        # redraw over it); after Enter nothing may be
                        # started: no kernel, no wimboot.
                        time.sleep(15)
                        if "GNU GRUB" in clean(vm.serial_text()[start:])[len(t):]:
                            verdict = False
                            t += "\n[test] the refusal was wiped by a menu redraw"
                            continue
                        vm.screenshot("refusal")
                        vm.keys("ret")
                        time.sleep(30)
                        after = clean(vm.serial_text()[start:])[len(t):]
                        started = [m for m in ("Linux version", "Kernel panic",
                                               "wimboot v", "Memtest86+ v") if m in after]
                        verdict = not started
                        t += (f"\n[test] expected refusal: {refuse}" if verdict else
                              f"\n[test] refusal shown, but then started: {started}")
                    elif time.time() - launched > 240:
                        verdict = False
                    continue
                if final and time.time() - last_shot > 30:
                    last_shot = time.time()
                    seen = ocr(vm.screenshot("ocr"))
                    # Advance past steps whose next screen is already up;
                    # press the keys of the current one (again, if the
                    # screen did not change since the last check).
                    while len(steps) > 1 and steps[1][0] in seen:
                        steps.pop(0)
                        pressed = 0.0
                    if (steps and steps[0][0] in seen
                            and time.time() - pressed > 90):
                        vm.keys(*steps[0][1])
                        pressed = time.time()
                    elif steps and all(m in seen for m in final):
                        steps = []
                    if not steps and all(m in seen for m in final):
                        verdict = True
                    elif any(m in seen for m in SCREEN_FAIL):
                        verdict = False
                    if verdict is not None:
                        t += f"\n[screen] {seen}"
                if any(m in t for m in ok_marks):
                    verdict = True
                elif any(m in t for m in bad_marks) or "Не удалось запустить образ" in t:
                    verdict = False
                if vm.proc.poll() is not None:
                    verdict = False
            vm.screenshot("end")
            t = clean(vm.serial_text()[start:]) + (f"\n[screen] {seen}" if final else "")
            res["passed"] = bool(verdict)
            m = re.search(r"mbusb-iso[^(\n]*\((\d+) extent", t)
            res["extents"] = int(m.group(1)) if m else None
            if verdict and not refuse and name in DIRECT and fs in ("exfat", "ntfs"):
                direct = DIRECT[name] in t
                res["direct"] = direct
                # the menu says why it copies into RAM: "... кусками: N"
                pieces = re.search(r"кусками: (\d+)", t)
                if pieces:
                    res["extents"] = int(pieces.group(1))
                if fragment and (direct or RAM_MARK[name] not in t or not pieces):
                    res["passed"] = verdict = False
                    t += "\n[test] a fragmented image must be copied into RAM (M3r)"
                elif not fragment and pieces and (direct or RAM_MARK[name] not in t):
                    res["passed"] = verdict = False
                    t += "\n[test] the menu reported pieces but did not copy into RAM"
                elif not fragment and not pieces and not direct:
                    res["passed"] = verdict = False
                    t += "\n[test] the image was expected to be attached from the drive (M3l)"
            elif fragment and verdict and (not m or int(m.group(1)) < 10):
                res["passed"] = False
                verdict = False
                t += "\n[test] the image was expected in >= 10 pieces (M3)"
            res["detail"] = ("timeout" if verdict is None else "") + "\n" + t[-1500:]
    except Exception as e:  # noqa: BLE001
        res["detail"] = f"{e}\n{traceback.format_exc()}"
    res["seconds"] = int(time.time() - t0)
    for f in () if prebuilt else (disk,):
        if os.path.exists(f):
            os.remove(f)
    print(f"   {'PASS' if res['passed'] else 'FAIL'} ({res['seconds']} s)")
    if not res["passed"]:
        print("   " + res["detail"][-800:].replace("\n", "\n   "))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--fw", action="append")
    ap.add_argument("--fs", action="append")
    ap.add_argument("--fragment", action="store_true",
                    help="copy the ISO in many pieces (checks M3 extent maps)")
    ap.add_argument("--space", action="store_true",
                    help="put the ISO under a path with spaces")
    ap.add_argument("--combos", default="uefi:exfat,bios:ntfs",
                    help="firmware:fs pairs to run")
    a = ap.parse_args()
    combos = [tuple(c.split(":")) for c in a.combos.split(",")]
    results = []
    for case in CASES:
        if a.only and a.only not in case[0]:
            continue
        for fw, fs in combos:
            if (a.fw and fw not in a.fw) or (a.fs and fs not in a.fs):
                continue
            results.append(run(case, fw, fs, a.fragment, a.space))
    os.makedirs(os.path.join(OUT, "iso-runs"), exist_ok=True)
    with open(os.path.join(OUT, "iso-runs", "summary.json"), "w") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    print()
    for r in results:
        ext = f"  extents={r['extents']}" if r.get("extents") else ""
        if "direct" in r:
            ext += "  from-drive" if r["direct"] else "  in-RAM"
        print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['name']:44} {r['seconds']} s{ext}")
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
