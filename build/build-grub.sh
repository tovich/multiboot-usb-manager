#!/bin/sh
# Build GRUB (version pinned in third_party/sources.lock) from the upstream tarball together with the mbusb
# module, for x86_64-efi and i386-pc. Result:
#   $OUT/grub/x86_64-efi/   modules (*.mod, *.lst) incl. mbusb.mod
#   $OUT/grub/i386-pc/      modules, boot.img, incl. mbusb.mod
#   $OUT/grub/tools/        grub-mkimage, grub-mkfont, grub-editenv (host tools)
#
# Usage: build/build-grub.sh            (OUT defaults to ./out, WORK to ./out/work)
# Requires (Debian 13): build-essential bison flex gettext autoconf automake
#   autopoint libtool pkg-config python3 libfreetype-dev gawk
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
OUT=${OUT:-$root/out}
WORK=${WORK:-$OUT/work}
CACHE=${MBUSB_CACHE:-$root/third_party/cache}
JOBS=${JOBS:-$(nproc)}

MBUSB_CACHE=$CACHE "$root/third_party/fetch.sh"

ver=$(awk '$1=="grub"{print $2}' "$root/third_party/sources.lock")
src=$WORK/grub-$ver
rm -rf "$src" "$WORK/build-efi" "$WORK/build-pc" "$OUT/grub"
mkdir -p "$WORK"
tar -C "$WORK" -xf "$CACHE/grub-$ver.tar.xz"

if [ "$ver" = 2.12 ]; then
	# Upstream 2.12 tarball omits grub-core/extra_deps.lst (fixed after
	# release by commit "grub-core/Makefile.am: Add extra_deps.lst to
	# EXTRA_DIST"). Its content in the release branch is a single line:
	echo "depends bli part_gpt" > "$src/grub-core/extra_deps.lst"
fi

# Patches to GRUB itself (boot/grub-patches/*.patch, each documented in its
# header), applied in name order.
for p in "$root"/boot/grub-patches/*.patch; do
	[ -f "$p" ] || continue
	patch -d "$src" -p1 --quiet < "$p" || { echo "patch failed: $p" >&2; exit 1; }
done

# Add the mbusb module (sources are copied into the GRUB tree).
cp -r "$root/boot/grub-module/mbusb" "$src/grub-core/mbusb"
cat >> "$src/grub-core/Makefile.core.def" <<'EOF'

module = {
  name = mbusb;
  common = mbusb/mbusb.c;
  common = mbusb/util.c;
  common = mbusb/ini.c;
  common = mbusb/images.c;
  common = mbusb/category.c;
  common = mbusb/scan.c;
  common = mbusb/sysinfo.c; common = mbusb/extents.c; common = mbusb/hook.c; efi = mbusb/efivfs.c; efi = mbusb/secureboot.c;
  enable = x86_64_efi;
  enable = i386_pc;
};
EOF

(cd "$src" && ./autogen.sh >"$WORK/autogen.log" 2>&1) || {
	tail -20 "$WORK/autogen.log"; exit 1; }

build() { # $1 = dir, rest = configure args
	d=$WORK/$1; shift
	mkdir -p "$d"
	(cd "$d" && "$src/configure" --prefix=/usr --disable-werror --disable-nls \
		--disable-device-mapper --disable-libzfs --disable-grub-emu-sdl \
		"$@" >configure.log 2>&1) || { tail -30 "$d/configure.log"; exit 1; }
	(cd "$d" && make -j"$JOBS" >make.log 2>&1) || { tail -40 "$d/make.log"; exit 1; }
}

build build-efi --with-platform=efi --target=x86_64 --enable-grub-mkfont
# i386-pc: GRUB 2.14 links with "--image-base" when ld supports it; with
# "-N" that puts the ELF headers at 0x9000 and kernel.img starts at 0x9074,
# which grub-mkimage rejects ("is miscompiled"). Keep "-Ttext" as in 2.12.
build build-pc --with-platform=pc --target=i386 --disable-grub-mkfont \
	ax_cv_check_ldflags___Wl___image_base_0x400000=no

mkdir -p "$OUT/grub/x86_64-efi" "$OUT/grub/i386-pc" "$OUT/grub/tools"
cp "$WORK"/build-efi/grub-core/*.mod "$WORK"/build-efi/grub-core/*.lst \
	"$OUT/grub/x86_64-efi/"
cp "$WORK"/build-pc/grub-core/*.mod "$WORK"/build-pc/grub-core/*.lst \
	"$WORK"/build-pc/grub-core/boot.img "$OUT/grub/i386-pc/"
cp "$WORK"/build-pc/grub-core/kernel.img "$WORK"/build-pc/grub-core/lzma_decompress.img \
	"$WORK"/build-pc/grub-core/diskboot.img "$OUT/grub/i386-pc/"
cp "$WORK"/build-efi/grub-core/kernel.img "$OUT/grub/x86_64-efi/"
cp "$WORK"/build-efi/grub-mkimage "$WORK"/build-efi/grub-mkfont \
	"$WORK"/build-efi/grub-editenv "$OUT/grub/tools/"

for p in x86_64-efi i386-pc; do
	test -f "$OUT/grub/$p/mbusb.mod" || { echo "mbusb.mod missing for $p" >&2; exit 1; }
done
echo "build-grub: OK -> $OUT/grub"
