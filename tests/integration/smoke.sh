#!/usr/bin/env bash
# Exercise an installed Rigyard wheel against a real Docker daemon and tmux.

set -Eeuo pipefail

project_template="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/project" && pwd -P)"
scratch_dir="$(mktemp -d)"
project="$scratch_dir/project"
cp -R -- "$project_template" "$project"
mkdir -p "$scratch_dir/tmux"
export TMUX_TMPDIR="$scratch_dir/tmux"
rigyard_bin="${RIGYARD_BIN:-rigyard}"

cleanup() {
    status=$?
    trap - EXIT
    (
        cd -- "$project"
        "$rigyard_bin" scene stop existing ci >/dev/null 2>&1 || true
        "$rigyard_bin" scene stop compose ci >/dev/null 2>&1 || true
    )
    tmux kill-server >/dev/null 2>&1 || true
    docker compose -f "$project/compose.yaml" -p rigyard-ci-smoke-compose \
        down --remove-orphans >/dev/null 2>&1 || true
    docker rm -f rigyard-ci-smoke >/dev/null 2>&1 || true
    docker rm -f rigyard-ci-smoke-hook-failure >/dev/null 2>&1 || true
    docker image rm rigyard/ci-smoke:local >/dev/null 2>&1 || true
    rm -rf -- "$scratch_dir"
    exit "$status"
}
trap cleanup EXIT

cd -- "$project"
"$rigyard_bin" validate
"$rigyard_bin" image build smoke --non-interactive
python3 "$project_template/../image_proxy.py" "$rigyard_bin"
"$rigyard_bin" container create smoke --non-interactive
docker exec rigyard-ci-smoke test -f /tmp/rigyard-hook-verified

# A failing stdin-fed hook must fail creation, retain the container, and stop later hooks.
if "$rigyard_bin" container create smoke-hook-failure --non-interactive \
    >"$scratch_dir/hook-failure.log" 2>&1; then
    printf 'A failing lifecycle hook was incorrectly reported as successful.\n' >&2
    exit 1
fi
grep -q 'exit 37: expected hook failure' "$scratch_dir/hook-failure.log"
grep -q 'the container was kept for diagnosis' "$scratch_dir/hook-failure.log"
[[ "$(docker inspect --format '{{.State.Running}}' rigyard-ci-smoke-hook-failure)" == true ]]
docker exec rigyard-ci-smoke-hook-failure test ! -e /tmp/rigyard-hook-ready

"$rigyard_bin" build smoke --non-interactive
"$rigyard_bin" test run smoke --non-interactive
"$rigyard_bin" test report smoke --non-interactive
"$rigyard_bin" task run smoke --non-interactive

# Build/test/task should recover a stopped container when start_container is enabled.
docker stop rigyard-ci-smoke >/dev/null
"$rigyard_bin" task run smoke --non-interactive
[[ "$(docker inspect --format '{{.State.Running}}' rigyard-ci-smoke)" == true ]]

"$rigyard_bin" scene start existing ci --no-attach --non-interactive
for attempt in {1..10}; do
    if "$rigyard_bin" scene logs existing ci --instance app --group main |
        grep -q scenario-ready; then
        break
    fi
    if [[ "$attempt" == 10 ]]; then
        printf 'The existing-container scenario produced no output.\n' >&2
        exit 1
    fi
    sleep 1
done
"$rigyard_bin" scene stop existing ci --non-interactive
[[ "$(docker inspect --format '{{.State.Running}}' rigyard-ci-smoke)" == false ]]

docker compose version
"$rigyard_bin" scene start compose ci --no-attach --non-interactive
"$rigyard_bin" scene status compose ci --non-interactive
"$rigyard_bin" scene stop compose ci --non-interactive
[[ -z "$(docker ps -aq --filter label=com.docker.compose.project=rigyard-ci-smoke-compose)" ]]
[[ -z "$(docker network ls -q --filter label=com.docker.compose.project=rigyard-ci-smoke-compose)" ]]
[[ -z "$(find .rigyard/runs -name '*.json' -print -quit)" ]]
bash "$project_template/../autostart.sh" "$project" "$rigyard_bin"
printf 'Docker and tmux smoke test passed.\n'
