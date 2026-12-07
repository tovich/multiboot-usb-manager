"""Minimal QEMU driver for boot tests: start a VM with the test disk on a USB
controller, read the serial console, send keys and take screenshots through
the QEMU monitor.

Firmware: OVMF (UEFI x64) from Debian package "ovmf", SeaBIOS (BIOS) built
into qemu-system-x86. USB: qemu-xhci (USB 3) or usb-ehci (USB 2).
"""

from __future__ import annotations

import os
import sys
import shutil
import socket
import subprocess
import time

from PIL import Image

OVMF_CODE = "/usr/share/OVMF/OVMF_CODE_4M.fd"
OVMF_VARS = "/usr/share/OVMF/OVMF_VARS_4M.fd"
# firmware="uefi-sb": Secure Boot on, Microsoft keys in db/KEK (like a
# typical PC). Needs SMM, so the machine gets smm=on.
OVMF_CODE_SB = "/usr/share/OVMF/OVMF_CODE_4M.secboot.fd"
OVMF_VARS_SB = "/usr/share/OVMF/OVMF_VARS_4M.ms.fd"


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

    fw_resolution: tuple[int, int] | None = None
    # Certificates (DER/PEM files) put into shim's MokList before the start,
    # as if enrolled in MokManager earlier.
    mok_certs: tuple[str, ...] = ()
    # Keep the UEFI variables of the previous start (MokNew written by GRUB,
    # MokList after enrollment) instead of a fresh copy.
    keep_vars: bool = False
    # Certificates (PEM/DER) put into the firmware's revocation list dbx.
    dbx_certs: tuple[str, ...] = ()

    def _virt_fw_vars(self, vars_fd: str, *args: str) -> None:
        tool = shutil.which("virt-fw-vars") or os.path.join(
            os.path.dirname(sys.executable), "virt-fw-vars")
        subprocess.run([tool, "-i", vars_fd, "-o", vars_fd + ".new", *args],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.replace(vars_fd + ".new", vars_fd)

    def read_var(self, name: str) -> bytes | None:
        """Data of a UEFI variable in the VM's NVRAM (VM stopped)."""
        import json
        import tempfile
        vars_fd = os.path.join(self.workdir, f"{self.name}.vars.fd")
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            out = f.name
        try:
            self._virt_fw_vars(vars_fd, "--output-json", out)
            for v in json.load(open(out))["variables"]:
                if v["name"] == name:
                    return bytes.fromhex(v["data"])
            return None
        finally:
            os.remove(out)

    @staticmethod
    def _set_fw_resolution(vars_fd: str, w: int, h: int) -> None:
        """OVMF "PlatformConfig" (OvmfPkg/PlatformDxe): the GOP mode the
        firmware sets up itself, as a laptop firmware uses the panel's
        native mode. Needs virt-fw-vars (pip package virt-firmware)."""
        import json
        import struct
        import tempfile
        tool = shutil.which("virt-fw-vars") or os.path.join(
            os.path.dirname(sys.executable), "virt-fw-vars")
        var = {"version": 2, "variables": [{
            "name": "PlatformConfig", "guid": "7235c51c-0c80-4cab-87ac-3b084a6304b1",
            "attr": 3, "data": struct.pack("<II", w, h).hex()}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(var, f)
        try:
            subprocess.run([tool, "-i", vars_fd, "-o", vars_fd + ".new", "--set-json", f.name],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            os.replace(vars_fd + ".new", vars_fd)
        finally:
            os.remove(f.name)

    def _vga_args(self) -> list[str]:
        # "VGA,xres=1920,yres=1080" (a -device spec): a std VGA whose EDID
        # reports this native mode, like a laptop panel.
        if "," in self.vga:
            return ["-vga", "none", "-device", self.vga + ",edid=on"]
        return ["-vga", self.vga]

    def cmdline(self) -> list[str]:
        accel = "kvm" if os.path.exists("/dev/kvm") else "tcg"
        cmd = ["qemu-system-x86_64", "-machine", "q35", "-accel", accel,
               # Real CPU features: Windows 11 24H2 / Server 2025 need
               # POPCNT and SSE4.2, which the default "qemu64" model lacks.
               "-cpu", os.environ.get("MBUSB_CPU", "host" if accel == "kvm" else "max"),
               "-m", str(self.memory), "-smp", "2",
               "-display", "none", *self._vga_args(), "-nic", "none",
               "-serial", f"file:{self.serial}",
               "-monitor", f"unix:{self.monsock},server,nowait"]
        if self.firmware in ("uefi", "uefi-sb"):
            sb = self.firmware == "uefi-sb"
            vars_copy = os.path.join(self.workdir, f"{self.name}.vars.fd")
            if not (self.keep_vars and os.path.exists(vars_copy)):
                shutil.copyfile(OVMF_VARS_SB if sb else OVMF_VARS, vars_copy)
                if self.fw_resolution:
                    self._set_fw_resolution(vars_copy, *self.fw_resolution)
                for cert in self.dbx_certs:
                    self._virt_fw_vars(vars_copy, "--add-dbx-cert",
                                       "77fa9abd-0359-4d32-bd60-28f4e78f784b", cert)
                for i, cert in enumerate(self.mok_certs):
                    self._virt_fw_vars(vars_copy, "--add-mok",
                                       f"7a3d6b2e-5c1f-4e8a-9b40-4d42555342{i:02x}", cert)
            if sb:
                cmd[cmd.index("q35")] = "q35,smm=on"
                cmd += ["-global", "driver=cfi.pflash01,property=secure,value=on"]
            cmd += ["-drive", f"if=pflash,format=raw,readonly=on,file={OVMF_CODE_SB if sb else OVMF_CODE}",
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
