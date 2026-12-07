#!/bin/sh
# Build wimboot (iPXE project, GPL-2.0+) from the pinned source for the
# Windows/WinPE profile (method M4), and the WinPE helper mbusb-pe.exe.
#   OUT=... MBUSB_CACHE=... build/build-wimboot.sh
# Result: $OUT/windows/{wimboot,mbusb-pe.exe}
# Needs: gcc, binutils, make, perl (wimboot); gcc-mingw-w64-x86-64 (helper).
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
OUT=${OUT:-$root/out}
export MBUSB_CACHE=${MBUSB_CACHE:-$root/third_party/cache}
"$root/third_party/fetch.sh" >/dev/null

ver=$(awk '$1=="wimboot"{print $2}' "$root/third_party/sources.lock")
src=$OUT/work/wimboot-$ver
rm -rf "$src"
mkdir -p "$OUT/work" "$OUT/windows"
tar -xzf "$MBUSB_CACHE/wimboot-v$ver.tar.gz" -C "$OUT/work"
for p in "$root"/boot/wimboot-patches/*.patch; do
	patch -s -p1 -d "$src" <"$p"
done
# Only the 64-bit binary is built (BIOS + x86_64 UEFI). Signing with pesign
# is skipped: Secure Boot is not supported in 1.0.
make -C "$src/src" wimboot.x86_64 >"$OUT/work/wimboot-build.log" 2>&1 || {
	tail -20 "$OUT/work/wimboot-build.log" >&2; exit 1; }
cp "$src/src/wimboot.x86_64" "$OUT/windows/wimboot"

${MINGW_CC:-x86_64-w64-mingw32-gcc} -municode -Os -s -Wall -Wextra -Werror \
	-Wl,--no-insert-timestamp -ffile-prefix-map="$root"=. \
	-o "$OUT/windows/mbusb-pe.exe" "$root/boot/windows/mbusb-pe.c" -lvirtdisk -luser32
echo "build-wimboot: OK -> $OUT/windows"
