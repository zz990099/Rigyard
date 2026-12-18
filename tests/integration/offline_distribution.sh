#!/usr/bin/env bash
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
archive=$(realpath -- "$1")
installer=$(realpath -- "$2")
arch=$3
version=${archive##*/}
version=${version#rigyard-}
version=${version%-linux-*.tar.gz}
temp=$(mktemp -d)
trap 'rm -rf -- "$temp"' EXIT

base_path=/usr/bin:/bin
export USER=rigyard-test
if [[ $EUID == 0 ]] || PATH=$base_path command -v python3 >/dev/null; then
    echo 'This test must run as an unprivileged user without system Python' >&2
    exit 1
fi

must_fail() {
    local diagnostic=$1
    shift
    if "$@" > "$temp/failure.log" 2>&1; then
        echo "Unexpected success: $*" >&2
        return 1
    fi
    cat -- "$temp/failure.log"
    grep -F -- "$diagnostic" "$temp/failure.log" >/dev/null
}

tar -xzf "$archive" -C "$temp"
runtime="$temp/rigyard-$version"
cp -a "$repo/examples/robot-development" "$temp/project"
cd -- "$temp/project"
mkdir -p -- "$temp/incorrect-pythonpath"
echo 'raise SystemExit("Imported the wrong Rigyard")' > "$temp/incorrect-pythonpath/rigyard.py"
[[ $(PYTHONPATH="$temp/incorrect-pythonpath" "$runtime/bin/rigyard" --version) == "rigyard $version" ]]
"$runtime/bin/rigyard" --help >/dev/null
"$runtime/bin/python3" -IB -c 'import pydantic_core, yaml; assert yaml.safe_load("good: true")["good"]'
"$runtime/bin/rigyard" validate
"$runtime/bin/rigyard" init -f rigyard.yaml
"$runtime/bin/robot" validate
mv -- "$runtime" "$temp/new path"
runtime="$temp/new path"
"$runtime/bin/rigyard" validate
"$runtime/bin/rigyard" init -f rigyard.yaml
"$runtime/bin/robot" scene start nav2-tb3 --dry-run --non-interactive

# Use a previous-version fixture for the first offline release. It exercises the real
# interpreter and application packaging plus version selection across two installations.
old_version=0.0.0
old_root="$temp/rigyard-$old_version"
tar -xzf "$archive" -C "$temp"
mv -- "$temp/rigyard-$version" "$old_root"
sed -i "s/^__version__ = .*/__version__ = \"$old_version\"/" \
    "$old_root/lib/python3.12/site-packages/rigyard/version.py"
sed -i "s/\"version\": \"$version\"/\"version\": \"$old_version\"/" "$old_root/rigyard-build.json"
tar -czf "$temp/old.tar.gz" -C "$temp" "rigyard-$old_version"
rm -rf -- "$old_root"

# Install the old fixture, check failure recovery, then upgrade with the candidate.
export HOME="$temp/home with spaces"
unset XDG_DATA_HOME
mkdir -p -- "$HOME"
export PATH="$HOME/.local/bin:$base_path"
cli="$HOME/.local/bin/rigyard"
root="$HOME/.local/share/rigyard"
make_installer="$repo/scripts/offline/make_installer.sh"
bash "$make_installer" "$temp/old.tar.gz" "$temp/old.sh" "$old_version" "$arch"
bash "$temp/old.sh" --batch
[[ $(rigyard --version) == "rigyard $old_version" ]]
[[ ! -e $HOME/.bashrc ]]
rigyard init -f rigyard.yaml
old_alias="$root/versions/$old_version/bin/robot"

cp -- "$installer" "$temp/corrupt.sh"
truncate -s -1 "$temp/corrupt.sh"
must_fail 'Payload SHA-256 verification failed' bash "$temp/corrupt.sh" --batch

bad_version=0.0.1
mkdir -- "$temp/rigyard-$bad_version" "$temp/rigyard-$bad_version/bin"
printf '#!/bin/sh\necho rigyard 9.9.9\n' > "$temp/rigyard-$bad_version/bin/rigyard"
chmod +x "$temp/rigyard-$bad_version/bin/rigyard"
tar -czf "$temp/bad.tar.gz" -C "$temp" "rigyard-$bad_version"
bash "$make_installer" "$temp/bad.tar.gz" "$temp/bad.sh" "$bad_version" "$arch"
must_fail 'Staged Rigyard failed its version check' bash "$temp/bad.sh" --batch
[[ ! -e $root/versions/$bad_version && $(rigyard --version) == "rigyard $old_version" ]]

other_arch=x86_64
[[ $arch != x86_64 ]] || other_arch=aarch64
bash "$make_installer" "$temp/old.tar.gz" "$temp/wrong-architecture.sh" "$old_version" "$other_arch"
must_fail 'This installer requires' bash "$temp/wrong-architecture.sh" --batch

bash "$installer" --batch &
first=$!
bash "$installer" --batch &
second=$!
wait "$first"
wait "$second"
[[ $(rigyard --version) == "rigyard $version" ]]
[[ $(readlink -- "$root/current") == "versions/$version" ]]
[[ $(readlink -- "$cli") == "$root/current/bin/rigyard" ]]
[[ $(find "$root/versions" -mindepth 1 -maxdepth 1 -type d | wc -l) == 2 ]]
[[ -z $(find "$root" -maxdepth 1 -name '.install.*' -print -quit) ]]
[[ $(find "$HOME" -mindepth 1 -maxdepth 1 -printf '%f\n') == .local ]]
[[ $("$old_alias" --version) == "rigyard $old_version" ]]
rigyard validate

bash "$installer" --batch --rollback "$old_version"
[[ $(rigyard --version) == "rigyard $old_version" ]]
bash "$installer" --batch --rollback "$version"
[[ $(rigyard --version) == "rigyard $version" ]]

# A manually installed CLI must not be displaced.
export HOME="$temp/conflict-home"
mkdir -p -- "$HOME/.local/bin"
echo 'user-owned' > "$HOME/.local/bin/rigyard"
PATH="$base_path" must_fail 'Command already exists' bash "$installer" --batch
[[ $(< "$HOME/.local/bin/rigyard") == user-owned ]]

export HOME="$temp/path-home" XDG_DATA_HOME="$temp/data with spaces" PATH="$base_path"
mkdir -p -- "$HOME"
bash "$installer" --batch > "$temp/batch.log"
grep -F 'export PATH="$HOME/.local/bin:$PATH"' "$temp/batch.log" >/dev/null
[[ ! -e $HOME/.bashrc ]]
bash "$installer" --batch --modify-path
bash "$installer" --batch --modify-path
[[ $(grep -c '^# >>> rigyard offline PATH >>>$' "$HOME/.bashrc") == 1 ]]
. "$HOME/.bashrc"
[[ $(rigyard --version) == "rigyard $version" ]]
[[ -e $XDG_DATA_HOME/rigyard/current/bin/rigyard ]]

printf 'Verified Rigyard %s on %s, %s, %s\n' "$version" \
    "$(uname -m)" "$(getconf GNU_LIBC_VERSION)" "$(. /etc/os-release; echo "$PRETTY_NAME")"
