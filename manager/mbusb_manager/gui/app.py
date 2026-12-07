"""Start the GUI: python -m mbusb_manager.gui.app (MultiBootUSB.exe)."""

from __future__ import annotations

import sys


def is_admin() -> bool:
    if sys.platform == "win32":
        import ctypes
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except OSError:
            return False
    import os
    return os.geteuid() == 0


def main(argv: list[str] | None = None) -> int:
    from PySide6.QtWidgets import QApplication, QMessageBox

    from .mainwindow import MainWindow

    argv = list(argv if argv is not None else sys.argv)
    app = QApplication(argv)
    app.setStyle("Fusion")
    app.setApplicationName("MultiBoot USB Manager")
    icon = _icon_path()
    if icon:
        from PySide6.QtGui import QIcon
        app.setWindowIcon(QIcon(icon))
    if "--selftest" in argv:
        return selftest(app, argv[argv.index("--selftest") + 1])
    if not is_admin():
        QMessageBox.critical(None, "MultiBoot USB Manager",
                             "Нужны права администратора: запустите программу через "
                             "«Запуск от имени администратора».")
        return 1
    w = MainWindow()
    w.show()
    return app.exec()


def _icon_path() -> str | None:
    import os
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    p = os.path.join(base, "mbusb.png")
    return p if os.path.exists(p) else None


def selftest(app, out: str) -> int:
    """For the build pipeline: start the window, select the first drive, save a
    screenshot (OUT.png) and a report (OUT.txt), exit. Checks that the frozen
    EXE has everything it needs (Qt plugins, payload)."""
    from ..core import payload as P
    from ..platform import payload_path
    from .mainwindow import MainWindow
    lines = []
    code = 0
    try:
        pl = P.load(payload_path())
        lines.append(f"payload {pl.version} OK ({len(pl.esp)} ESP files)")
    except Exception as e:  # noqa: BLE001
        lines.append(f"payload ERROR {e}")
        code = 1
    from PySide6.QtGui import QPixmap
    from .sbguide import IMAGES, STEPS
    pics = [QPixmap(f"{IMAGES}/step{i}.png") for i in range(1, len(STEPS) + 1)]
    good = sum(1 for p in pics if not p.isNull())
    lines.append(f"sbguide {good}/{len(STEPS)} pictures")
    if good != len(STEPS):
        code = 1
    w = MainWindow()
    w.show()
    for _ in range(20):
        app.processEvents()
    lines.append(f"admin {is_admin()}")
    lines.append(f"disks {[(d.number, d.bus, d.model) for d in w.disks]}")
    lines.append("info " + w.info.text())
    lines.append(f"images {[i.rel for i in w.images]}")
    w.grab().save(out + ".png")
    with open(out + ".txt", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    w.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
