"""Speed and time left of long operations (no Qt: used by the GUI, tested on Linux)."""

from __future__ import annotations

import time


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
