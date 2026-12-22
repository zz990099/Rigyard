# CLI reference

## Global entry point

```text
rigyard [--version] [-f PATH] [--values PATH] [--color MODE] COMMAND
```

| Option | Description |
| --- | --- |
| `--version` | Print the installed version |
| `-f, --config PATH` | Select the root manifest and override workspace initialization |
| `--values PATH` | Runtime values file used by the interactive menu |
| `--color auto\|always\|never` | Output color mode; default is `auto` |

With no command, Rigyard opens the one-shot interactive menu. When stdin is not a terminal, it prints help and returns 2.

## Configuration commands

```bash
rigyard validate
rigyard context
rigyard inspect [--format json|yaml]
rigyard resolve [--values FILE] [--set PATH=VALUE] \
  [--non-interactive] [--with-sources] [--format json|yaml]
```

- `validate` checks all configuration and template syntax.
- `context` shows why a manifest was selected and lists every loaded source file.
- `inspect` lists inline runtime parameters.
- `resolve` resolves all runtime parameters; `--with-sources` includes value origins.

## Feature commands

```bash
rigyard image build NAME [resolution options]
rigyard container create NAME [--dry-run] [resolution options]
rigyard build NAME [--dry-run] [resolution options]
rigyard test run NAME [--dry-run] [resolution options]
rigyard test report NAME [--dry-run] [resolution options]
rigyard task run NAME [--dry-run] [resolution options]
rigyard scene ACTION SCENE [PROFILE] [scene options] [resolution options]
```

Common resolution options:

| Option | Description |
| --- | --- |
| `--source PATH` | Select a source when duplicate names exist |
| `--values PATH` | Values YAML for this operation |
| `--set PATH=VALUE` | Override one runtime value; repeatable |
| `--non-interactive` | Disable prompts and fail on missing values |

`image build` executes directly and currently has no `--dry-run`. Container creation, project builds, test actions, custom tasks, and scenario start support plan previews. Test and task commands stream user-defined stdout and stderr unchanged; Rigyard does not parse or format their output.

Project builds, test actions, custom tasks, and container lifecycle hooks run in a tracked
container process group. Interrupting Rigyard or reaching the configured timeout first sends
`SIGTERM`, then uses `SIGKILL` if the group does not stop within the grace period.

Scenario actions:

| Action | Additional options |
| --- | --- |
| `start` | `--instance NAME`, `--dry-run`, `--no-attach` |
| `stop` | Complete scenario cleanup; rejects `--instance` |
| `status` | `--instance NAME` |
| `attach` | `--instance NAME`, `--group GROUP` |
| `logs` | `--instance NAME`, `--group GROUP`, `--follow` |

`--instance` is repeatable for start and status; attach and logs select one instance.
`scene stop` stops the selected executor and cleans up its existing containers or Compose project.
`scene down` has been removed. Use `rigyard COMMAND --help` for the exact parser surface.

## Workspace initialization

```bash
rigyard init -f PATH [--force] [--alias NAME | --no-alias]
```

The command validates the configuration and writes `.rigyard/context.yaml` in the current directory.
Resolution order is explicit `--config`, the nearest current-or-parent workspace binding, then
current-directory `rigyard.yaml`. This makes a workspace available throughout its directory tree;
the nearest binding wins when workspaces are nested.

When the manifest is inside the workspace, the binding records a relative path so the same checkout can use different host and container mount roots. Rebinding the same configuration is idempotent; changing it requires `--force`.

The optional `workspace.command_alias` manifest field creates an executable wrapper in Rigyard's
installation command directory. `--alias NAME` overrides that value, while `--no-alias` disables it
for one initialization:

```bash
rigyard init -f src/robot/.rigyard/rigyard.yaml
robot build native
```

## Command aliases

```bash
rigyard alias add NAME [--force]
rigyard alias list
rigyard alias remove [NAME]
```

Adding, listing, and removing an alias by name work in any directory, including one with
no project or an invalid workspace binding. `rigyard alias remove` without a name uses
the active project's `workspace.command_alias` and requires valid project configuration.

The wrapper invokes the interpreter running Rigyard without embedding a workspace or configuration
path; every invocation discovers the nearest workspace from its current directory. The same alias
can therefore be shared by multiple workspaces using the same Rigyard installation. Creating the
same alias is idempotent, and a legacy Rigyard alias is automatically upgraded. The optional
workspace defaults and `init --alias` use the same implementation.

Rigyard uses its installation's scripts directory, including the user command directory for a user
installation. It does not modify `PATH`; the printed command directory must be on `PATH` to invoke
an alias by name. If that directory is not writable, initialize with `--no-alias`. Unmanaged files
and symbolic links remain protected unless `--force` explicitly replaces them during creation.
Directories and special files are never replaced. Alias names start with a letter and may contain
up to 63 letters, digits, underscores or hyphens. The core command name `rigyard` is reserved.

Listing scans only the current installation's command directory for recognized Rigyard-managed
regular files and sorts the results by name. Removal is idempotent and only accepts a regular file
carrying a recognized Rigyard marker. It refuses unrelated files and symbolic links. Removing a
shared alias makes that command unavailable to every workspace using the same Rigyard installation
and alias name.

## Interactive menu

The menu offers Build image, Create container, Build project, Test actions for Run and Show results, configuration-enabled custom Tasks, and Scene actions for Start, Stop, and Autostart. The process exits after one successful, failed, or cancelled action. Menu and direct CLI paths use the same application use cases.

Plan confirmation defaults to `[Y/n]`. Removing and recreating an existing container is the only confirmation that defaults to `[y/N]`.

## Output color

`--color=auto` uses color only when the output stream is a terminal. `NO_COLOR`, `TERM=dumb`, and `--color=never` disable it for CI and redirected logs.


## Scene autostart

`rigyard scene autostart enable|disable|status SCENE [PROFILE]` manages systemd boot registration.
Enable/disable change the boot setting only; add `--now` for immediate start/stop. Enable supports
`--dry-run`, `--source` and the existing runtime-value options. Disable/status also accept `--unit`
for registrations whose original YAML has been removed. See [autostart](../features/autostart.md).

## Devices and deployment

See [device discovery](../features/devices.md) and [edge deployment](../features/deployments.md).
`device discover --provider adb-usb|mdns` enumerates without a manifest;
`device discover --deployment NAME --target PROFILE` applies project filtering.
`deploy list` lists definitions. `deploy run NAME --target PROFILE` executes on an explicit
selection; use `--device ID` for script strategy or `--candidate ID` for manual discovery.
Both modes support the existing resolution options and source disambiguation.
`--dry-run` is an offline preview, and `resolve --target PROFILE` resolves only that profile.
