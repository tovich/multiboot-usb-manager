#!/usr/bin/env python3
"""Stage 4: the whole user path through the real GUI code, then boot the result.

1. A sparse disk image is attached as a loop device and announced as the
   test disk (MBUSB_TEST_VHD); every other disk stays refused.
2. MainWindow (offscreen Qt) lists it; the Prepare dialog is filled the way
   a user does it (a wrong number keeps the button disabled, the right one
   enables it); the drive is prepared through the backend.
3. Images are added (copy + SHA256 + images.ini), menu settings are saved,
   "Check drive" must find no problem, "Update boot loader" must keep the
   images and grubenv.
4. The image is booted in QEMU: UEFI and BIOS, an ISO from it is started
   (same check as test_iso.py).

Screenshots: $OUT/gui-flow/*.png. Needs root, PySide6, the ISO files.
Usage: test_gui_flow.py [--fs exfat|ntfs|fat32] [--scheme mbr|gpt]
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "manager"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

OUT = os.environ.get("OUT", os.path.join(ROOT, "out"))
ISO_DIR = os.environ.get("ISO_DIR", "/root/mbusb-build/iso")


def pump(app, w, timeout=1800):
    end = time.time() + timeout
    while w.task is not None:
        app.processEvents()
        time.sleep(0.05)
        if time.time() > end:
            raise TimeoutError("operation did not finish")
    for _ in range(10):
        app.processEvents()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fs", default="exfat")
    ap.add_argument("--scheme", default="mbr")
    ap.add_argument("--no-boot", action="store_true")
    a = ap.parse_args()

    work = os.path.join(OUT, "gui-flow", f"{a.scheme}-{a.fs}")
    os.makedirs(work, exist_ok=True)
    img = os.path.join(work, "disk.img")
    with open(img, "wb") as f:
        f.truncate(4 << 30)
    os.environ["MBUSB_TEST_VHD"] = img
    os.environ.setdefault("MBUSB_PAYLOAD", os.path.join(OUT, "payload"))
    loop = subprocess.run(["losetup", "--show", "-f", img], capture_output=True, text=True,
                          check=True).stdout.strip()
    checks: list[tuple[str, bool]] = []

    def check(name, ok):
        checks.append((name, bool(ok)))
        print(f"    [{'PASS' if ok else 'FAIL'}] {name}", flush=True)

    root = None
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        from mbusb_manager.core import images as I
        from mbusb_manager.gui import dialogs, mainwindow

        answers = []
        QMessageBox.question = staticmethod(lambda *x, **k: QMessageBox.Yes)
        QMessageBox.information = staticmethod(lambda p, t, m, *x: answers.append(("info", t, m)))
        QMessageBox.warning = staticmethod(lambda p, t, m, *x: answers.append(("warn", t, m)))
        QMessageBox.critical = staticmethod(lambda p, t, m, *x: answers.append(("error", t, m)))

        app = QApplication([])
        w = mainwindow.MainWindow()
        w.show()
        app.processEvents()
        mine = [d for d in w.disks if d.path == loop]
        check("only the test disk is listed", len(mine) == 1 and len(w.disks) == 1)
        if len(w.disks) != 1:
            print("      listed:", [(d.path, d.bus, d.location) for d in w.disks], loop)
        w.combo.setCurrentIndex(w.disks.index(mine[0]))
        app.processEvents()
        check("unprepared disk recognised", w.state is None and "не подготовлен" in w.info.text())
        check("prepare button enabled for the test disk", w.btn_prepare.isEnabled())

        dialog_shot = []

        def fake_exec(dlg):
            ok = dlg.buttons.button(dlg.buttons.StandardButton.Ok)
            dlg.ack.setChecked(True)
            dlg.confirm.setText(str(dlg.disk.number + 1))
            check("wrong disk number keeps the button disabled", not ok.isEnabled())
            dlg.confirm.setText(str(dlg.disk.number))
            check("right disk number enables the button", ok.isEnabled())
            check("dialog shows model/serial/size/letters",
                  all(s in dlg.findChild(dialogs.QLabel, "diskinfo").text()
                      for s in ("Серийный номер", "Объём", "Буквы дисков")))
            (dlg.mbr if a.scheme == "mbr" else dlg.gpt).setChecked(True)
            dlg.fs.setCurrentIndex(dlg.fs.findData(a.fs))
            dialog_shot.append(dlg)
            return 1
        dialogs.PrepareDialog.exec = fake_exec
        mainwindow.PrepareDialog.exec = fake_exec
        guides = []

        def fake_guide(dlg):
            # walk through every step: each picture must be there
            for _ in range(8):
                guides.append(dlg.pic.pixmap() is not None and not dlg.pic.pixmap().isNull())
                dlg.btn_next.click()
            return 1
        mainwindow.SecureBootGuide.exec = fake_guide
        w.on_prepare()
        pump(app, w)
        check("Secure Boot guide shown after prepare, 8 steps with pictures",
              len(guides) == 8 and all(guides))
        errs = [x for x in answers if x[0] == "error"]
        check("prepare finished without errors", not errs)
        if errs:
            print(errs)
            return 1
        check("drive recognised as MultiBoot after prepare",
              w.state is not None and w.state.version and w.root)
        root = w.root
        w.grab().save(os.path.join(work, "after-prepare.png"))

        isos = [os.path.join(ISO_DIR, "memtest.iso"),
                os.path.join(ISO_DIR, "AlmaLinux-9.9-x86_64-boot.iso")]
        w.add_files(isos)
        pump(app, w)
        rels = [i.rel for i in w.images]
        check("images copied into category folders",
              "/ISO/Diagnostics/memtest.iso" in rels and
              "/ISO/Linux/AlmaLinux-9.9-x86_64-boot.iso" in rels)
        check("SHA256 recorded in images.ini", all(i.options.get("sha256") for i in w.images))
        for i in w.images:
            I.set_image_options(root, i.rel, params="console=ttyS0,115200")
        w.s_timeout.setValue(0)
        w.on_save_settings()
        s = I.read_settings(root)
        s.values["serial"] = "yes"
        I.write_settings(root, s)
        check("settings saved", I.read_settings(root).get("timeout") == "0")
        w.fill_images()
        app.processEvents()
        w.tabs.setCurrentIndex(0)
        w.grab().save(os.path.join(work, "images.png"))

        answers.clear()
        w.on_check()
        check("check drive: cancel button shown", w.btn_cancel.isVisibleTo(w))
        w.btn_cancel.click()
        pump(app, w)
        check("check drive: cancelled, no message box, status says so",
              not answers and "отменено" in w.status.text())
        check("buttons enabled again after cancel", w.btn_check.isEnabled())

        answers.clear()
        w.on_check()
        pump(app, w)
        check("check drive: no problems", answers and answers[-1][0] == "info")

        answers.clear()
        w.on_update()
        pump(app, w)
        check("update boot loader: no errors", not [x for x in answers if x[0] == "error"])
        root = w.root
        check("images kept after update", len(I.list_images(root)) == 2)
        answers.clear()
        w.on_check()
        pump(app, w)
        check("check after update: no problems", answers and answers[-1][0] == "info")
        w.close()
        app.processEvents()
    finally:
        if root and root.startswith("/run/mbusb/"):
            subprocess.run(["umount", root])
        subprocess.run(["losetup", "-d", loop])

    if not a.no_boot and all(ok for _, ok in checks):
        import test_iso
        cases = {c[0]: c for c in test_iso.CASES}
        for case, fw, rel in (("memtest86plus-9.00", "uefi", "/ISO/Diagnostics/memtest.iso"),
                              ("memtest86plus-9.00", "bios", "/ISO/Diagnostics/memtest.iso"),
                              ("alma-9.9-boot", "bios" if a.scheme == "mbr" else "uefi",
                               "/ISO/Linux/AlmaLinux-9.9-x86_64-boot.iso")):
            r = test_iso.run(cases[case], fw, a.fs, prebuilt=(img, rel),
                             tag=f"gui-{a.scheme}-{a.fs}-{case}-{fw}")
            check(f"boot {case} ({fw}) from the GUI-made drive", r["passed"])
    failed = [n for n, ok in checks if not ok]
    print(f"{'PASS' if not failed else 'FAIL'}  gui-flow-{a.scheme}-{a.fs}  "
          f"{len(checks) - len(failed)}/{len(checks)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
