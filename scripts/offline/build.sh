#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 ]]; then
    echo "Usage: $0 WHEEL OUTPUT_DIRECTORY SOURCE_COMMIT" >&2
    exit 2
fi

scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
wheel=$(realpath -- "$1")
output=$(realpath -m -- "$2")
commit=$3
arch=$(uname -m)
if [[ ! $commit =~ ^[0-9a-f]{40}$ ]]; then
    echo 'SOURCE_COMMIT must be a full Git commit SHA' >&2
    exit 2
fi
row=$(awk -v architecture="$arch" '$1 == architecture {print}' "$scripts/runtime.tsv")
if [[ -z $row ]]; then
    echo "Unsupported build architecture: $arch" >&2
    exit 2
fi
read -r _ python_version python_release python_sha python_url <<< "$row"
requirements="$scripts/requirements/$arch.txt"
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT

# The first download is the pinned interpreter. All wheel installation is local.
curl --fail --silent --show-error --location --retry 3 \
    --proto '=https' --proto-redir '=https' --output "$stage/python.tar.gz" "$python_url"
printf '%s  %s\n' "$python_sha" "$stage/python.tar.gz" | sha256sum --check --status
tar --extract --gzip --file "$stage/python.tar.gz" --directory "$stage" --no-same-owner
python="$stage/python/bin/python3"
"$python" -I -m pip --isolated --disable-pip-version-check download \
    --only-binary :all: --require-hashes --dest "$stage/wheels" -r "$requirements"
"$python" -I -m pip --isolated --disable-pip-version-check install \
    --ignore-installed --no-compile --no-index --only-binary :all: --require-hashes \
    --find-links "$stage/wheels" -r "$requirements"
"$python" -I -m pip --isolated --disable-pip-version-check install \
    --no-compile --no-index --only-binary :all: --no-deps "$wheel"
"$python" -I -m pip --isolated --disable-pip-version-check check
install -m 755 "$scripts/rigyard.sh.in" "$stage/python/bin/rigyard"

mkdir -p -- "$output"
version=$("$python" -IB "$scripts/package_runtime.py" \
    "$stage/python" "$output" "$commit" "$arch" "$python_version" "$python_release" \
    "$python_sha" "$requirements")
archive="$output/rigyard-$version-linux-$arch.tar.gz"
bash "$scripts/make_installer.sh" "$archive" "$output/rigyard-$version-linux-$arch.sh" "$version" "$arch"
