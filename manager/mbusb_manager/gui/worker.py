"""Run long operations (write, copy, SHA256) off the GUI thread."""

from __future__ import annotations

import traceback

from PySide6.QtCore import QObject, QThread, Signal


CANCELLED = "Отменено"


class Task(QObject):
    progress = Signal(object, object)  # done, total (bytes; may exceed 2**31)
    log = Signal(str)
    stage = Signal(str)  # what is being done now, e.g. "Копирование 1 из 3: a.iso"
    finished_ok = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.cancelled = False

    def run(self):
        try:
            res = self.fn(self, *self.args, **self.kwargs)
        except Exception as e:  # noqa: BLE001 - every error goes to the user
            from ..core.images import Cancelled
            if isinstance(e, Cancelled):
                self.failed.emit(CANCELLED)
            else:
                self.log.emit(traceback.format_exc())
                self.failed.emit(str(e) or e.__class__.__name__)
            return
        self.finished_ok.emit(res)


def start(parent, task: Task) -> QThread:
    th = QThread(parent)
    task.moveToThread(th)
    th.started.connect(task.run)
    task.finished_ok.connect(th.quit)
    task.failed.connect(th.quit)
    th.finished.connect(th.deleteLater)
    th.start()
    return th
