"""Main window: drive selection, images on the drive, boot menu settings."""

from __future__ import annotations

import datetime as _dt
import os
import time
import subprocess
import sys

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMessageBox,
                               QFrame, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy, QSpinBox,
                               QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from .. import __version__
from ..core import drive, images as I, payload as payload_mod, safety
from ..platform import get_backend, payload_path
from . import worker
from .sbguide import SecureBootGuide
from .dialogs import ImageDialog, PrepareDialog, disk_details_html, fmt_size

M3_MAX_EXTENTS = 8192


def log_file() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/state")
    d = os.path.join(base, "MultiBootUSB")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "manager.log")


def fmt_duration(sec: float) -> str:
    sec = int(sec + 0.5)
    h, rem = divmod(sec, 3600)
    m, s_ = divmod(rem, 60)
    return f"{h}:{m:02d}:{s_:02d}" if h else f"{m}:{s_:02d}"


class ProgressRate:
    """Speed over the last few seconds and the time left."""

    WINDOW = 5.0

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.samples: list[tuple[float, int]] = []

    def update(self, done: int, total: int) -> tuple[float | None, float | None]:
        now = self.clock()
        if self.samples and done < self.samples[-1][1]:
            self.samples.clear()  # a new pass (e.g. the check after a copy)
        self.samples.append((now, done))
        while len(self.samples) > 2 and now - self.samples[0][0] > self.WINDOW:
            self.samples.pop(0)
        t0, d0 = self.samples[0]
        if now - t0 < 0.5 or done <= d0:
            return None, None
        rate = (done - d0) / (now - t0)
        return rate, (total - done) / rate


