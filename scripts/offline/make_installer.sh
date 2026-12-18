#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 4 ]]; then
    echo "Usage: $0 ARCHIVE OUTPUT VERSION ARCHITECTURE" >&2
    exit 2
fi
archive=$1 output=$2 version=$3 arch=$4
[[ $version =~ ^[0-9][0-9A-Za-z.+-]*$ ]]
[[ $arch == x86_64 || $arch == aarch64 ]]
scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
digest=$(sha256sum < "$archive")
digest=${digest%% *}
size=$(stat -c '%s' -- "$archive")
tmp=$(mktemp -- "$(dirname -- "$output")/.installer.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
sed -e "s/@VERSION@/$version/g" -e "s/@ARCH@/$arch/g" \
    -e "s/@SHA256@/$digest/g" -e "s/@SIZE@/$size/g" "$scripts/installer.sh.in" > "$tmp"
cat -- "$archive" >> "$tmp"
chmod 755 "$tmp"
mv -fT -- "$tmp" "$output"
