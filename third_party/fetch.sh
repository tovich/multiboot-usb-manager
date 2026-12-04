#!/bin/sh
# Download the pinned third-party sources into $MBUSB_CACHE (default
# ./third_party/cache) and verify their SHA256. Network is needed only here.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cache=${MBUSB_CACHE:-$here/cache}
mkdir -p "$cache"
grep -v '^#' "$here/sources.lock" | while read -r name ver sum url; do
	[ -n "$name" ] || continue
	base=$(basename "$url")
	case "$base" in "$name"*) ;; *) base="$name-$base" ;; esac  # e.g. GitHub tag archives
	file=$cache/$base
	if [ ! -f "$file" ]; then
		echo "fetch: $name $ver"
		curl -fL --retry 3 -o "$file.part" "$url"
		mv "$file.part" "$file"
	fi
	echo "$sum  $file" | sha256sum -c --quiet - || {
		echo "fetch: checksum mismatch for $file" >&2
		exit 1
	}
done
echo "fetch: all sources verified in $cache"
