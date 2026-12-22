# Edge deployment

Deployments are a separate domain from container tasks and scenarios. They support native
applications, ROS install trees, Deb packages, systemd, Docker or mixed project scripts through
ADB USB or SSH/SCP. Docker is required only when your deployment actually calls it.

## Manifest and commands

```yaml
version: 3
metadata: {name: edge}
sources:
  deployments: config/deploy.yaml
```

```bash
rigyard deploy list
rigyard deploy run robot-app --target usb
rigyard deploy run robot-app --target lan --device robot-001 --non-interactive
rigyard deploy run robot-app --target usb --dry-run --non-interactive
rigyard resolve --target usb --non-interactive
```

The one-shot menu adds Deploy… with source, deployment, target profile, eligible device and
plan confirmation. Direct CLI run is the execution request and does not add a confirmation.
Multiple definitions with the same name require --source. Profiles are selected with --target,
an interactive choice, or the configured default_target in non-interactive mode. Only the
selected profile's prompts, environment values and script files are resolved.

The existing inline default+prompt, values file, RIGYARD_PARAM_* and --set mechanisms apply to
runtime prompt fields. Structural fields (transport, strategy, provider, names, step type) are
fixed. Template and path conventions follow [templates](../configuration/templates.md).
DEPLOY_RUN_ID is a generated, immutable per-run value for deployment templates only. An unresolved
discovery target remains a symbolic preview: dry-run/validate/resolve do not browse, connect, probe,
transfer, restart or create execution logs. A preview is not an executable bound plan.

## Definition

```yaml
robot-app:
  default_target: local-network
  targets:
    local-network:
      transport: ssh
      host: robot.local
      user: root
  defaults: {timeout_seconds: 120}
  steps:
    - id: upload
      type: upload
      source: ${SOURCE_DIR}/dist/release.tar.gz
      destination: /var/tmp/release.tar.gz
    - id: install
      type: script
      path: ${SOURCE_DIR}/scripts/install.sh
      args: [/var/tmp/release.tar.gz]
      timeout_seconds: 300
```

See [devices](devices.md) for discovery, script selection and connection fields.

## Selected device templates

Use the same device for every step. For example, add these steps to an SSH deployment
using [mDNS discovery](devices.md) that announces a port:

```yaml
steps:
  - id: package
    type: local
    command: [bash, "${SOURCE_DIR}/package.sh", "--host", "${DEPLOY_TARGET_ADDRESS}"]
    environment:
      DEVICE_PORT: "${DEPLOY_TARGET_PORT}"
  - id: verify
    type: script
    path: "${SOURCE_DIR}/verify.sh"
    args: ["${DEPLOY_TARGET_ADDRESS}", "${DEPLOY_TARGET_PORT}"]
```

Selecting `192.0.2.2:2202` passes `--host 192.0.2.2` and `DEVICE_PORT=2202` to the
local script. The remote script receives `192.0.2.2` and `2202` as separate arguments.
Use quoted positional parameters or environment values in shell scripts. Never insert
discovered data into shell source such as a `sh -c` program.

| Expression | Value |
| --- | --- |
| `${DEPLOY_TARGET_ADDRESS}` | Selected address, fixed SSH host/alias or ADB serial |
| `${DEPLOY_TARGET_PORT}` | Endpoint port as decimal text, when supplied |
| `${DEPLOY_TARGET_TRANSPORT}` | `ssh` or `adb` |
| `${DEPLOY_TARGET_USER}` | Explicitly configured SSH user |
| `${DEPLOY_TARGET_DEVICE_ID}` | Device ID returned by a successful selection script |
| `${DEPLOY_TARGET_CANDIDATE_ID}` | Selected candidate identifier |
| `${DEPLOY_TARGET_INTERFACE}` | Discovery interface, when available |
| `${DEPLOY_TARGET_HOST_KEY_ALIAS}` | Endpoint SSH host key alias, when available |

These names take precedence over same-named global variables in deployments.
Use them only in `command` arguments after the executable for `local`, `run` and
`wait_ready`, in `script.args`, and in environment values on these four step types.
Target configuration, probes, paths, interpreters and script contents cannot use them.
Use `$${DEPLOY_TARGET_ADDRESS}` for literal text.

Dry runs preserve references. Selecting a device (including via `--candidate` or
`--device`) resolves them before any deployment step runs. Missing referenced values
stop the entire plan at binding, including an omitted SSH port. Rigyard never assumes
port 22. For a deployment shared with USB, use only fields available on that target.
The menu and `plan.json` show bound step values. Avoid passing secrets in these fields.

## Steps

| Type | Required fields | Semantics |
| --- | --- | --- |
| local | command | Workstation argv; optional cwd/environment |
| run | command | Target command argv; optional absolute cwd/environment |
| script | path | Host script frozen during preparation; interpreter defaults to /bin/sh; optional args/cwd/environment |
| upload | source, destination | One host regular file to an absolute target file path |
| download | source, destination | One absolute target regular file to a host file path |
| wait_ready | optional command | Wait for connection and, if provided, application command status 0 |
| reboot | — | Request Linux reboot, observe changed boot_id, recheck selected identity |

