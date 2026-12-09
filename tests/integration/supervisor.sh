#!/usr/bin/env bash
# Exercise the installed Rigyard and a real host Supervisor with Docker and systemd.
set -Eeuo pipefail

rigyard_bin="${RIGYARD_BIN:-rigyard}"
workspace="$(mktemp -d)"
container="rigyard-ci-supervisor-${BASHPID}"
project="rigyard-ci-supervisor-${BASHPID}"
units=()
cleanup() {
    code=$?
    trap - EXIT
    if (( code != 0 )); then
        for unit in "${units[@]}"; do
            sudo journalctl -u "$unit" --no-pager -n 80 || true
        done
        if [[ -d "$workspace/rigyard_logs" ]]; then
            find "$workspace/rigyard_logs" -name '*.log' -exec tail -n 60 -v {} + || true
        fi
    fi
    for unit in "${units[@]}"; do
        sudo systemctl disable --now "$unit" || true
        sudo rm -f -- "/etc/systemd/system/$unit"
    done
    sudo systemctl daemon-reload || true
    for scene in existing compose; do
        "$rigyard_bin" scene stop "$scene" deployment --non-interactive >/dev/null 2>&1 || true
    done
    docker rm -f "$container" >/dev/null 2>&1 || true
    docker compose -p "$project" down --remove-orphans >/dev/null 2>&1 || true
    rm -rf -- "$workspace"
    exit "$code"
}
trap cleanup EXIT

cd -- "$workspace"
cat > rigyard.yaml <<'YAML'
version: 3
metadata: {name: supervisor-integration}
sources: {scenarios: scenes.yaml}
YAML
cat > compose.yaml <<'YAML'
services:
  app:
    image: ubuntu:22.04
    command: [sleep, "600"]
YAML
cat > scenes.yaml <<YAML
existing:
  instances:
    app:
      container: $container
      groups:
        restarting:
          command: [sh, -c, 'echo restarting; sleep 3; exit 23']
        expected:
          command: [sh, -c, 'echo expected; sleep 3; exit 42']
        guarded:
          command: [sh, -c, 'echo guarded; sleep 300 & wait', rigyard-ci-guarded]
        main:
          command: [sh, -c, 'echo ready; sleep 300 & wait']
          supervisor: {autorestart: false}
  profiles:
    deployment:
      executor: supervisor
      supervisor: {autorestart: unexpected, start_retries: 1, exit_codes: [0, 42]}
compose:
  compose: {file: compose.yaml, project_name: $project}
  instances:
    app:
      service: app
      groups:
        main:
          command: [sh, -c, 'echo ready; sleep 300 & wait']
    secondary:
      service: app
      groups:
        main:
          command: [sh, -c, 'echo second; sleep 300 & wait']
  profiles:
    deployment: {executor: supervisor}
YAML
docker run -d --name "$container" ubuntu:22.04 sleep 600
docker exec "$container" /bin/sh -c '! command -v python3 >/dev/null && command -v flock && command -v setsid'

"$rigyard_bin" scene start existing deployment --non-interactive
"$rigyard_bin" scene status existing deployment | grep -q 'app/main RUNNING'
for attempt in {1..12}; do
    lines="$("$rigyard_bin" scene logs existing deployment --group restarting | grep -c '^restarting$' || true)"
    if [[ "$lines" -ge 2 ]]; then
        break
    fi
    sleep 1
done
[[ "$lines" -ge 2 ]]
[[ "$("$rigyard_bin" scene logs existing deployment --group expected | grep -c '^expected$')" == 1 ]]

# Sever a Docker client while its workload is still live. A restart may only
# create a new worker once the previous one has disappeared.
record=(.rigyard/runs/*.json)
key="$(basename "${record[0]}" .json)"
supervisor_config="/tmp/rigyard-supervisor-$(id -u)/${key:0:32}/supervisord.ini"
launcher="$(supervisorctl -c "$supervisor_config" pid app:guarded)"
docker_client="$(ps --ppid "$launcher" -o pid= | xargs)"
[[ "$docker_client" =~ ^[0-9]+$ ]]
kill -KILL "$docker_client"
sleep 3
active_guarded="$(
    docker exec "$container" /bin/sh -c '
        for entry in /proc/[0-9]*/cmdline; do
            { tr "\000" "\n" <"$entry"; } 2>/dev/null |
                awk "END { if (NR == 4 && \$0 == \"rigyard-ci-guarded\") print \"worker\" }"
        done
    ' | awk 'END { print NR }'
)"
[[ "$active_guarded" -le 1 ]]
"$rigyard_bin" scene stop existing deployment
[[ "$(docker inspect --format '{{.State.Running}}' "$container")" == false ]]
"$rigyard_bin" scene logs existing deployment --group main | grep -q ready
[[ -d "$workspace/rigyard_logs/existing" ]]

"$rigyard_bin" scene start compose deployment --non-interactive
"$rigyard_bin" scene start compose deployment --instance secondary --non-interactive
"$rigyard_bin" scene status compose deployment | grep -q 'app/main RUNNING'
"$rigyard_bin" scene status compose deployment | grep -q 'secondary/main RUNNING'
"$rigyard_bin" scene stop compose deployment
[[ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ]]

register() {
    local scene="$1"
    local dryrun
    dryrun="$("$rigyard_bin" scene autostart enable "$scene" deployment --non-interactive --dry-run)"
    unit="$(python3 -c 'import json,sys; print(json.loads(sys.stdin.readline().split("v1 ",1)[1])["unit"])' <<< "$dryrun")"
    units+=("$unit")
}
for scene in existing compose; do
    register "$scene"
    "$rigyard_bin" scene autostart enable "$scene" deployment --non-interactive --now
    systemctl is-active --quiet "$unit"
    "$rigyard_bin" scene autostart status "$scene" deployment | grep -q 'app/main RUNNING'
    mv scenes.yaml scenes.saved
    "$rigyard_bin" scene autostart disable --unit "$unit" --now
    mv scenes.saved scenes.yaml
    if systemctl is-active --quiet "$unit"; then
        exit 1
    fi
    "$rigyard_bin" scene logs "$scene" deployment --instance app --group main | grep -q ready
done

# Start failure must be visible in systemd while logs survive ExecStopPost.
sed -i "s/echo ready; sleep 300 \& wait/echo expected-start-failure; exit 37/" scenes.yaml
register existing
if "$rigyard_bin" scene autostart enable existing deployment --non-interactive --now; then
    printf 'Supervisor reported a failed boot scene as successful.\n' >&2
    exit 1
fi
[[ "$(systemctl show "$unit" --property=Result --value)" != success ]]
[[ "$(docker inspect --format '{{.State.Running}}' "$container")" == false ]]
"$rigyard_bin" scene logs existing deployment --instance app --group main | grep -q expected-start-failure
printf 'Supervisor Docker and systemd smoke test passed.\n'
