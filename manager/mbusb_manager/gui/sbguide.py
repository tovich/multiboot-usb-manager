"""Step-by-step guide for the first boot with Secure Boot on (MokManager).

The MokManager screens belong to the Microsoft-signed shim and cannot be
changed (small English text). The guide shows each real screen (sbguide/,
made by build/make-sb-guide.py from QEMU screenshots) with the item to choose
outlined, and says in large Russian text which key to press.
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGES = os.path.join(HERE, "sbguide")

STEPS = [
    ("Синий экран «Verification failed»",
     "Это нормально при первой загрузке: компьютер ещё не знает ключ флешки.<br>"
     "Нажмите <b>Enter</b> (кнопка OK)."),
    ("«Press any key to perform MOK management»",
     "<b>Сразу</b> нажмите любую клавишу, например <b>пробел</b>. Экран ждёт всего 10 секунд.<br>"
     "Не успели — компьютер перезагрузится; загрузитесь с флешки ещё раз и повторите."),
    ("Меню «Perform MOK management»",
     "Клавишей <b>↓</b> выберите <b>Enroll key from disk</b> и нажмите <b>Enter</b>."),
    ("Выбор раздела",
     "Выберите раздел флешки <b>MBUSB-EFI</b> и нажмите <b>Enter</b>.<br>"
     "Если в списке несколько строк, нужна та, где написано MBUSB-EFI."),
    ("Выбор файла",
     "Клавишей <b>↓</b> выберите файл <b>ENROLL_THIS_KEY_IN_MOKMANAGER.cer</b> "
     "и нажмите <b>Enter</b>."),
    ("Экран «[Enroll MOK]»",
     "Клавишей <b>↓</b> выберите <b>Continue</b> и нажмите <b>Enter</b>."),
    ("«Enroll the key(s)?»",
     "Клавишей <b>↓</b> выберите <b>Yes</b> и нажмите <b>Enter</b>. Пароль на этом шаге не нужен."),
    ("Готово",
     "Выберите <b>Reboot</b> и нажмите <b>Enter</b>.<br>"
     "После перезагрузки откроется меню флешки, в его заголовке будет «Secure Boot». "
     "На этом компьютере этот шаг больше не понадобится."),
]


class SecureBootGuide(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Первая загрузка с включённым Secure Boot")
        self.i = 0
        v = QVBoxLayout(self)
        intro = QLabel("Нужно <b>один раз на каждом компьютере</b>, где включён Secure Boot. "
                       "Экраны ниже — настоящие экраны MokManager; красная рамка — что выбрать. "
                       "Выбор — клавишами ↑ ↓, подтверждение — Enter (мышь там не работает).")
        intro.setWordWrap(True)
        v.addWidget(intro)
        self.head = QLabel()
        f = self.head.font()
        f.setPointSizeF(f.pointSizeF() * 1.5)
        f.setBold(True)
        self.head.setFont(f)
        v.addWidget(self.head)
        self.pic = QLabel()
        self.pic.setAlignment(Qt.AlignCenter)
        self.pic.setMinimumSize(640, 454)
        v.addWidget(self.pic, 1)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.RichText)
        f = self.text.font()
        f.setPointSizeF(f.pointSizeF() * 1.35)
        self.text.setFont(f)
        self.text.setMinimumHeight(self.text.fontMetrics().height() * 3)
        v.addWidget(self.text)
        row = QHBoxLayout()
        self.btn_back = QPushButton("← Назад")
        self.btn_back.clicked.connect(lambda: self.show_step(self.i - 1))
        self.btn_next = QPushButton("Далее →")
        self.btn_next.setDefault(True)
        self.btn_next.clicked.connect(self._next)
        row.addWidget(self.btn_back)
        row.addStretch(1)
        row.addWidget(self.btn_next)
        v.addLayout(row)
        self.resize(860, 760)
        self.show_step(0)

    def _next(self):
        if self.i == len(STEPS) - 1:
            self.accept()
        else:
            self.show_step(self.i + 1)

    def show_step(self, i: int) -> None:
        self.i = max(0, min(i, len(STEPS) - 1))
        title, text = STEPS[self.i]
        self.head.setText(f"Шаг {self.i + 1} из {len(STEPS)}: {title}")
        self.text.setText(text)
        pm = QPixmap(os.path.join(IMAGES, f"step{self.i + 1}.png"))
        if not pm.isNull():
            # The screenshots are 800x568: show them at least at that size,
            # pixels kept sharp.
            self.pic.setPixmap(pm.scaled(max(pm.width(), self.pic.width() - 8),
                                         max(pm.height(), self.pic.height() - 8),
                                         Qt.KeepAspectRatio, Qt.FastTransformation))
        else:
            self.pic.setText("(картинка не найдена)")
        self.btn_back.setEnabled(self.i > 0)
        self.btn_next.setText("Готово" if self.i == len(STEPS) - 1 else "Далее →")