Default timeout is 120 seconds, with positive per-step timeout_seconds overrides; wait_ready
interval_seconds defaults to 2. Commands are arrays. Pipes/redirection require an explicit shell,
e.g. `command: [/bin/sh, -c, '...']`. Project script bodies are literal and use positional arguments
or environment variables instead of Rigyard interpolation. No implicit ROS setup is sourced.

Host relative paths resolve against the definition's SOURCE_DIR. Remote paths remain remote and
must be absolute; remote ~ is not expanded. Upload/download use exact file paths, reject directory
and symlink sources, and do not imply recursive synchronization or ownership preservation. Transfers
stage a temporary file then replace the final file. Remote finalization uses GNU-compatible mv -T;
unsupported systems fail explicitly. Local download parent directories are created automatically;
remote upload parents should be prepared by a run step. Package directory trees as archives.

## Failure and records

The target is rechecked before even the first local step. Business steps run sequentially on one
fixed endpoint. Nonzero status, timeout or transfer failure stops all later steps. Installation
is never retried automatically; timeout/disconnect may leave remote state unknown. Readiness probes
alone repeat within their deadline. Reboot does not treat an arbitrary disconnect as proof of
success: it requires a changed /proc/sys/kernel/random/boot_id, the same endpoint authentication and
any configured device_id check. Install-time changes must not invalidate your read-only probe's
management eligibility; use readiness steps for post-install application checks.

Scripts are read and hashed once. Existing upload artifacts are hashed during planning and checked
again before transfer. Artifacts produced by a local step are hashed at upload time and marked as
unresolved inputs in previews. Project scripts are responsible for idempotence, version layout,
permissions, service management and any rollback. No generic rollback, --resume, runtime output
variables, device batching, cross-device transaction or runtime ADB-to-SSH switch is provided.

Logs default to `WORKSPACE_ROOT/rigyard_logs/deployments/<deployment>/<run-id>/` and include discovery,
plan, preflight, events, per-step stdout/stderr and final result JSON. Sensitive values should not
be placed in script output or general template strings; authentication uses local key paths rather
than copying key contents. Run cancellation reaps local child processes but cannot guarantee that a
remote process has stopped. Cleanup failure remains a failure even after successful installation;
records preserve which steps really completed.

Exit codes retain the existing convention: 0 success/complete discovery/preview, 2 configuration or
usage, 3 resolution/selection, 4 provider or execution error. Per-candidate rejection details retain
original statuses; a complete scan with zero eligible candidates is a successful discovery, while
attempting to deploy without an eligible selection is an error.

The [edge example](../../examples/edge-deployment/) includes package creation, native installation,
script filtering, a systemd unit, checksum verification and receipt download. Physical USB hardware,
real reboot and production service readiness require on-device acceptance in the actual environment.

## External connection checks and interactive scripts

Choose `connection_check: external` when a local deployment script manages SSH
authentication and every deployment action. An SSH target can use mDNS with manual selection
or an explicit `host` (a fixed value or a runtime input prompt). Rigyard binds the endpoint
without opening an SSH connection or running a remote probe. All steps must be `local`.
Set credentials, identity files, SSH client configuration and host key policy in the script.
Use `--candidate` to select a discovered endpoint in a non-interactive run. An explicit
`host` already selects the endpoint. Set `port` when a script requires `${DEPLOY_TARGET_PORT}`
and the target uses an explicit `host`.

```yaml
targets:
  lan:
    transport: ssh
    connection_check: external
    user: robot
    discovery:
      provider: mdns
steps:
  - id: deploy
    type: local
    terminal: inherit
    timeout_seconds: 600
    command:
      - bash
      - "${SOURCE_DIR}/run-steps.sh"
      - --host
      - "${DEPLOY_TARGET_ADDRESS}"
      - --port
      - "${DEPLOY_TARGET_PORT}"
      - --user
      - "${DEPLOY_TARGET_USER}"
```

`terminal: inherit` gives a local step the caller's foreground controlling
terminal so the script can prompt through standard input or `/dev/tty`. Run
from a foreground terminal without `--non-interactive`. The step timeout
includes time spent waiting for input. The run record captures exit status,
duration and whether preflight was delegated. Terminal I/O is not copied
into per-step log files. An interrupted, timed-out or suspended foreground
step is cleaned up and the terminal is restored. Sending `SIGTERM` to the
Rigyard CLI during an interactive step also stops the step and restores the terminal.

`terminal: pipe` is the default for local steps and preserves captured output.
Use it for automation where the script already has its credentials.
`connection_check: rigyard` is the default and retains managed SSH or ADB
preflight. The two options can be set independently.
