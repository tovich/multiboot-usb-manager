#!/bin/sh
# Build a test disk image: payload + fixtures.  build-image.sh OUT.img mbr|gpt exfat|ntfs|fat32 [SIZE]
set -eu
here=$(cd "$(dirname "$0")/../.." && pwd)
OUT=${OUT:-$here/out}
FIX=${FIX:-$OUT/fixtures}
[ -d "$FIX" ] || "$here/tests/vm/make-fixtures.sh" "$FIX" >/dev/null
cd "$here/manager"
python3 -m mbusb_manager.cli image create "$1" --size "${4:-512M}" --scheme "$2" --fs "$3" \
	--payload "$OUT/payload" --add "$FIX=/" >/dev/null
echo "$1"
