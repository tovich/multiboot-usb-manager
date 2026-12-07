#!/bin/sh
# Assemble everything that is written to a USB drive:
#   $OUT/payload/esp/     contents of the MBUSB-EFI partition (FAT32)
#   $OUT/payload/bios/    boot.img (MBR code), core-mbr.img, core-gpt.img
#   $OUT/payload/data/    initial contents of the MBUSB partition (config, folders)
#   $OUT/payload/manifest.sha256
#
# Requires build/build-grub.sh to have run (uses $OUT/grub).
# Requires: python3-pil, fonts-dejavu-core, sbsigntool, openssl.
#
# UEFI Secure Boot (docs/SECURE-BOOT.md): EFI/BOOT/BOOTX64.EFI is Debian's
# Microsoft-signed shim, which starts EFI/BOOT/grubx64.efi: our GRUB with all
# modules and the fonts built in, signed with the project key. The key:
#   MBUSB_SB_KEY   private key (PEM); default /root/mbusb-build/keys/mbusb-sb.key
#   the certificate is boot/secureboot/mbusb-sb.cer (checked to match the key)
# MBUSB_SB_KEY=none builds an unsigned grubx64.efi (development only: it then
# starts only with Secure Boot off; the build says so).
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

# --- fonts first: the UEFI image carries them in its memdisk ---
mkdir -p "$P/esp/boot/grub/fonts"
# (Latin, Latin-1/Extended-A, Cyrillic, punctuation, arrows, boxes)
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

# --- UEFI: shim -> grubx64.efi. Prefix without a device: GRUB takes the
# device the EFI image was loaded from, i.e. the MBUSB-EFI partition. All
# modules the scripts use are built in: with Secure Boot GRUB loads no module
# from disk. The fonts go into the image's memdisk, the only place GRUB
# reads fonts from under Secure Boot (boot/grub-patches/0001). -p must come
# after -m: -m sets the prefix to (memdisk)/boot/grub. ---
EFI_MODULES="part_gpt part_msdos fat exfat ntfs iso9660 udf loopback procfs
	normal configfile echo eval test true regexp read sleep probe loadenv
	linux chain boot reboot halt efifwsetup memdisk tar
	efi_gop efi_uga font gfxterm gfxterm_background gfxmenu png jpeg
	gzio xzio zstd serial terminal terminfo ls cat search mbusb"
SBAT=$OUT/work/sbat.csv
mkdir -p "$OUT/work"
cat > "$SBAT" <<SBAT_EOF
sbat,1,SBAT Version,sbat,1,https://github.com/rhboot/shim/blob/main/SBAT.md
grub,5,Free Software Foundation,grub,$(awk '$1=="grub"{print $2}' "$root/third_party/sources.lock"),https://www.gnu.org/software/grub/
grub.mbusb,1,MultiBoot USB Manager,grub,$VERSION,https://github.com/tovich/multiboot-usb-manager
SBAT_EOF
MEMDISK=$OUT/work/memdisk.tar
(cd "$P/esp/boot/grub" && tar --format=ustar --owner=0 --group=0 --numeric-owner \
	--mtime=@0 --sort=name -cf "$MEMDISK" fonts)
"$G/tools/grub-mkimage" -d "$G/x86_64-efi" -O x86_64-efi \
	-o "$OUT/work/grubx64.unsigned.efi" -m "$MEMDISK" --sbat "$SBAT" \
	-p /boot/grub \
	$EFI_MODULES

KEY=${MBUSB_SB_KEY:-/root/mbusb-build/keys/mbusb-sb.key}
CERT_DER=$root/boot/secureboot/mbusb-sb.cer
if [ "$KEY" = none ]; then
	echo "build-payload: WARNING: grubx64.efi is NOT signed (MBUSB_SB_KEY=none): Secure Boot will refuse it" >&2
	cp "$OUT/work/grubx64.unsigned.efi" "$P/esp/EFI/BOOT/grubx64.efi"
else
	[ -r "$KEY" ] || { echo "build-payload: signing key $KEY not readable (set MBUSB_SB_KEY)" >&2; exit 1; }
	CERT_PEM=$OUT/work/mbusb-sb.crt
	openssl x509 -inform DER -in "$CERT_DER" -out "$CERT_PEM"
	# The key must belong to the certificate users enroll.
	[ "$(openssl x509 -in "$CERT_PEM" -noout -pubkey | openssl sha256)" = \
	  "$(openssl pkey -in "$KEY" -pubout | openssl sha256)" ] || {
		echo "build-payload: $KEY does not match boot/secureboot/mbusb-sb.cer" >&2; exit 1; }
	sbsign --key "$KEY" --cert "$CERT_PEM" --output "$P/esp/EFI/BOOT/grubx64.efi" \
		"$OUT/work/grubx64.unsigned.efi" >/dev/null
	sbverify --cert "$CERT_PEM" "$P/esp/EFI/BOOT/grubx64.efi" >/dev/null
fi
cp "$root/third_party/shim/shimx64.efi" "$P/esp/EFI/BOOT/BOOTX64.EFI"
cp "$root/third_party/shim/mmx64.efi" "$P/esp/EFI/BOOT/mmx64.efi"
cp "$CERT_DER" "$P/esp/ENROLL_THIS_KEY_IN_MOKMANAGER.cer"
mkdir -p "$P/esp/boot/grub/secureboot"
cp "$root"/boot/secureboot/distro/*.cer "$P/esp/boot/grub/secureboot/"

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
# wimboot is an EFI program too: signed like GRUB, so shim starts it with
# Secure Boot on. (The BIOS path loads the same file with linux16; the
# appended signature is outside the part it uses.)
if [ "$KEY" = none ]; then
	cp "$OUT/windows/wimboot" "$P/esp/multiboot/windows/wimboot"
else
	sbsign --key "$KEY" --cert "$CERT_PEM" --output "$P/esp/multiboot/windows/wimboot" \
		"$OUT/windows/wimboot" >/dev/null
fi
cp "$OUT/windows/mbusb-pe.exe" \
   "$root/boot/windows/winpeshl.ini" "$root/boot/windows/mbusb.ini.in" "$P/esp/multiboot/windows/"
mkdir -p "$P/esp/multiboot/linux"
cp "$root"/boot/linux/debian-installer-init "$root"/boot/linux/proxmox-init "$P/esp/multiboot/linux/"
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
