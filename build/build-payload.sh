#!/bin/sh
# Assemble everything that is written to a USB drive:
#   $OUT/payload/esp/     contents of the MBUSB-EFI partition (FAT32)
#   $OUT/payload/bios/    boot.img (MBR code), core-mbr.img, core-gpt.img
#   $OUT/payload/data/    initial contents of the MBUSB partition (config, folders)
#   $OUT/payload/manifest.sha256
#
# Requires build/build-grub.sh to have run (uses $OUT/grub).
# Requires: python3-pil, fonts-dejavu-core.
set -eu

root=$(cd "$(dirname "$0")/.." && pwd)
OUT=${OUT:-$root/out}
G=$OUT/grub
P=$OUT/payload
VERSION=$(cat "$root/VERSION")
FONTDIR=${FONTDIR:-/usr/share/fonts/truetype/dejavu}

test -x "$G/tools/grub-mkimage" || { echo "run build/build-grub.sh first" >&2; exit 1; }

rm -rf "$P"
mkdir -p "$P/esp/EFI/BOOT" "$P/esp/boot/grub/fonts" "$P/esp/boot/grub/lib" \
	"$P/esp/boot/grub/profiles" "$P/esp/boot/grub/themes/mbusb" \
	"$P/esp/multiboot" "$P/bios" "$P/data"

# --- GRUB modules for both platforms ---
for plat in x86_64-efi i386-pc; do
	mkdir -p "$P/esp/boot/grub/$plat"
	cp "$G/$plat"/*.mod "$G/$plat"/*.lst "$P/esp/boot/grub/$plat/"
done

# --- UEFI: BOOTX64.EFI. Prefix without a device: GRUB takes the device the
# EFI image was loaded from, i.e. the MBUSB-EFI partition. ---
"$G/tools/grub-mkimage" -d "$G/x86_64-efi" -O x86_64-efi \
	-o "$P/esp/EFI/BOOT/BOOTX64.EFI" -p /boot/grub \
	part_gpt part_msdos fat

# --- BIOS: boot.img + core.img. Prefix "(,msdos2)" = partition 2 of the
# drive the BIOS booted from (no label search, no confusion between sticks).
cp "$G/i386-pc/boot.img" "$P/bios/boot.img"
"$G/tools/grub-mkimage" -d "$G/i386-pc" -O i386-pc \
	-o "$P/bios/core-mbr.img" -p "(,msdos2)/boot/grub" \
	biosdisk part_msdos fat
"$G/tools/grub-mkimage" -d "$G/i386-pc" -O i386-pc \
	-o "$P/bios/core-gpt.img" -p "(,gpt2)/boot/grub" \
	biosdisk part_gpt fat
for f in core-mbr.img core-gpt.img; do
	size=$(stat -c %s "$P/bios/$f")
	# MBR gap: LBA 1..2047; GPT BIOS boot partition: 1 MiB.
	[ "$size" -le $((2047 * 512)) ] || { echo "$f too big: $size" >&2; exit 1; }
done

# --- fonts (Latin, Latin-1/Extended-A, Cyrillic, punctuation, arrows, boxes) ---
ranges="0x20-0x7E,0xA0-0x17F,0x400-0x45F,0x2010-0x2027,0x2030-0x203A,0x2190-0x2193,0x2500-0x257F,0x25A0-0x25FF,0x26A0-0x26A0"
mkfont() { # name ttf size
	"$G/tools/grub-mkfont" -r "$ranges" -s "$3" -o "$P/esp/boot/grub/fonts/$1.pf2" "$FONTDIR/$2"
}
# One font set per interface scale (boot/grub/lib/ui.cfg, mbusb_screen):
#   scale  small text item title  (item and title also bold; text also mono)
#   1      14    16   18   28
#   2      19    22   24   38
#   3      25    29   32   50
#   4      35    40   45   70
for sizes in "14 16 18 28" "19 22 24 38" "25 29 32 50" "35 40 45 70"; do
	set -- $sizes
	mkfont "dejavu-sans-$1" DejaVuSans.ttf "$1"
	mkfont "dejavu-sans-$2" DejaVuSans.ttf "$2"
	mkfont "dejavu-sans-$3" DejaVuSans.ttf "$3"
	mkfont "dejavu-sans-bold-$3" DejaVuSans-Bold.ttf "$3"
	mkfont "dejavu-sans-bold-$4" DejaVuSans-Bold.ttf "$4"
	mkfont "dejavu-sans-mono-$2" DejaVuSansMono.ttf "$2"
done

# --- scripts, profiles, theme ---
sed "s/@MBUSB_VERSION@/$VERSION/" "$root/boot/grub/grub.cfg" > "$P/esp/boot/grub/grub.cfg"
cp "$root"/boot/grub/lib/*.cfg "$P/esp/boot/grub/lib/"
if ls "$root"/boot/grub/profiles/*.cfg >/dev/null 2>&1; then
	cp "$root"/boot/grub/profiles/*.cfg "$P/esp/boot/grub/profiles/"
fi
cp "$root/boot/theme/mbusb/theme.txt.in" "$P/esp/boot/grub/themes/mbusb/"
python3 "$root/boot/theme/make-assets.py" "$P/esp/boot/grub/themes/mbusb" >/dev/null

# --- grubenv (1 KiB block that GRUB may rewrite in place) ---
"$G/tools/grub-editenv" "$P/esp/boot/grub/grubenv" create

echo "$VERSION" > "$P/esp/multiboot/VERSION"
# M4 (Windows/WinPE): wimboot and the WinPE helper from build-wimboot.sh.
for f in wimboot mbusb-pe.exe; do
  [ -f "$OUT/windows/$f" ] || { echo "build-payload: $OUT/windows/$f missing (run build/build-wimboot.sh)" >&2; exit 1; }
done
mkdir -p "$P/esp/multiboot/windows"
cp "$OUT/windows/wimboot" "$OUT/windows/mbusb-pe.exe" \
   "$root/boot/windows/winpeshl.ini" "$root/boot/windows/mbusb.ini.in" "$P/esp/multiboot/windows/"
mkdir -p "$P/esp/multiboot/linux"
cp "$root"/boot/linux/debian-installer-init "$P/esp/multiboot/linux/"
# M3 helper: static, so it runs in any initramfs. Reproducible: no paths or
# build ids in the binary.
${CC:-gcc} -static -Os -s -Wall -Wextra -Werror -Wl,--build-id=none \
  -ffile-prefix-map="$root"=. -o "$P/esp/multiboot/linux/mbusb-init" \
  "$root"/boot/linux/mbusb-init.c

# --- initial contents of the data partition ---
mkdir -p "$P/data/multiboot/config" "$P/data/multiboot/theme" \
	"$P/data/multiboot/profiles.d" "$P/data/multiboot/logs"
for d in Windows WinPE Linux Rescue Diagnostics Virtualization Other; do
	mkdir -p "$P/data/ISO/$d"
done
cp "$root/boot/data/settings.ini" "$P/data/multiboot/config/settings.ini"
cp "$root/boot/data/README.txt" "$P/data/multiboot/README.txt"

# --- manifest of system files (checked by the manager's health check) ---
(cd "$P" && find esp bios -type f ! -name grubenv -print0 | sort -z \
	| xargs -0 sha256sum > manifest.sha256)
cp "$P/manifest.sha256" "$P/esp/multiboot/manifest.sha256"

echo "build-payload: OK -> $P ($(du -sh "$P/esp" | cut -f1) ESP)"
