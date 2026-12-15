#!/bin/sh
# This changes /opt and a systemd unit. Run only on the intended example target.
set -eu
stage=$1
release=$2
run_id=$3
case "$release" in ''|*[!A-Za-z0-9_.-]*|.|..) exit 2 ;; esac
case "$run_id" in ''|*[!A-Za-z0-9_.-]*|.|..) exit 2 ;; esac
test "$(id -u)" = 0
cd "$stage"
sha256sum -c robot-app.tar.gz.sha256
digest=$(sha256sum robot-app.tar.gz)
digest=${digest%% *}
base=/opt/robot-app
mkdir -p "$base/releases"
release_dir=$base/releases/$release
if [ -d "$release_dir" ]; then
  test "$(cat "$release_dir/.artifact-sha256")" = "$digest"
else
  temporary=$base/releases/.new-$run_id
  mkdir "$temporary"
  tar -xzf "$stage/robot-app.tar.gz" -C "$temporary"
  test -f "$temporary/bin/app.sh"
  test -f "$temporary/config/robot-app.service"
  printf '%s\n' "$digest" > "$temporary/.artifact-sha256"
  mv "$temporary" "$release_dir"
fi
if systemctl cat robot-app.service >/dev/null 2>&1; then
  systemctl stop robot-app.service
fi
ln -s "$release_dir" "$base/.current-$run_id"
mv -Tf "$base/.current-$run_id" "$base/current"
install -m 0644 "$release_dir/config/robot-app.service" /etc/systemd/system/robot-app.service
systemctl daemon-reload
systemctl enable robot-app.service
systemctl restart robot-app.service
printf 'release=%s\nsha256=%s\n' "$release" "$digest" > "$stage/receipt.txt"
