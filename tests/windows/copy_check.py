"""Windows check of the image copy (tests/windows/test-vhd.ps1).

Usage: python copy_check.py DRIVE_ROOT   (e.g. E:\\)

1. preallocate() must not write the file (length stays 0): Python's
   truncate() on Windows writes zeros over the whole size (C runtime
   _chsize_s), which looked like a hung copy without progress.
2. copy_image() of a 1 GiB file: the first data progress comes quickly,
   the copy is identical (SHA256) and lies in one piece (needed for M3l).
"""

import hashlib
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "manager"))

from mbusb_manager.core import images as I  # noqa: E402
from mbusb_manager.platform import get_backend  # noqa: E402

root = sys.argv[1]
failed = 0


def check(name, ok, detail=""):
    global failed
    print(f"  [{'PASS' if ok else 'FAIL'}] {name} {'' if ok else detail}")
    failed += 0 if ok else 1


size = 1 << 30
p = os.path.join(root, "prealloc.tmp")
with open(p, "wb") as f:
    t0 = time.monotonic()
    I.preallocate(f, size)
    dt = time.monotonic() - t0
check("preallocate writes nothing (length 0)", os.path.getsize(p) == 0, str(os.path.getsize(p)))
check("preallocate is immediate", dt < 2.0, f"{dt:.2f} s")
os.remove(p)

src = os.path.join(os.environ.get("RUNNER_TEMP", os.environ.get("TEMP", ".")), "big.iso")
block = os.urandom(1 << 20)
with open(src, "wb") as f:
    for _ in range(size >> 20):
        f.write(block)
events = []
t0 = time.monotonic()
sha = I.copy_image(src, root, "/ISO/Other/big.iso",
                   progress=lambda d, t: events.append((time.monotonic() - t0, d)))
total = time.monotonic() - t0
first = next((t for t, d in events if d > 0), None)
print(f"  copy {total:.1f} s, first data progress after {first} s, {len(events)} events")
check("first data progress within 3 s", first is not None and first < 3.0, str(first))
check("progress events during the copy", len(events) >= 5, str(len(events)))
with open(src, "rb") as f:
    want = hashlib.sha256(f.read()).hexdigest()
check("copy identical (SHA256)", sha == want, f"{sha} != {want}")
frag = get_backend().fragments(os.path.join(root, "ISO", "Other", "big.iso"))
check("copy in one piece", frag == 1, str(frag))
os.remove(os.path.join(root, "ISO", "Other", "big.iso"))
os.remove(src)
sys.exit(1 if failed else 0)
