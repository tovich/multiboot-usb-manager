"""Dialogs: confirm and prepare a drive, image properties."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QGroupBox, QLabel, QLineEdit, QRadioButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..core import images as I
from ..core import layout as L
from ..core.safety import DiskInfo, card_warning


def fmt_size(n: int) -> str:
    for unit, div in (("ТБ", 1e12), ("ГБ", 1e9), ("МБ", 1e6), ("КБ", 1e3)):
        if n >= div:
            return f"{n / div:.1f} {unit}"
    return f"{n} Б"


def disk_details_html(d: DiskInfo) -> str:
    rows = [("Номер диска", str(d.number)), ("Модель", d.model or "—"),
            ("Серийный номер", d.serial or "не сообщается устройством"),
            ("Объём", f"{fmt_size(d.size)} ({d.size:,} байт)".replace(",", " ")),
            ("Подключение", d.bus),
            ("Буквы дисков", ", ".join(f"{x}:" for x in d.letters) or "нет")]
    parts = "<br>".join(
        f"#{p.number}: {fmt_size(p.size)}"
        + (f", {p.fs}" if p.fs else "") + (f" «{p.label}»" if p.label else "")
        + (f", {p.letter}:" if p.letter else "")
        for p in d.partitions) or "нет разделов"
    rows.append(("Разделы", parts))
    return "<table cellspacing=4>" + "".join(
        f"<tr><td><b>{k}</b></td><td>{v}</td></tr>" for k, v in rows) + "</table>"


class PrepareDialog(QDialog):
    """Choose layout and file system; the user must type the disk number."""

    def __init__(self, parent: QWidget, d: DiskInfo):
        super().__init__(parent)
        self.disk = d
        self.setWindowTitle(f"Подготовка флешки — диск {d.number}")
        self.setMinimumWidth(560)
        v = QVBoxLayout(self)

        warn = QLabel(f"<b style='color:#c62828'>Все данные на диске {d.number} будут "
                      f"безвозвратно удалены.</b> Проверьте, что выбран нужный накопитель:")
        warn.setWordWrap(True)
        v.addWidget(warn)
        info = QLabel(disk_details_html(d))
        info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        info.setObjectName("diskinfo")
        v.addWidget(info)
        cw = card_warning(d)
        if cw:
            c = QLabel(f"<b style='color:#c62828'>{cw}</b>")
            c.setWordWrap(True)
            v.addWidget(c)

        g = QGroupBox("Разметка")
        gv = QVBoxLayout(g)
        rec = L.recommended_scheme(d.size)
        self.mbr = QRadioButton("MBR — совместима со всеми компьютерами (до 2 ТБ)")
        self.gpt = QRadioButton("GPT — для дисков больше 2 ТБ")
        (self.mbr if rec == "mbr" else self.gpt).setChecked(True)
        self.mbr.setEnabled(d.size // 512 <= L.MBR_MAX_SECTORS)
        gv.addWidget(self.mbr)
        gv.addWidget(self.gpt)
        v.addWidget(g)

        f = QFormLayout()
        self.fs = QComboBox()
        self.fs.addItem("exFAT — рекомендуется", "exfat")
        self.fs.addItem("NTFS", "ntfs")
        self.fs.addItem("FAT32 — файлы до 4 ГБ; часть Linux-образов не загрузится", "fat32")
        f.addRow("Файловая система раздела с образами:", self.fs)
        v.addLayout(f)

        self.ack = QCheckBox(f"Я понимаю, что все данные на диске {d.number} будут удалены")
        v.addWidget(self.ack)
        self.confirm = QLineEdit()
        self.confirm.setPlaceholderText(f"введите {d.number}")
        f2 = QFormLayout()
        f2.addRow(f"Для подтверждения введите номер диска ({d.number}):", self.confirm)
        v.addLayout(f2)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("Стереть и подготовить")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        v.addWidget(self.buttons)
        self.ack.toggled.connect(self._update)
        self.confirm.textChanged.connect(self._update)
        self._update()

    def _update(self):
        ok = self.ack.isChecked() and self.confirm.text().strip() == str(self.disk.number)
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(ok)

    @property
    def scheme(self) -> str:
        return "mbr" if self.mbr.isChecked() else "gpt"

    @property
    def filesystem(self) -> str:
        return self.fs.currentData()


class ImageDialog(QDialog):
    """Title, category, priority, parameters and visibility of one image."""

    def __init__(self, parent: QWidget, img: I.Image):
        super().__init__(parent)
        self.setWindowTitle(img.name)
        self.setMinimumWidth(520)
        f = QFormLayout(self)
        f.addRow("Файл:", QLabel(img.rel))
        self.title = QLineEdit(img.options.get("title", ""))
        self.title.setPlaceholderText(img.name.rsplit(".", 1)[0])
        f.addRow("Название в меню:", self.title)
        self.category = QComboBox()
        self.category.addItem("автоматически (" + I.category_label(I.guess_category(img.rel)) + ")", "")
        for cid in I.CATEGORY_IDS:
            self.category.addItem(I.category_label(cid), cid)
        i = self.category.findData(img.options.get("category", "").lower())
        self.category.setCurrentIndex(max(i, 0))
        f.addRow("Категория:", self.category)
        self.priority = QSpinBox()
        self.priority.setRange(0, 9999)
        try:
            self.priority.setValue(int(img.options.get("priority", "100")))
        except ValueError:
            self.priority.setValue(100)
        f.addRow("Приоритет (меньше — выше):", self.priority)
        self.params = QLineEdit(img.options.get("params", ""))
        self.params.setPlaceholderText("например: nomodeset")
        f.addRow("Доп. параметры ядра:", self.params)
        self.hidden = QCheckBox("Не показывать в меню")
        self.hidden.setChecked(img.hidden)
        f.addRow("", self.hidden)
        b = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        b.accepted.connect(self.accept)
        b.rejected.connect(self.reject)
        f.addRow(b)

    def options(self) -> dict[str, str]:
        pr = self.priority.value()
        return {"title": self.title.text().strip(), "category": self.category.currentData(),
                "priority": "" if pr == 100 else str(pr), "params": self.params.text().strip(),
                "hidden": "yes" if self.hidden.isChecked() else ""}
