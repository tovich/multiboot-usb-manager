#!/bin/sh
# Download the test ISO images listed in tests/isos.lock into $ISO_DIR and
# check them against the pinned SHA256 (not against "current" checksum
# files, so the test set stays the same).
#
#   ISO_DIR=/root/mbusb-build/iso tests/fetch-isos.sh [NAME...]
#
# A file that is present and matches is not downloaded again. A mismatch is
# reported and the file is kept as NAME.bad for inspection.
set -u
here=$(cd "$(dirname "$0")" && pwd)
lock="$here/isos.lock"
dir=${ISO_DIR:-/root/mbusb-build/iso}
mkdir -p "$dir"

url_of() {
	case "$1" in
	ubuntu-24.04.3-live-server-amd64.iso) echo https://releases.ubuntu.com/24.04.3/$1 ;;
	linuxmint-22.3-xfce-64bit.iso) echo https://mirrors.edge.kernel.org/linuxmint/stable/22.3/$1 ;;
	# Older releases move from debian-cd/ to cdimage/archive/: both are tried.
	debian-live-13.8.0-amd64-standard.iso) echo https://cdimage.debian.org/debian-cd/13.8.0-live/amd64/iso-hybrid/$1 https://cdimage.debian.org/cdimage/archive/13.8.0-live/amd64/iso-hybrid/$1 ;;
	debian-13.8.0-amd64-netinst.iso) echo https://cdimage.debian.org/debian-cd/13.8.0/amd64/iso-cd/$1 https://cdimage.debian.org/cdimage/archive/13.8.0/amd64/iso-cd/$1 ;;
	systemrescue-13.03-amd64.iso) echo https://fastly-cdn.system-rescue.org/releases/13.03/$1 ;;
	archlinux-2026.12.01-x86_64.iso) echo https://geo.mirror.pkgbuild.com/iso/2026.12.01/$1 ;;
	clonezilla-live-3.3.5-3-amd64.iso) echo https://downloads.sourceforge.net/project/clonezilla/clonezilla_live_stable/3.3.5-3/$1 ;;
	gparted-live-1.8.1-6-amd64.iso) echo https://downloads.sourceforge.net/project/gparted/gparted-live-stable/1.8.1-6/$1 ;;
	AlmaLinux-9.9-x86_64-boot.iso) echo https://repo.almalinux.org/almalinux/9.9/isos/x86_64/$1 https://vault.almalinux.org/9.9/isos/x86_64/$1 ;;
	CentOS-Stream-9-20261130.0-x86_64-boot.iso) echo https://mirror.stream.centos.org/9-stream/BaseOS/x86_64/iso/$1 ;;
	Fedora-Server-netinst-x86_64-44-1.7.iso) echo https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Server/x86_64/iso/$1 ;;
	proxmox-ve_9.3-1.iso) echo https://enterprise.proxmox.com/iso/$1 ;;
	mt86plus_9.00_x86_64.iso.zip) echo https://memtest.org/download/v9.00/$1 ;;
	HBCD_PE_x64.iso) echo https://www.hirensbootcd.org/files/$1 ;;
	# Saved under a stable name; Microsoft's file name is the build string.
	WinServer2025-eval-26100.1742-x64-en-us.iso) echo https://software-static.download.prss.microsoft.com/dbazure/888969d5-f34g-4e03-ac9d-1f9786c66749/26100.1742.240906-0331.ge_release_svc_refresh_SERVER_EVAL_x64FRE_en-us.iso ;;
	*) return 1 ;;
	esac
}

rc=0
grep -v '^#' "$lock" > "$dir/.lock.tmp"
while read -r name size sum src; do
	[ -n "$name" ] || continue
	[ "$name" = memtest.iso ] && continue
	if [ $# -gt 0 ]; then
		want=no
		for a in "$@"; do [ "$a" = "$name" ] && want=yes; done
		[ $want = yes ] || continue
	fi
	f="$dir/$name"
	if [ -f "$f" ] && [ "$(sha256sum "$f" | cut -c1-64)" = "$sum" ]; then
		echo "OK   $name (present)"
	else
		urls=$(url_of "$name") || { echo "SKIP $name: no URL known"; continue; }
		echo "GET  $name"
		got=no
		for url in $urls; do
			if curl -fL --retry 3 -o "$f.part" "$url"; then got=yes; break; fi
		done
		if [ $got = no ]; then
			echo "FAIL $name: download error"; rc=1; continue
		fi
		if [ "$(sha256sum "$f.part" | cut -c1-64)" = "$sum" ]; then
			mv "$f.part" "$f"; echo "OK   $name"
		else
			mv "$f.part" "$f.bad"; echo "BAD  $name: sha256 mismatch (kept as $name.bad)"; rc=1
		fi
	fi
	if [ "$name" = mt86plus_9.00_x86_64.iso.zip ] && [ -f "$f" ]; then
		(cd "$dir" && unzip -o -q "$name" && echo "OK   memtest.iso (unpacked)")
	fi
done < "$dir/.lock.tmp"
rm -f "$dir/.lock.tmp"
exit $rc
