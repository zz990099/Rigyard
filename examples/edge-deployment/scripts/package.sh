#!/bin/sh
set -eu
base=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
mkdir -p "$base/dist"
tar -czf "$base/dist/robot-app.tar.gz" -C "$base/payload" .
cd "$base/dist"
sha256sum robot-app.tar.gz > robot-app.tar.gz.sha256
