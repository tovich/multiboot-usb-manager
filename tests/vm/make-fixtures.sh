#!/bin/sh
# Build the test fixture tree for menu tests: small non-bootable ISO files
# with names that exercise categories, quoting, Unicode, depth and the
# skip rules. Usage: make-fixtures.sh OUTDIR
set -eu
out=$1
rm -rf "$out"; mkdir -p "$out"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
echo "MultiBoot USB Manager test fixture" > "$tmp/readme.txt"

iso() { # path label
	mkdir -p "$(dirname "$out/$1")"
	xorriso -as mkisofs -quiet -V "$2" -o "$out/$1" "$tmp" 2>/dev/null
}
iso "ISO/Linux/ubuntu-24.04.1-desktop-amd64.iso"        "Ubuntu 24.04.1 LTS amd64"
iso "ISO/Windows/Win11_24H2_Russian_x64.iso"            "CCCOMA_X64FRE_RU-RU_DV9"
iso "ISO/Rescue/systemrescue-11.03-amd64.iso"           "RESCUE1103"
iso "ISO/Diagnostics/mt86plus_7.20_64.iso"              "MT86PLUS_64"
iso "ISO/Virtualization/proxmox-ve_8.3-1.iso"           "PVE"
iso "ISO/WinPE/HBCD_PE_x64.iso"                          "HBCD_PE_X64"
iso "Другие/Мой образ (тест).iso"                        "MY_IMAGE"
iso "deep/a/b/c/d/debian-12.8.0-amd64-netinst.iso"      "Debian 12.8.0 amd64 n"
iso "ISO/Other/it's-a-quote.iso"                         "QUOTE"
iso "ISO/Other/profile-test.iso"                         "MBUSB_TEST"
iso "ISO/hidden-by-config.iso"                           "HIDDEN"
iso "Tools/unknown-tool.iso"                             "TOOL"
# not an ISO at all: must give a clear error, not hang
head -c 1048576 /dev/urandom > "$out/ISO/Other/broken.iso"
# .img with category forced by images.ini
cp "$out/ISO/Other/profile-test.iso" "$out/ISO/Other/usb-image.img"
# must NOT appear: own folder, Windows system folders, hidden folder, wrong ext
mkdir -p "$out/multiboot/x" "$out/\$RECYCLE.BIN" "$out/System Volume Information" "$out/.hidden"
cp "$out/ISO/Other/broken.iso" "$out/multiboot/x/must-not-appear.iso"
cp "$out/ISO/Other/broken.iso" "$out/\$RECYCLE.BIN/must-not-appear.iso"
cp "$out/ISO/Other/broken.iso" "$out/System Volume Information/must-not-appear.iso"
cp "$out/ISO/Other/broken.iso" "$out/.hidden/must-not-appear.iso"
cp "$out/ISO/Other/broken.iso" "$out/ISO/must-not-appear.iso.txt"

mkdir -p "$out/multiboot/config" "$out/multiboot/profiles.d"
# images.ini written by the manager's own writer (CRC header + .bak logic)
here=$(cd "$(dirname "$0")/../.." && pwd)
PYTHONPATH="$here/manager" python3 - "$out/multiboot/config/images.ini" <<'PY'
import sys
from mbusb_manager.core import inifile
inifile.write(sys.argv[1], [
    ("/ISO/Linux/ubuntu-24.04.1-desktop-amd64.iso",
     [("title", "Ubuntu 24.04.1 LTS Desktop"), ("priority", "10")]),
    ("/ISO/hidden-by-config.iso", [("hidden", "yes")]),
    ("\\ISO\\Other\\usb-image.img", [("category", "diagnostics"), ("title", "USB image (.img)")]),
    ("/Tools/unknown-tool.iso", [("profile", "no-such-profile")]),
], header="MultiBoot USB Manager test fixture")
PY
cat > "$out/multiboot/config/settings.ini" <<'INI'
[menu]
language = ru
timeout = 0
sort = name
[debug]
serial = yes
INI
cat > "$out/multiboot/profiles.d/50-test.cfg" <<'CFG'
# Test profile: proves that user profiles are loaded and dispatched.
mbusb_profile_add selftest
function mbusb_detect_selftest {
  if [ "$mbusb_iso_label" = MBUSB_TEST ]; then return 0; fi
  return 1
}
function mbusb_boot_selftest {
  echo "MBUSB-SELFTEST-PROFILE-CALLED"
  set mbusb_tried="selftest"
  set mbusb_fail_reason="selftest profile: no boot method (expected)"
  return 1
}
CFG
echo "fixtures in $out"
