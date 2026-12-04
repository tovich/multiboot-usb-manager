"""Minimal QEMU driver for boot tests: start a VM with the test disk on a USB
controller, read the serial console, send keys and take screenshots through
the QEMU monitor.

Firmware: OVMF (UEFI x64) from Debian package "ovmf", SeaBIOS (BIOS) built
into qemu-system-x86. USB: qemu-xhci (USB 3) or usb-ehci (USB 2).
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time

from PIL import Image

OVMF_CODE = "/usr/share/OVMF/OVMF_CODE_4M.fd"
OVMF_VARS = "/usr/share/OVMF/OVMF_VARS_4M.fd"


class VM:
    def __init__(self, disk: str, workdir: str, firmware: str = "uefi",
                 usb: str = "xhci", memory: int = 2048, name: str = "vm",
                 vga: str | None = None):
        self.disk, self.workdir, self.firmware, self.usb = disk, workdir, firmware, usb
        self.memory, self.name = memory, name
        # Windows' basic display driver on "std" VGA gives garbled
        # screendumps; "virtio" shows the real picture.
        self.vga = vga or os.environ.get("MBUSB_VGA", "std")
        os.makedirs(workdir, exist_ok=True)
        self.serial = os.path.join(workdir, f"{name}.serial.log")
        self.monsock = os.path.join(workdir, f"{name}.mon")
        self.proc: subprocess.Popen | None = None
        self.shots = 0

    def cmdline(self) -> list[str]:
        accel = "kvm" if os.path.exists("/dev/kvm") else "tcg"
        cmd = ["qemu-system-x86_64", "-machine", "q35", "-accel", accel,
               # Real CPU features: Windows 11 24H2 / Server 2025 need
               # POPCNT and SSE4.2, which the default "qemu64" model lacks.
               "-cpu", os.environ.get("MBUSB_CPU", "host" if accel == "kvm" else "max"),
               "-m", str(self.memory), "-smp", "2",
               "-display", "none", "-vga", self.vga, "-nic", "none",
               "-serial", f"file:{self.serial}",
               "-monitor", f"unix:{self.monsock},server,nowait"]
        if self.firmware == "uefi":
            vars_copy = os.path.join(self.workdir, f"{self.name}.vars.fd")
            shutil.copyfile(OVMF_VARS, vars_copy)
            cmd += ["-drive", f"if=pflash,format=raw,readonly=on,file={OVMF_CODE}",
                    "-drive", f"if=pflash,format=raw,file={vars_copy}"]
        if self.usb == "xhci":
            cmd += ["-device", "qemu-xhci,id=usbc"]
            bus = "usbc.0"
        else:
            cmd += ["-device", "usb-ehci,id=usbc"]
            bus = "usbc.0"
        cmd += ["-drive", f"if=none,id=stick,format=raw,file={self.disk}",
                "-device", f"usb-storage,bus={bus},drive=stick,bootindex=1"]
        return cmd

    def start(self) -> None:
        for f in (self.serial, self.monsock):
            if os.path.exists(f):
                os.remove(f)
        self.proc = subprocess.Popen(self.cmdline(), stdout=subprocess.DEVNULL,
                                     stderr=open(os.path.join(self.workdir, f"{self.name}.qemu.log"), "w"))
        for _ in range(100):
            if os.path.exists(self.monsock):
                return
            time.sleep(0.1)
        raise RuntimeError("QEMU monitor socket did not appear")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.monitor("quit")
            except OSError:
                pass
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    def monitor(self, command: str) -> str:
        s = socket.socket(socket.AF_UNIX)
        s.connect(self.monsock)
        s.settimeout(5)
        try:
            time.sleep(0.05)
            s.recv(4096)  # banner
            s.sendall(command.encode() + b"\n")
            time.sleep(0.3)
            try:
                return s.recv(65536).decode(errors="replace")
            except socket.timeout:
                return ""
        finally:
            s.close()

    def serial_text(self) -> str:
        try:
            with open(self.serial, "rb") as f:
                return f.read().decode("utf-8", errors="replace")
        except FileNotFoundError:
            return ""

    def wait_serial(self, needle: str, timeout: float = 240, start: int = 0) -> int:
        end = time.time() + timeout
        while time.time() < end:
            t = self.serial_text()
            i = t.find(needle, start)
            if i >= 0:
                return i
            if self.proc and self.proc.poll() is not None:
                raise RuntimeError(f"QEMU exited while waiting for {needle!r}")
            time.sleep(1)
        raise TimeoutError(f"{needle!r} not seen on serial within {timeout}s")

    def keys(self, *names: str, delay: float = 0.4) -> None:
        for k in names:
            self.monitor(f"sendkey {k}")
            time.sleep(delay)

    def type_text(self, text: str) -> None:
        m = {" ": "spc", "-": "minus", ".": "dot", "_": "shift-minus", "/": "slash",
             "$": "shift-4", "=": "equal", "(": "shift-9", ")": "shift-0",
             ":": "shift-semicolon", ";": "semicolon", "'": "apostrophe",
             '"': "shift-apostrophe", ",": "comma", "[": "bracket_left",
             "]": "bracket_right", "{": "shift-bracket_left",
             "}": "shift-bracket_right", "|": "shift-backslash", "\\": "backslash",
             "*": "shift-8", "!": "shift-1", "<": "shift-comma", ">": "shift-dot"}
        for ch in text:
            if ch.isupper():
                self.keys(f"shift-{ch.lower()}", delay=0.15)
            else:
                self.keys(m.get(ch, ch), delay=0.15)

    def screenshot(self, label: str) -> str:
        self.shots += 1
        ppm = os.path.join(self.workdir, f"{self.name}-{self.shots:02d}-{label}.ppm")
        png = ppm[:-4] + ".png"
        self.monitor(f"screendump {ppm}")
        for _ in range(50):
            if os.path.exists(ppm) and os.path.getsize(ppm) > 0:
                break
            time.sleep(0.1)
        time.sleep(0.3)
        Image.open(ppm).save(png)
        os.remove(ppm)
        return png