class MainWindow(QMainWindow):
    def __init__(self, backend=None):
        super().__init__()
        self.backend = backend or get_backend()
        self.setWindowTitle(f"MultiBoot USB Manager {__version__}")
        self.resize(1000, 680)
        self.setAcceptDrops(True)
        self.disks: list[safety.DiskInfo] = []
        self.disk: safety.DiskInfo | None = None
        self.state: drive.DriveState | None = None
        self.root: str | None = None
        self.images: list[I.Image] = []
        self.task: worker.Task | None = None
        self._payload: payload_mod.Payload | None = None
        self._logf = None
        try:
            self._logf = open(log_file(), "a", encoding="utf-8")
        except OSError:
            pass

        central = QWidget()
        self.setCentralWidget(central)
        v = QVBoxLayout(central)

        top = QHBoxLayout()
        top.addWidget(QLabel("Накопитель:"))
        self.combo = QComboBox()
        self.combo.setMinimumWidth(520)
        self.combo.currentIndexChanged.connect(self.on_disk_selected)
        top.addWidget(self.combo, 1)
        self.btn_refresh = QPushButton("Обновить список")
        self.btn_refresh.clicked.connect(self.refresh_disks)
        top.addWidget(self.btn_refresh)
        self.cards = QCheckBox("Показывать карты памяти")
        self.cards.toggled.connect(self.refresh_disks)
        top.addWidget(self.cards)
        v.addLayout(top)

        self.info = QLabel()
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.info.setWordWrap(True)
        v.addWidget(self.info)

        acts = QHBoxLayout()
        self.btn_prepare = QPushButton("Подготовить флешку…")
        self.btn_prepare.clicked.connect(self.on_prepare)
        self.btn_update = QPushButton("Обновить загрузчик")
        self.btn_update.clicked.connect(self.on_update)
        self.btn_check = QPushButton("Проверить флешку")
        self.btn_check.clicked.connect(self.on_check)
        self.btn_open = QPushButton("Открыть в Проводнике")
        self.btn_open.clicked.connect(self.on_open)
        self.btn_sb = QPushButton("Secure Boot: первая загрузка…")
        self.btn_sb.setToolTip("Пошагово: как добавить ключ флешки в MokManager")
        self.btn_sb.clicked.connect(self.on_sb_guide)
        for b in (self.btn_prepare, self.btn_update, self.btn_check, self.btn_open, self.btn_sb):
            acts.addWidget(b)
        acts.addStretch(1)
        v.addLayout(acts)

        self.tabs = QTabWidget()
        v.addWidget(self.tabs, 1)

        # --- images
        w = QWidget()
        iv = QVBoxLayout(w)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Название в меню", "Файл", "Категория", "Размер", "Фрагментов", "SHA256"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.doubleClicked.connect(self.on_props)
        iv.addWidget(self.table)
        ib = QHBoxLayout()
        self.btn_add = QPushButton("Добавить ISO…")
        self.btn_add.clicked.connect(self.on_add)
        self.btn_props = QPushButton("Свойства…")
        self.btn_props.clicked.connect(self.on_props)
        self.btn_remove = QPushButton("Удалить")
        self.btn_remove.clicked.connect(self.on_remove)
        self.btn_sha = QPushButton("Проверить SHA256")
        self.btn_sha.clicked.connect(self.on_sha)
        for b in (self.btn_add, self.btn_props, self.btn_remove, self.btn_sha):
            ib.addWidget(b)
        ib.addStretch(1)
        self.free = QLabel()
        ib.addWidget(self.free)
        iv.addLayout(ib)
        hint = QLabel("Образы можно перетащить в это окно. Файлы копируются в папку ISO\\<категория>; "
                      "меню строится заново при каждой загрузке.")
        hint.setStyleSheet("color: gray")
        iv.addWidget(hint)
        self.tabs.addTab(w, "Образы")

        # --- settings
        sw = QWidget()
        sf = QFormLayout(sw)
        self.s_lang = QComboBox()
        self.s_lang.addItem("Русский", "ru")
        self.s_lang.addItem("English", "en")
        sf.addRow("Язык меню:", self.s_lang)
        self.s_timeout = QSpinBox()
        self.s_timeout.setRange(0, 3600)
        self.s_timeout.setSuffix(" с (0 — не запускать сам)")
        sf.addRow("Таймер автозапуска:", self.s_timeout)
        self.s_sort = QComboBox()
        for k, t in (("name", "по имени"), ("category", "по категориям"), ("priority", "по приоритету")):
            self.s_sort.addItem(t, k)
        sf.addRow("Сортировка:", self.s_sort)
        self.s_remember = QCheckBox("Выделять последний запущенный образ")
        sf.addRow("", self.s_remember)
        self.s_graphics = QCheckBox("Графическое меню (иначе текстовое)")
        sf.addRow("", self.s_graphics)
        self.btn_save_settings = QPushButton("Сохранить настройки")
        self.btn_save_settings.clicked.connect(self.on_save_settings)
        sf.addRow("", self.btn_save_settings)
        self.tabs.addTab(sw, "Настройки меню")

        # --- log
        self.logview = QPlainTextEdit()
        self.logview.setReadOnly(True)
        self.logview.setFont(QFont("Consolas", 9))
        self.tabs.addTab(self.logview, "Журнал")

        # Progress panel of a long operation (copy, write, check): what is
        # being done, a full-width bar with percent, size, speed, time left.
        self.progress_panel = QFrame()
        self.progress_panel.setFrameShape(QFrame.StyledPanel)
        pv = QVBoxLayout(self.progress_panel)
        self.progress_title = QLabel()
        f = self.progress_title.font()
        f.setBold(True)
        self.progress_title.setFont(f)
        self.progress_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        pv.addWidget(self.progress_title)
        self.progress = QProgressBar()
        self.progress.setAlignment(Qt.AlignCenter)
        self.progress.setMinimumHeight(26)
        pv.addWidget(self.progress)
        prow = QHBoxLayout()
        self.progress_detail = QLabel()
        self.progress_detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        prow.addWidget(self.progress_detail, 1)
        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(self.on_cancel)
        prow.addWidget(self.btn_cancel)
        pv.addLayout(prow)
        self.progress_panel.setVisible(False)
        v.addWidget(self.progress_panel)

        bottom = QHBoxLayout()
        self.status = QLabel("Готово")
        # A long status text is cut off (full text in the tooltip).
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bottom.addWidget(self.status, 1)
        v.addLayout(bottom)

        self.log(f"MultiBoot USB Manager {__version__}, бэкенд {self.backend.name}")
        self.refresh_disks()

    # ------------------------------------------------------------ helpers

    def _set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setToolTip(text)

    def log(self, text: str) -> None:
        line = f"{_dt.datetime.now():%H:%M:%S}  {text}"
        self.logview.appendPlainText(line)
        if self._logf:
            self._logf.write(f"{_dt.datetime.now():%Y-%m-%d} {line}\n")
            self._logf.flush()

    def error(self, title: str, text: str) -> None:
        self.log(f"ОШИБКА: {title}: {text}")
        QMessageBox.critical(self, title, text)

    def payload(self) -> payload_mod.Payload:
        if self._payload is None:
            self._payload = payload_mod.load(payload_path())
            self.log(f"Загрузчик в программе: версия {self._payload.version}")
        return self._payload

    def busy(self) -> bool:
        return self.task is not None

    def _set_enabled(self) -> None:
        busy = self.busy()
        has = self.disk is not None
        ok = has and not safety.refusals(self.disk, allow_cards=self.cards.isChecked())
        prepared = self.state is not None
        for b in (self.combo, self.btn_refresh, self.cards):
            b.setEnabled(not busy)
        self.btn_prepare.setEnabled(not busy and ok)
        self.btn_update.setEnabled(not busy and ok and prepared)
        self.btn_check.setEnabled(not busy and prepared)
        self.btn_open.setEnabled(not busy and bool(self.root))
        for b in (self.btn_add, self.btn_props, self.btn_remove, self.btn_sha,
                  self.btn_save_settings):
            b.setEnabled(not busy and bool(self.root))

    def run_task(self, title: str, fn, *args, on_done=None, cancellable=False, **kw) -> None:
        """Run FN(task, ...) in a worker thread.

        The signals are connected to methods of this window (a QObject living
        in the GUI thread), so Qt delivers them through the event queue: the
        widgets are never touched from the worker thread.
        """
        t = worker.Task(fn, *args, **kw)
        self.task = t
        self._task_title, self._task_done = title, on_done
        self._set_status(title + "…")
        self.log(title)
        self._speed = ProgressRate()
        self.progress_title.setText(title + "…")
        self.progress_title.setToolTip(title)
        self.progress_detail.setText("")
        self.progress.setRange(0, 0)
        self.progress_panel.setVisible(True)
        self.btn_cancel.setText("Отмена")
        self.btn_cancel.setEnabled(True)
        self.btn_cancel.setVisible(cancellable)
        t.log.connect(self.log)
        t.stage.connect(self._task_stage)
        t.progress.connect(self._task_progress)
        t.finished_ok.connect(self._task_ok)
        t.failed.connect(self._task_failed)
        self._set_enabled()
        self._thread = worker.start(self, t)

    def _task_stage(self, text):
        self.progress_title.setText(text)
        self.progress_title.setToolTip(text)

    def _task_progress(self, done, total):
        if not total:
            return
        self.progress.setRange(0, 1000)
        self.progress.setValue(min(1000, int(done * 1000 / total)))
        self.progress.setFormat(f"{done * 100 // total} %")
        rate, left = self._speed.update(done, total)
        parts = [f"{fmt_size(done)} из {fmt_size(total)}"]
        if done >= total:
            parts.append("завершение записи…")
        elif rate:
            parts.append(f"{fmt_size(int(rate))}/с")
            if left is not None:
                parts.append(f"осталось {fmt_duration(left)}")
        self.progress_detail.setText("  ·  ".join(parts))

    def _task_finish(self):
        self.task = None
        self.progress_panel.setVisible(False)
        self.btn_cancel.setVisible(False)
        self._set_enabled()

    def _task_ok(self, res):
        title, cb = self._task_title, self._task_done
        self._task_finish()
        self._set_status(title + ": готово")
        self.log(title + ": готово")
        if cb:
            cb(res)

    def _task_failed(self, msg):
        title = self._task_title
        self._task_finish()
        if msg == worker.CANCELLED:
            # The user pressed "Отмена": not an error, no message box.
            self._set_status(title + ": отменено")
            self.log(title + ": отменено пользователем")
        else:
            self._set_status(title + ": ошибка")
            self.error(title, msg)
        self.reload_drive()

    def on_sb_guide(self, *_):
        SecureBootGuide(self).exec()

    def on_cancel(self):
        if self.task:
            self.task.cancelled = True
            self.btn_cancel.setEnabled(False)
            self.btn_cancel.setText("Отменяется…")
            self.log("Отмена…")

    # ------------------------------------------------------------ disks

    def _visible(self, d: safety.DiskInfo) -> bool:
        if d.bus == "USB":
            return True
        if d.bus in ("SD", "MMC"):
            return self.cards.isChecked()
        return not safety.refusals(d, allow_cards=False) and d.bus in ("File Backed Virtual", "Loop")

    def refresh_disks(self):
        if self.busy():
            return
        keep = self.disk.number if self.disk else None
        try:
            all_disks = self.backend.list_disks()
        except Exception as e:  # noqa: BLE001
            self.error("Список дисков", str(e))
            all_disks = []
        self.disks = [d for d in all_disks if self._visible(d)]
        hidden = len(all_disks) - len(self.disks)
        self.combo.blockSignals(True)
        self.combo.clear()
        for d in self.disks:
            letters = " ".join(f"{x}:" for x in d.letters)
            self.combo.addItem(f"Диск {d.number}: {d.model or 'USB-накопитель'} — "
                               f"{fmt_size(d.size)} {letters}".rstrip(), d.number)
        self.combo.blockSignals(False)
        self.log(f"Найдено накопителей: {len(self.disks)} (скрыто внутренних и системных: {hidden})")
        if not self.disks:
            self.disk = self.state = self.root = None
            self.info.setText("Подключите USB-флешку и нажмите «Обновить список». "
                              "Внутренние и системные диски не показываются.")
            self.fill_images()
            self._set_enabled()
            return
        idx = next((i for i, d in enumerate(self.disks) if d.number == keep), 0)
        self.combo.setCurrentIndex(idx)
        self.on_disk_selected(idx)

    def on_disk_selected(self, idx: int):
        if idx < 0 or idx >= len(self.disks):
            return
        self.disk = self.disks[idx]
        self.reload_drive(refresh_info=False)

    def reload_drive(self, refresh_info: bool = True):
        if refresh_info and self.disk:
            d = next((x for x in self.backend.list_disks() if x.number == self.disk.number), None)
            if d is None:
                self.refresh_disks()
                return
            self.disk = d
        d = self.disk
        self.state, self.root = None, None
        if d is None:
            return
        status = ""
        try:
            self.state = self.backend.inspect(d)
            status = f"<b>MultiBoot USB {self.state.version or '?'}</b>, разметка {self.state.scheme.upper()}"
            try:
                pv = self.payload().version
                if self.state.version and self.state.version != pv:
                    status += f" — доступно обновление загрузчика до {pv}"
            except payload_mod.PayloadError:
                pass
            if hasattr(self.backend, "hide_esp"):
                try:
                    self.backend.hide_esp(d, self.state, self.log)
                except Exception as e:  # noqa: BLE001
                    self.log(f"MBUSB-EFI: {e}")
            try:
                self.root = self.backend.data_root(d, self.state)
            except Exception as e:  # noqa: BLE001
                status += f"<br><span style='color:#c62828'>раздел MBUSB не подключён: {e}</span>"
        except drive.NotPrepared as e:
            status = f"не подготовлен для MultiBoot ({e})"
        except Exception as e:  # noqa: BLE001
            status = f"не удалось прочитать диск: {e}"
        bad = safety.refusals(d, allow_cards=self.cards.isChecked())
        warn = ("<br><span style='color:#c62828'><b>Запись запрещена:</b> " + "; ".join(bad)
                + "</span>") if bad else ""
        self.info.setText(f"{d.describe()}<br>Состояние: {status}{warn}")
        self.fill_images()
        self.fill_settings()
        self._set_enabled()

    # ------------------------------------------------------------ images

    def data_fs(self) -> str:
        if not self.state or not self.disk:
            return ""
        off = self.state.layout.data.start * 512
        p = next((p for p in self.disk.partitions if p.offset == off), None)
        return (p.fs if p else "").lower()

    def fill_images(self):
        self.table.setRowCount(0)
        self.images = []
        if not self.root:
            self.free.setText("")
            return
        try:
            self.images = I.list_images(self.root)
        except OSError as e:
            self.error("Образы", str(e))
            return
        st = I.images_ini_state(self.root)
        if st in ("bak", "damaged"):
            self.log("images.ini повреждён: " + ("используется резервная копия" if st == "bak"
                                                  else "резервной копии нет, настройки образов сброшены"))
        fat32 = self.data_fs() == "fat32"
        for img in self.images:
            r = self.table.rowCount()
            self.table.insertRow(r)
            title = img.title + ("  (скрыт)" if img.hidden else "")
            frag = self.backend.fragments(os.path.join(self.root, img.rel.lstrip("/")))
            fr = QTableWidgetItem("—" if frag is None else str(frag))
            if frag is not None and frag > M3_MAX_EXTENTS:
                fr.setForeground(Qt.red)
                fr.setToolTip("Слишком много фрагментов: часть Linux-образов (метод M3) не загрузится. "
                              "Удалите и скопируйте образ заново.")
            if fat32:
                fr.setToolTip("На FAT32 метод M3 не поддерживается")
            sha = img.options.get("sha256", "")
            for c, val in enumerate((title, img.rel, I.category_label(img.category),
                                     fmt_size(img.size))):
                self.table.setItem(r, c, QTableWidgetItem(val))
            self.table.setItem(r, 4, fr)
            s = QTableWidgetItem(sha[:16] + "…" if sha else "—")
            s.setToolTip(sha)
            self.table.setItem(r, 5, s)
        free = I.disk_free(self.root)
        self.free.setText(f"Свободно: {fmt_size(free)}" if free is not None else "")

    def selected_images(self) -> list[I.Image]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.images[r] for r in rows if r < len(self.images)]

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and self.root and not self.busy():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        files = [f for f in files if os.path.isfile(f)]
        if files:
            self.add_files(files)

    def on_add(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Выберите образы", "",
                                                "Образы (*.iso *.img);;Все файлы (*)")
        if files:
            self.add_files(files)

    def add_files(self, files: list[str]):
        root, fs = self.root, self.data_fs()
        plan = []
        for f in files:
            rel = I.target_path(root, f)
            if os.path.exists(os.path.join(root, rel.lstrip("/"))):
                if QMessageBox.question(self, "Файл уже есть",
                                        f"{rel} уже есть на флешке. Заменить?") != QMessageBox.Yes:
                    continue
            plan.append((f, rel))
        if not plan:
            return
        backend = self.backend

        def job(task: worker.Task):
            total = sum(os.path.getsize(f) for f, _ in plan)
            base = 0
            results = []
            for n, (f, rel) in enumerate(plan, 1):
                task.stage.emit(f"Копирование {n} из {len(plan)}: {os.path.basename(f)}")
                task.log.emit(f"Копирование {f} → {rel}")
                size = os.path.getsize(f)
                sha = I.copy_image(f, root, rel, fs=fs,
                                   progress=lambda d, t, b=base: task.progress.emit(b + d, total),
                                   cancel=lambda: task.cancelled)
                I.set_image_options(root, rel, sha256=sha)
                frag = backend.fragments(os.path.join(root, rel.lstrip("/")))
                task.log.emit(f"  SHA256 {sha}, фрагментов: {frag if frag is not None else '?'}")
                results.append((rel, frag))
                base += size
            return results

        def done(results):
            for rel, frag in results:
                if frag is not None and frag > M3_MAX_EXTENTS:
                    QMessageBox.warning(self, "Сильная фрагментация",
                                        f"{rel}: {frag} фрагментов. Часть Linux-образов не "
                                        f"загрузится; освободите место и скопируйте заново.")
            self.fill_images()

        self.run_task(f"Добавление образов ({len(plan)})", job, on_done=done, cancellable=True)

    def on_props(self, *_):
        sel = self.selected_images()
        if len(sel) != 1:
            return
        img = sel[0]
        dlg = ImageDialog(self, img)
        if dlg.exec():
            try:
                I.set_image_options(self.root, img.rel, **dlg.options())
                self.log(f"Свойства {img.rel} сохранены")
            except OSError as e:
                self.error("Сохранение images.ini", str(e))
            self.fill_images()

    def on_remove(self):
        sel = self.selected_images()
        if not sel:
            return
        names = "\n".join(i.rel for i in sel)
        if QMessageBox.question(self, "Удалить образы", f"Удалить с флешки?\n\n{names}") \
                != QMessageBox.Yes:
            return
        for i in sel:
            try:
                I.remove_image(self.root, i.rel)
                self.log(f"Удалён {i.rel}")
            except OSError as e:
                self.error("Удаление", f"{i.rel}: {e}")
        self.fill_images()

    def on_sha(self):
        sel = self.selected_images() or self.images
        root = self.root

        def job(task: worker.Task):
            out = []
            total = sum(i.size for i in sel)
            base = 0
            for n, i in enumerate(sel, 1):
                task.stage.emit(f"Проверка SHA256 {n} из {len(sel)}: {os.path.basename(i.rel)}")
                path = os.path.join(root, i.rel.lstrip("/"))
                h = I.sha256_file(path, progress=lambda d, t, b=base: task.progress.emit(b + d, total),
                                  cancel=lambda: task.cancelled)
                out.append((i, h))
                base += i.size
            return out

        def done(res):
            lines = []
            for img, h in res:
                want = img.options.get("sha256", "").lower()
                if not want:
                    I.set_image_options(root, img.rel, sha256=h)
                    lines.append(f"{img.name}: {h} (записана)")
                elif want == h:
                    lines.append(f"{img.name}: совпадает")
                else:
                    lines.append(f"{img.name}: НЕ СОВПАДАЕТ — файл повреждён")
            for l in lines:
                self.log(l)
            QMessageBox.information(self, "SHA256", "\n".join(lines))
            self.fill_images()

        self.run_task("Проверка SHA256", job, on_done=done, cancellable=True)

    # ------------------------------------------------------------ settings

    def fill_settings(self):
        if not self.root:
            return
        s = I.read_settings(self.root)
        self.s_lang.setCurrentIndex(max(0, self.s_lang.findData(s.get("language"))))
        try:
            self.s_timeout.setValue(int(s.get("timeout")))
        except ValueError:
            self.s_timeout.setValue(10)
        self.s_sort.setCurrentIndex(max(0, self.s_sort.findData(s.get("sort"))))
        self.s_remember.setChecked(s.get("remember_last").lower() in ("yes", "1", "true"))
        self.s_graphics.setChecked(s.get("graphics").lower() in ("yes", "1", "true"))

    def on_save_settings(self):
        s = I.read_settings(self.root)
        s.values.update({"language": self.s_lang.currentData(),
                         "timeout": str(self.s_timeout.value()),
                         "sort": self.s_sort.currentData(),
                         "remember_last": "yes" if self.s_remember.isChecked() else "no",
                         "graphics": "yes" if self.s_graphics.isChecked() else "no"})
        try:
            I.write_settings(self.root, s)
            self.log("settings.ini сохранён")
            self._set_status("Настройки сохранены")
        except OSError as e:
            self.error("Настройки", str(e))

    # ------------------------------------------------------------ drive operations

    def on_prepare(self):
        d = self.disk
        try:
            pl = self.payload()
        except payload_mod.PayloadError as e:
            self.error("Файлы загрузчика", f"{e}\nПрограмма повреждена: скачайте её заново.")
            return
        bad = safety.refusals(d, allow_cards=self.cards.isChecked())
        if bad:
            self.error("Запись запрещена", "\n".join(bad))
            return
        dlg = PrepareDialog(self, d)
        if not dlg.exec():
            return
        scheme, fs = dlg.scheme, dlg.filesystem
        self.log(f"Подтверждено: {d.describe()}; {scheme}, {fs}")
        backend, cards = self.backend, self.cards.isChecked()

        def job(task):
            return backend.prepare(d, scheme, fs, pl, allow_cards=cards,
                                   progress=lambda a, b: task.progress.emit(a, b),
                                   log=task.log.emit)

        def done(root):
            QMessageBox.information(self, "Готово",
                                    f"Флешка подготовлена. Раздел с образами: {root}\n"
                                    f"Скопируйте ISO-файлы кнопкой «Добавить ISO…» или в Проводнике.\n\n"
                                    f"Secure Boot отключать не нужно: при первой загрузке на "
                                    f"компьютере с Secure Boot ключ флешки добавляется один раз. "
                                    f"Сейчас покажу как (это окно открывается и кнопкой "
                                    f"«Secure Boot: первая загрузка…»).")
            self.reload_drive()
            self.on_sb_guide()

        self.run_task("Подготовка флешки", job, on_done=done)

    def on_update(self):
        d = self.disk
        try:
            pl = self.payload()
        except payload_mod.PayloadError as e:
            self.error("Файлы загрузчика", str(e))
            return
        if QMessageBox.question(
                self, "Обновить загрузчик",
                f"Перезаписать загрузчик на диске {d.number} ({d.model}) версией {pl.version}?\n"
                f"Образы и настройки на разделе MBUSB не изменяются.") != QMessageBox.Yes:
            return
        backend = self.backend

        def job(task):
            return backend.update(d, pl, progress=lambda a, b: task.progress.emit(a, b),
                                  log=task.log.emit)

        self.run_task("Обновление загрузчика", job, on_done=lambda _: self.reload_drive())

    def on_check(self):
        d, state, backend, root = self.disk, self.state, self.backend, self.root

        def job(task):
            problems = []
            kw = dict(progress=lambda a, b: task.progress.emit(a, b),
                      cancel=lambda: task.cancelled)
            if sys.platform == "win32":
                from ..platform.windows.winio import PhysicalDrive
                with PhysicalDrive(d.number) as pd:
                    problems += drive.verify_esp(pd.read, state, **kw)
                    try:
                        pl = payload_mod.load(payload_path())
                        if pl.version == state.version:
                            problems += drive.verify_bootcode(pd.read, state, pl)
                    except payload_mod.PayloadError:
                        pass
            else:
                fd = os.open(d.path, os.O_RDONLY)
                try:
                    read = lambda o, n: os.pread(fd, n, o)  # noqa: E731
                    problems += drive.verify_esp(read, state, **kw)
                    try:
                        pl = payload_mod.load(payload_path())
                        if pl.version == state.version:
                            problems += drive.verify_bootcode(read, state, pl)
                    except payload_mod.PayloadError:
                        pass
                finally:
                    os.close(fd)
            if root:
                for name, st in (("images.ini", I.images_ini_state(root)),
                                 ("settings.ini", I.read_settings(root).source)):
                    if st == "bak":
                        problems.append(f"{name} повреждён, меню использует резервную копию")
                    elif st == "damaged":
                        problems.append(f"{name} повреждён, резервной копии нет")
            if task.cancelled:
                raise I.Cancelled()
            return problems

        def done(problems):
            if problems:
                for p in problems:
                    self.log("Проверка: " + p)
                QMessageBox.warning(self, "Проверка флешки",
                                    "Найдены проблемы:\n\n" + "\n".join(problems[:30]) +
                                    "\n\nЕсли повреждены файлы загрузчика, нажмите «Обновить загрузчик».")
            else:
                QMessageBox.information(self, "Проверка флешки",
                                        "Файлы загрузчика и настройки в порядке.")

        self.run_task("Проверка флешки", job, on_done=done, cancellable=True)

    def on_open(self):
        if self.root:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", self.root])
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(self.root))

    def closeEvent(self, e):
        if self.busy():
            QMessageBox.warning(self, "Идёт операция",
                                "Дождитесь окончания операции: прерванная запись может испортить флешку.")
            e.ignore()
            return
        e.accept()
