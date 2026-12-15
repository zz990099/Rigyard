#!/bin/sh
# Read-only project eligibility. jq is an example dependency, not a Rigyard requirement.
set -eu
test "$(uname -m)" = aarch64
test "$(id -u)" = 0
test -r /etc/robot/device-id
. /etc/os-release
test "$ID" = ubuntu
command -v jq >/dev/null
command -v systemctl >/dev/null
device_id=$(cat /etc/robot/device-id)
test -n "$device_id"
state=$(systemctl is-system-running 2>/dev/null || true)
app_version=unknown
if [ -r /opt/robot-app/current/VERSION ]; then
  app_version=$(cat /opt/robot-app/current/VERSION)
fi
jq -n --arg id "$device_id" --arg os "$ID" --arg version "$VERSION_ID" \
  --arg state "$state" --arg app "$app_version" \
  '{schema_version: 1, device_id: $id,
    metadata: {os: $os, os_version: $version, state: $state, app_version: $app}}'
