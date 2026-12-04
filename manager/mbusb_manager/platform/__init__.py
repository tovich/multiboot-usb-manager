"""OS backends: get_backend() returns the one for this system."""

from __future__ import annotations

import os
import sys


def get_backend():
    if sys.platform == "win32":
        from .windows.backend import WindowsBackend
        return WindowsBackend()
    from .linux.backend import LinuxBackend
    return LinuxBackend()


def payload_path() -> str:
    """payload.zip next to the program / inside the EXE, or $MBUSB_PAYLOAD."""
    env = os.environ.get("MBUSB_PAYLOAD")
    if env:
        return env
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "payload.zip")
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, "..", "..", "..", "out", "payload"),
                 os.path.join(here, "..", "payload.zip")):
        if os.path.exists(cand):
            return os.path.abspath(cand)
    return os.path.join(here, "..", "payload.zip")
