#!/usr/bin/env python3
"""Stage 2 boot tests: the menu on real firmware (OVMF / SeaBIOS) in QEMU.

For every configuration (firmware × partition scheme × data file system ×
USB controller) a test image is built from out/payload + fixtures and booted.
Checks go through the serial console (settings.ini [debug] serial = yes):

  boot      the menu appears on the serial console
  scan      $mbusb_count == 13: the fixtures minus hidden/excluded files
  menu      generated menu has every expected entry, priority first, quoting
            of ' and Unicode intact, nothing from excluded folders
  sysinfo   F5 screen shows the boot mode
  search    F3 + "deb" gives exactly one result; Enter on it reaches the
            error screen of an unsupported image (no hang, no reboot)
  errors    unknown image type, not-an-ISO file, missing profile → clear text
  profile   a profile from MBUSB:\\multiboot\\profiles.d is loaded and called
  remember  the last started image is written to grubenv on the ESP
  timer     after reboot the remembered image starts by itself
  damage    images.ini damaged (with/without .bak), data partition unreadable

Usage: test_menu.py [--quick] [--only NAME] [--keep]
Screenshots and serial logs: $OUT/test-runs/<config>/
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import subprocess
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "manager"))

from qemu import VM  # noqa: E402

print = functools.partial(print, flush=True)  # noqa: A001 - progress in logs

OUT = os.environ.get("OUT", os.path.join(ROOT, "out"))
ANSI = re.compile(r"\x1b\[[0-9;?=]*[A-Za-z]")

EXPECTED_TITLES = [
    "Ubuntu 24.04.1 LTS Desktop   ·   Linux",
    "Win11_24H2_Russian_x64   ·   Windows",
    "systemrescue-11.03-amd64   ·   Антивирусы и Rescue",
    "mt86plus_7.20_64   ·   Диагностика",
    "proxmox-ve_8.3-1   ·   Виртуализация",
    "HBCD_PE_x64   ·   Windows PE",
    "Мой образ (тест)   ·   Другие",
    "debian-12.8.0-amd64-netinst   ·   Linux",
    "it'\\''s-a-quote   ·   Другие",
    "profile-test   ·   Другие",
    "unknown-tool   ·   Антивирусы и Rescue",
    "broken   ·   Другие   ·   1 МиБ",
    "USB image (.img)   ·   Диагностика",
]

CONFIGS = [
    # name, firmware, scheme, fs, usb, full scenario
    ("uefi-mbr-exfat-xhci", "uefi", "mbr", "exfat", "xhci", True),
    ("bios-mbr-exfat-xhci", "bios", "mbr", "exfat", "xhci", True),
    ("uefi-gpt-ntfs-xhci", "uefi", "gpt", "ntfs", "xhci", True),
    ("bios-gpt-ntfs-xhci", "bios", "gpt", "ntfs", "xhci", True),
    ("uefi-gpt-exfat-xhci", "uefi", "gpt", "exfat", "xhci", False),
    ("bios-gpt-exfat-xhci", "bios", "gpt", "exfat", "xhci", False),
    ("uefi-mbr-ntfs-xhci", "uefi", "mbr", "ntfs", "xhci", False),
    ("bios-mbr-ntfs-xhci", "bios", "mbr", "ntfs", "xhci", False),
    ("uefi-mbr-fat32-xhci", "uefi", "mbr", "fat32", "xhci", False),
    ("bios-mbr-fat32-xhci", "bios", "mbr", "fat32", "xhci", False),
    ("uefi-mbr-exfat-ehci", "uefi", "mbr", "exfat", "ehci", False),
    ("bios-mbr-exfat-ehci", "bios", "mbr", "exfat", "ehci", False),
]


class Check:
    def __init__(self):
        self.results: list[tuple[str, bool, str]] = []

    def __call__(self, name: str, ok: bool, detail: str = ""):
        self.results.append((name, bool(ok), detail))
        print(f"    [{'PASS' if ok else 'FAIL'}] {name}{(': ' + detail) if detail and not ok else ''}")
        return ok


def clean(text: str) -> str:
    return ANSI.sub("", text)


def console(vm: VM, command: str, wait: float = 2.0) -> str:
    """Run a GRUB command on the command line; return new serial output."""
    start = len(vm.serial_text())
    vm.type_text(command)
    vm.keys("ret")
    time.sleep(wait)
    return clean(vm.serial_text()[start:])


def read_grubenv(image: str) -> str:
    from mbusb_manager.platform.linux import disk as D
    with D.image_partition(image, "esp") as m:
        with open(os.path.join(m, "boot", "grub", "grubenv"), encoding="utf-8") as f:
            return f.read()


def run_config(cfg, args) -> dict:
    name, fw, scheme, fs, usb, full = cfg
    work = os.path.join(OUT, "test-runs", name)
    os.makedirs(work, exist_ok=True)
    image = os.path.join(work, "disk.img")
    subprocess.run([os.path.join(HERE, "build-image.sh"), image, scheme, fs, "512M"],
                   check=True, stdout=subprocess.DEVNULL,
                   env=dict(os.environ, OUT=OUT))
    chk = Check()
    print(f"== {name}")
    t0 = time.time()
    vm = VM(image, work, fw, usb, name="vm")
    with vm:
        try:
            vm.wait_serial("GNU GRUB  version", timeout=300)
            chk("boot: menu shown", True)
            chk("boot: time", True, f"{time.time() - t0:.0f}s")
            time.sleep(3)
            vm.screenshot("menu")

            # --- command line checks ---
            vm.keys("c")
            time.sleep(1)
            out = console(vm, "echo COUNT=[$mbusb_count] DATA=[$mbusb_data_ok/$mbusb_data_fs] "
                              "IMG=[$mbusb_images_status] SET=[$mbusb_settings_status] "
                              "PLAT=[$mbusb_sys_platform] PROF=[$mbusb_profiles]")
            chk("scan: 13 images", "COUNT=[13]" in out, out.strip()[-300:])
            expect_fs = {"exfat": "exfat", "ntfs": "ntfs", "fat32": "fat"}[fs]
            chk("data partition readable", f"DATA=[yes/{expect_fs}]" in out, out.strip()[-200:])
            chk("images.ini CRC ok", "IMG=[ok]" in out)
            chk("settings.ini ok", "SET=[ok]" in out)
            plat = "UEFI x64" if fw == "uefi" else "BIOS"
            chk("platform detected", f"PLAT=[{plat}]" in out)
            chk("user profile loaded", "selftest" in out)

            out = console(vm, "cat (proc)/mbusb_menu.cfg", wait=4)
            missing = [t for t in EXPECTED_TITLES if t not in out]
            chk("menu: all expected entries", not missing, f"missing {missing}")
            chk("menu: excluded folders skipped", "must-not-appear" not in out)
            chk("menu: hidden by images.ini", "hidden-by-config" not in out)
            first = re.search(r"menuentry '([^']*)", out)
            chk("menu: priority=10 entry first",
                first is not None and first.group(1).startswith("Ubuntu 24.04.1 LTS Desktop"),
                first.group(1) if first else "no entry")
            vm.screenshot("console")

            if full:
                # errors via the same function the menu entries call
                out = console(vm, "mbusb_launch '/ISO/Other/profile-test.iso'", wait=3)
                chk("profile: user profile dispatched", "MBUSB-SELFTEST-PROFILE-CALLED" in out)
                chk("profile: failure reason shown", "selftest profile: no boot method" in out)
                vm.screenshot("profile-error")
                vm.keys("ret")
                time.sleep(1)
                out = console(vm, "mbusb_launch '/Tools/unknown-tool.iso'", wait=3)
                chk("errors: missing profile reported", "no-such-profile" in out
                    and "не существует" in out)
                vm.keys("ret")
                time.sleep(1)
                out = console(vm, "mbusb_launch '/ISO/nope.iso'", wait=3)
                chk("errors: missing file reported", "не существует или не читается" in out)
                vm.keys("ret")
                time.sleep(1)
                out = console(vm, "mbusb_launch '/ISO/Linux/ubuntu-24.04.1-desktop-amd64.iso'", wait=3)
                chk("errors: unsupported type reported (stage 2: no OS profiles yet)",
                    "пока не поддерживается" in out and "Ubuntu 24.04.1 LTS amd64" in out)
                vm.screenshot("unsupported")
                vm.keys("ret")
                time.sleep(1)
                vm.keys("esc")
                time.sleep(2)

                # sysinfo screen
                start = len(vm.serial_text())
                vm.keys("f5")
                time.sleep(3)
                out = clean(vm.serial_text()[start:])
                chk("sysinfo: F5 screen", plat in out and "13" in out)
                vm.screenshot("sysinfo")
                vm.keys("ret")
                time.sleep(2)

                # search from the menu, launch from results
                vm.keys("f3")
                time.sleep(2)
                start = len(vm.serial_text())
                vm.type_text("deb")
                vm.keys("ret")
                time.sleep(4)
                out = clean(vm.serial_text()[start:])
                chk("search: one result for 'deb'", "«deb» — 1" in out, out[-300:])
                vm.screenshot("search")
                start = len(vm.serial_text())
                vm.keys("down", "ret")
                time.sleep(4)
                out = clean(vm.serial_text()[start:])
                chk("search: Enter on a result reaches the launcher",
                    "debian-12.8.0-amd64-netinst.iso" in out and "пока не поддерживается" in out)
                vm.screenshot("search-launch")
                vm.keys("ret")
                time.sleep(2)

                # F4 timer toggle is stored
                vm.keys("esc")
                time.sleep(2)
                start = len(vm.serial_text())
                vm.keys("f4")
                time.sleep(4)
                vm.keys("end")  # service entries are below the visible part
                time.sleep(2)
                chk("timer: F4 entry localised", "включён (10 с)" in clean(vm.serial_text()[start:]))
                vm.screenshot("timer-on")

                # reboot: timer is on (grubenv), the last image is the default
                # and starts by itself after 10 s (fixtures: timeout = 0 -> 10)
                start = len(vm.serial_text())
                vm.monitor("system_reset")
                vm.wait_serial("GNU GRUB  version", timeout=300, start=start)
                time.sleep(3)
                vm.screenshot("countdown")
                vm.wait_serial("debian-12.8.0-amd64-netinst.iso", timeout=60,
                               start=len(vm.serial_text()))
                time.sleep(2)
                out = clean(vm.serial_text()[start:])
                chk("timer: last image started automatically",
                    "пока не поддерживается" in out and "/deep/a/b/c/d/debian" in out)
                vm.screenshot("autostart")
        except Exception as e:  # noqa: BLE001
            chk("unexpected error", False, f"{e}\n{traceback.format_exc()}")
            try:
                vm.screenshot("failure")
            except Exception:  # noqa: BLE001
                pass
    if full:
        env = read_grubenv(image)
        chk("remember: last image saved in grubenv",
            "mbusb_last=/deep/a/b/c/d/debian-12.8.0-amd64-netinst.iso" in env,
            env.replace("#", "")[:200])
        chk("timer: F4 state saved in grubenv", "mbusb_timer=on" in env)
    if not args.keep:
        os.remove(image)
    return {"name": name, "results": chk.results,
            "passed": all(ok for _, ok, _ in chk.results)}


def run_damage(kind: str) -> dict:
    """Damaged configuration / unreadable data partition must not break the menu."""
    from mbusb_manager.platform.linux import disk as D
    name = f"damage-{kind}"
    work = os.path.join(OUT, "test-runs", name)
    os.makedirs(work, exist_ok=True)
    image = os.path.join(work, "disk.img")
    subprocess.run([os.path.join(HERE, "build-image.sh"), image, "mbr", "exfat", "512M"],
                   check=True, stdout=subprocess.DEVNULL, env=dict(os.environ, OUT=OUT))
    if kind == "nodata":
        with open(image, "r+b") as f:  # wipe the exFAT boot region of partition 1
            f.seek(2048 * 512)
            f.write(b"\0" * (1 << 20))
    else:
        with D.image_partition(image, "data") as m:
            ini = os.path.join(m, "multiboot", "config", "images.ini")
            good = open(ini, "rb").read()
            if kind == "bak":
                open(ini + ".bak", "wb").write(good)
            bad = bytearray(good)
            bad[-10] ^= 0x01
            open(ini, "wb").write(bad)
    chk = Check()
    print(f"== {name}")
    vm = VM(image, work, "uefi", "xhci", name="vm")
    with vm:
        try:
            if kind == "nodata":
                # settings.ini is on the unreadable partition: no serial console.
                time.sleep(90)
                png = vm.screenshot("nodata")
                chk("nodata: VM still running (no crash/reboot loop)", vm.proc.poll() is None, png)
                vm.keys("ret")
                time.sleep(3)
                vm.screenshot("nodata-help")
            else:
                vm.wait_serial("GNU GRUB  version", timeout=300)
                time.sleep(3)
                first = clean(vm.serial_text())
                vm.screenshot("menu")
                vm.keys("c")
                time.sleep(1)
                out = console(vm, "echo IMG=[$mbusb_images_status] COUNT=[$mbusb_count]")
                if kind == "bak":
                    chk("bak: backup used", "IMG=[bak]" in out, out[-200:])
                    chk("bak: warning entry shown", "используется резервная копия" in first)
                    chk("bak: hidden image still hidden (settings from backup)", "COUNT=[13]" in out)
                else:
                    chk("nobak: damage detected", "IMG=[bad_crc]" in out, out[-200:])
                    chk("nobak: warning entry shown", "только автоматическое определение" in first)
                    chk("nobak: automatic detection only (hidden image visible)", "COUNT=[14]" in out)
        except Exception as e:  # noqa: BLE001
            chk("unexpected error", False, f"{e}\n{traceback.format_exc()}")
    os.remove(image)
    return {"name": name, "results": chk.results,
            "passed": all(ok for _, ok, _ in chk.results)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="only the full-scenario configs")
    ap.add_argument("--only")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--damage-only", action="store_true")
    args = ap.parse_args()
    cfgs = [c for c in CONFIGS if (not args.quick or c[5]) and (not args.only or c[0] == args.only)]
    if args.damage_only:
        cfgs = []
    summary = [run_config(c, args) for c in cfgs]
    if not args.only:
        summary += [run_damage(k) for k in ("bak", "nobak", "nodata")]
    path = os.path.join(OUT, "test-runs", "summary.json")
    with open(path, "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    print()
    for s in summary:
        n = len(s["results"])
        ok = sum(1 for _, r, _ in s["results"] if r)
        print(f"{'PASS' if s['passed'] else 'FAIL'}  {s['name']:24} {ok}/{n}")
    return 0 if all(s["passed"] for s in summary) else 1


if __name__ == "__main__":
    sys.exit(main())
