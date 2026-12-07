"""Progress of long copies: speed/time left, periodic sync, cancel."""

import os

import pytest

from mbusb_manager.core import images as I


def test_copy_syncs_every_block_and_reports_progress(tmp_path, monkeypatch):
    src = tmp_path / "a.iso"
    src.write_bytes(os.urandom(I.SYNC_EVERY * 2 + 12345))
    root = tmp_path / "drive"
    root.mkdir()
    syncs = []
    real = os.fsync
    monkeypatch.setattr(I.os, "fsync", lambda fd: (syncs.append(fd), real(fd)))
    seen = []
    sha = I.copy_image(str(src), str(root), "/ISO/Linux/a.iso", progress=lambda d, t: seen.append((d, t)))
    assert (root / "ISO/Linux/a.iso").read_bytes() == src.read_bytes()
    assert sha is not None
    # two full blocks plus the final sync
    assert len(syncs) == 3
    assert seen[-1] == (src.stat().st_size, src.stat().st_size)


def test_copy_cancel_mid_way_removes_partial_file(tmp_path):
    src = tmp_path / "a.iso"
    src.write_bytes(os.urandom(I.CHUNK * 4))
    root = tmp_path / "drive"
    root.mkdir()
    calls = {"n": 0}

    def cancel():
        calls["n"] += 1
        return calls["n"] > 2

    with pytest.raises(I.Cancelled):
        I.copy_image(str(src), str(root), "/ISO/a.iso", cancel=cancel)
    assert not (root / "ISO/a.iso").exists()
    assert not (root / "ISO/a.iso.part").exists()


def test_progress_rate_and_duration():
    from mbusb_manager.gui.mainwindow import ProgressRate, fmt_duration
    now = [0.0]
    r = ProgressRate(clock=lambda: now[0])
    assert r.update(0, 100_000_000) == (None, None)
    now[0] = 2.0
    rate, left = r.update(20_000_000, 100_000_000)
    assert rate == pytest.approx(10_000_000)
    assert left == pytest.approx(8.0)
    # a new pass (done goes back) restarts the measurement
    now[0] = 3.0
    assert r.update(1_000, 100_000_000) == (None, None)
    assert fmt_duration(8) == "0:08"
    assert fmt_duration(3725) == "1:02:05"
