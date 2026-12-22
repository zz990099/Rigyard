# Changelog

This file records notable user-facing changes. Releases use semantic versioning and group entries under Added, Changed, Fixed, and Breaking Changes.

## Unreleased

## 1.7.2 - 2026-12-22

### Changed

- **External deployment endpoints.** `connection_check: external` accepts
  explicit and prompted SSH hosts alongside mDNS discovery. All three paths
  pass the selected endpoint to local project scripts without Rigyard opening
  the deployment connection. See [#41](https://github.com/zz990099/Rigyard/pull/41).
- `device discover --deployment` prepares the selected target and optional selection
  probe. Preparing deployment steps is part of `deploy run`.
- The CLI and deployment menu share the run flow and both stream captured step output.

### Fixed

- Reject symbolic-link upload sources during planning and before transfer.
  Local steps can still generate a missing upload artifact during deployment.
  See [#39](https://github.com/zz990099/Rigyard/pull/39).
- Retry a transient disconnect during reboot verification within the existing
  deadline while still rejecting a host or device identity mismatch.
  See [#40](https://github.com/zz990099/Rigyard/pull/40).
- Record a definite local command failure as failed, including exit status 255.
  A `SIGTERM` sent to Rigyard during an interactive local step now stops the
  foreground process group and restores the terminal.
  See [#42](https://github.com/zz990099/Rigyard/pull/42).

### Upgrade notes

- Existing deployments need no configuration migration. External connection
  checks still require manual SSH selection and an all-local deployment.
- Interactive steps still require a foreground terminal. Specify `port` for
  an explicit SSH host if its script reads `${DEPLOY_TARGET_PORT}`.
- See [External connection checks and interactive scripts](docs/features/deployments.md#external-connection-checks-and-interactive-scripts)
  for configuration examples.

## 1.7.1 - 2026-12-22

### Added

- **External deployment connection checks.** Use `connection_check: external` to
  select an mDNS-discovered SSH endpoint and pass the selected address, port and
  configured user to local deployment steps. The project script owns SSH
  authentication, host key verification and deployment actions.
- **Interactive local deployment steps.** Set `terminal: inherit` to give a local
  step the caller's foreground terminal for password prompts and other input.
  Rigyard records step outcomes and restores the terminal on exit without
  recording the terminal session.

### Upgrade notes

- Existing deployments retain managed preflight and captured local output by default.
- External connection checks require manual selection and an all-local deployment.
  Interactive local steps require a foreground terminal. Use the default pipe
  mode for unattended execution.
- See the [deployment guide](docs/features/deployments.md#external-connection-checks-and-interactive-scripts)
  for an example, and [#37](https://github.com/zz990099/Rigyard/pull/37) for the implementation.

## 1.7.0 - 2026-12-22

### Added

- **Selected device templates for deployments.** Pass the selected endpoint address, port,
  transport, user, device ID, candidate ID, interface and SSH host key alias to commands and
  scripts through `${DEPLOY_TARGET_*}` expressions in step arguments and environment values.
  Use the same expressions for mDNS-discovered, explicitly configured SSH and ADB targets
  when the corresponding values are available. See the
  [deployment guide](docs/features/deployments.md#selected-device-templates) and
  [#33](https://github.com/zz990099/Rigyard/pull/33).

### Changed

- Device selection lists show endpoint ports when available.
- Deployment parameters are resolved in two stages while reusing the existing prompt and
  template mechanisms. Offline previews preserve device references, and execution plans
  bind them to the selected eligible target before running any step.
- The deployment menu and run records display the final bound step values.

### Upgrade notes

- Existing deployment configurations remain compatible. No new runtime dependencies or
  schema migration are required.
- Device template references are optional. A referenced value that is unavailable on the
  selected target stops deployment before any step executes.
- When upgrading a versioned offline installation, recreate aliases in the new runtime
  with `rigyard alias add NAME` and re-register affected systemd scenes before removing
  the older runtime.

## 1.6.0 - 2026-12-22

### Added

- **Project-independent command aliases.** Use `rigyard alias add NAME [--force]` to create
  a custom command and `rigyard alias list` to inspect aliases in the current installation.
  A project or initialized workspace is unnecessary for either operation. Generated commands
  continue to discover the active project at runtime and can be shared across workspaces.
  See the [CLI reference](docs/reference/cli.md#command-aliases) and
  [#31](https://github.com/zz990099/Rigyard/pull/31).

### Changed

- Workspace initialization and standalone alias commands share the same implementation.
  Existing manifest defaults, CLI overrides, and the project configuration resolution order
  are preserved.

### Fixed

- `rigyard alias remove NAME` works without a valid project or workspace. Omitting the name
  still selects the alias declared in the active project's manifest.
- Alias operations safely handle unrelated binary files, symbolic links, and special files.

### Upgrade notes

- Existing aliases and workspace bindings remain compatible. No configuration migration or new
  runtime dependencies are required.
- When upgrading a versioned offline installation, recreate aliases in the new runtime with
  `rigyard alias add NAME` and re-register affected systemd scenes before removing the older runtime.

## 1.5.0 - 2026-12-18

### Added

- **Configuration-driven edge deployments over ADB USB and SSH/SCP.** Run a YAML-defined
  workflow from `rigyard deploy` or the Deploy menu. Steps cover local and remote commands,
  scripts, uploads, downloads, readiness checks, and reboot. Deployment previews work offline,
  and execution records per-step logs and exit statuses. See the
  [deployment guide](docs/features/deployments.md), [edge example](examples/edge-deployment/),
  and [#28](https://github.com/zz990099/Rigyard/pull/28).
- **Device discovery and script-based selection.** Enumerate ADB USB devices or discover SSH
  endpoints through Avahi DNS-SD. Project-provided scripts can filter candidates and report
  device identity, version, and status. Choose the target explicitly for discovered devices.
  Rigyard rechecks the selected target before executing deployment steps. See the
  [device guide](docs/features/devices.md) and [#28](https://github.com/zz990099/Rigyard/pull/28).
- **Offline Ubuntu distributions.** Portable archives and self-extracting installers bundle
  Python and Rigyard dependencies for Ubuntu 20.04, 22.04, and 24.04 on x86_64 and aarch64.
  The installer supports user-level installation, atomic upgrades, and rollback. The offline
  release workflow attaches the tested files, SHA-256 checksums, and a verification report.
  See the [installation guide](docs/installation.md#offline-on-ubuntu) and
  [#29](https://github.com/zz990099/Rigyard/pull/29).

### Upgrade notes

- The offline installer switches the main `rigyard` command. To move project aliases and
  systemd autostart registrations to the new runtime, rerun `rigyard init -f <manifest>` and
  re-register the affected scenes before removing the older runtime.

## 1.4.0 - 2026-12-10

### Added

- **Supervisor scene executor.** Select `executor: supervisor` for headless scenes
  in existing Docker containers or Compose services, including systemd autostart.
  Configure automatic restart, startup retries, accepted exit codes, stop signals,
  and per-group overrides. Rotating logs default to `${WORKSPACE_ROOT}/rigyard_logs`.
  The container launcher uses `/bin/sh` and Linux utilities and runs without Python.
  See the [scenario guide](docs/features/scenarios.md) and
  [#25](https://github.com/zz990099/Rigyard/pull/25).
- Reusable YAML fragments in scenario sources through top-level `x-*` entries.
  Anchors and merges resolve before these entries are excluded from scene catalogs
  and directory validation. The prefix is reserved at the root of scenario files.
  See [Reusable YAML fragments](docs/features/scenarios.md#reusable-yaml-fragments)
  and [#26](https://github.com/zz990099/Rigyard/pull/26).

### Changed

- Validate the release wheel with the Supervisor Docker/systemd smoke test before
  publishing to PyPI, alongside the existing tmux and Compose integration checks.

### Upgrade notes

- Install `supervisord` on the host for Supervisor scenes. Containers need `/bin/sh`,
  `util-linux` utilities including `flock` and `setsid`, standard Linux utilities,
  and writable `/tmp`.
- Register scene autostart again after switching a profile's executor.
- Top-level `x-*` names in scenario source files are now reserved for reusable
  fragments. Rename any existing scene whose name starts with lowercase `x-`.
  YAML anchors apply within each document.

## 1.3.0 - 2026-12-07

### Added

- **Proxy for selected image build layers.** Set `build_proxy.only_layers` to a list of layer
  names. The existing proxy switch enables the proxy arguments and build network together for
  the selected layers. Omit the field to keep applying an enabled proxy to every layer.
  See the [image build guide](docs/features/images.md#optional-host-build-proxy) and
  [#23](https://github.com/zz990099/Rigyard/pull/23).

## 1.2.1 - 2026-12-04

### Added

- **Scene → Stop scene → Stop all** stops the current project's listed runs in menu order,
  including runs marked **Cleanup pending**. Press Enter at the single `[Y/n]` prompt to
  confirm, or enter `n` to cancel.
- Batch stop reports each result and continues after an individual failure. Rigyard prints
  the totals and exits with code `4` if any listed run fails to stop.

## 1.2.0 - 2026-12-03

### Added

- Request all GPUs when creating a container with `gpus` or `gpu.enabled`. Both accept
  a fixed value or a confirmation prompt. The `gpu` block can also set NVIDIA driver
  capabilities or other environment variables when GPU access is enabled.

### Changed

- **Scene → Stop scene** lists recorded runs for the current project. Select a run directly
  to preview its cleanup targets, including failed runs and runs whose tmux session exited before cleanup.
- Replace bootstrap installation with standard PyPI and source installation commands.
  Refresh the README and the ROS Jazzy / Nav2 TurtleBot3 example.
- Install command aliases beside the running Rigyard installation, including user installs,
  without requiring shell activation.

### Fixed

- Preserve YAML merge precedence when anchors are reused, including on PyYAML 6.0.4.
  Explicit keys override inherited values, and earlier entries win in merge sequences.
- Skip GPU-only environment template expansion and host variable lookups when GPU access is disabled.

### Upgrade notes

- Replace calls to `scripts/bootstrap.sh`, `scripts/bootstrap_from_pypi.sh`, or
  `scripts/activate.sh` with the standard installation workflow.
- If you move Rigyard to a different installation, run `rigyard init -f <manifest>` again
  to create the alias for that installation. See the [upgrade guide](docs/installation.md#upgrading-from-11).

## 1.1.0 - 2026-11-06

### Added

- Register an existing scenario and profile for systemd boot startup from the Scene menu or
  with `rigyard scene autostart enable`. Both existing-container and Compose scenarios are supported.
- Store selected runtime answers in the generated unit so startup can run unattended. Enable
  and disable apply to future boots by default. Pass `--now` to start or stop immediately.
- Inspect the registration and running scene with `scene autostart status`. Stop a managed
  run through the existing Stop scene action, including cleanup of its containers or Compose project.
- Boot-started sessions use the service user's default tmux socket and appear in ordinary
  `tmux ls`. Select an isolated socket during registration or pass `--isolated-socket`.

## 1.0.5 - 2026-10-28

### Added

- Recursive scenario directory sources with parent-relative child references, cycle detection, and source-qualified leaf lookup.
- Hierarchical scenario menus with breadcrumbs, parent navigation, and empty-branch filtering.

### Fixed

- Preserve the active workspace root when rendering scenario templates. Starting or
  stopping a Compose scenario from a workspace subdirectory now uses the workspace root
  for `${WORKSPACE_ROOT}` instead of the current directory, keeping host mounts consistent.
- Preserve standard input when starting wrapped Docker exec processes so lifecycle
  hook scripts execute and report their actual exit status instead of falsely completing.
- Avoid exponential menu filtering work when scenario directories share subtrees,
  including branches without executable scenes.

### Changed

- Complete scenario stop now interrupts panes, waits for the profile grace period,
  stops existing containers or removes the Compose project, and finally closes tmux.
- Run records capture existing-container targets; successful stop removes the record,
  while cleanup failures retain it for retry.

### Breaking Changes

- Remove the `scene down` CLI command, Down scene menu entry, and Python `down` methods.
  Use `scene stop` for both existing-container and Compose cleanup.
- Remove partial scene stop (`--instance`); stop always ends the complete scenario.
  Existing containers are now stopped rather than left running.

## 1.0.4 - 2026-10-13

### Fixed

- Replace `--provenance=false` with `BUILDX_NO_DEFAULT_ATTESTATIONS=1` in the Docker build
  subprocess environment, avoiding unknown-option errors with older Docker build frontends
  while disabling default provenance attestations on supported Buildx versions.
- Preserve inherited Docker connection settings, proxy settings, and other environment
  variables without changing the host environment. No Rigyard configuration changes are required.

## 1.0.3 - 2026-10-11

### Fixed

- Explicitly disable provenance attestations for every image layer, including the final image,
  to prevent build-specific metadata from changing image index digests for unchanged contents.
  Docker must support `--provenance=false`; no Rigyard configuration changes are required.
- Update the package version to match the new release. The `1.0.2` GitHub Release did not
  publish to PyPI because its artifacts still declared version `1.0.1`. This release includes
  the image-build fix from that attempt.

### Changed

- Document checking distribution versions against the intended release tag before publishing.

## 1.0.1 - 2026-09-28

### Added

- A standalone Linux `bootstrap_from_pypi.sh` that installs Rigyard from PyPI with uv-managed
  Python, without a repository checkout, preinstalled Python, or shell activation.
- Optional `--version` selection for the PyPI bootstrap.

### Changed

- Installation guidance now starts with the no-checkout PyPI setup and direct executable use.

### Fixed

- PyPI bootstrap replaces a same-version installation made from a local checkout.
- Bootstrap fails if the installed Rigyard executable cannot start.

## 1.0.0 - 2026-09-25

### Added

- A Bash bootstrap script that installs uv and a managed Python environment, plus a script to activate it in new shells.
- A GitHub Release workflow that verifies distributions and publishes to PyPI through trusted publishing.
- Source-qualified definition catalog and `inspect/resolve --source` for ambiguous resources.
- Private, atomic scenario run records for controlling the original runtime after configuration changes.
- Injectable scenario runtime ports and separate startup/control plan models.

- Structured user documentation for configuration, templates, runtime values, and core features.
- Python-environment command aliases through `rigyard init --alias NAME`.
- User-defined test run and result-reporting commands through `rigyard test run` and
  `rigyard test report`.
- Constrained project-specific container tasks through `rigyard task run` and the fixed
  configuration-driven Tasks menu.
- Manifest-configured workspace command aliases with CLI override and opt-out controls.
- Terminal logos loaded from external UTF-8 files through templated paths.
- Safe, project-aware alias removal through `rigyard alias remove`.
- Prompt-local `${INPUT}` composition and explicit list append semantics for runtime values.
- Image build network modes, per-layer overrides, and an atomic interactive host-proxy group.
- Source-aware `${SOURCE_DIR}` and `${SOURCE_FILE}` templates, plus `${RIGYARD_FILE}` for the
  absolute root manifest path.

### Changed

- Workspace command aliases discover the closest workspace in the current or parent directories at execution time.
- Configuration models and request overrides now freeze nested collections; serialization returns ordinary values.
- Build, test, and task use cases invoke their backends directly instead of forwarding through empty services.

- Generated tmux sessions, Compose projects, and pane metadata now use the `rigyard` prefix.
- CI now covers Python 3.10 through 3.13, enforces test coverage, and validates built wheel and
  source-distribution artifacts.
- Package metadata now reads its version exclusively from `src/rigyard/version.py`.
- Complete Compose scene starts now remove the previous project containers and orphans before
  recreating them; partial instance starts remain incremental.
- Build, test, and custom-task commands now start stopped target containers by default, with
  `start_container: false` available for strict lifecycle ownership.
- Reduced the README to a PyPI-friendly overview and quick start.
- Split repository examples into a minimal introduction and a full robot-development reference.
- Standardized all project documentation and internal comments on English.
- Renamed the project, distribution, Python package, CLI, configuration contract, workspace state,
  generated identifiers, examples, and documentation from Toolchain to Rigyard.

### Fixed

- Interrupting build, test, and task commands stops their processes inside the container.
- Workspace configuration resolution follows the nearest manifest instead of retaining stale initialization state.
- Explicit overrides for prompts in a selected secondary source with a duplicate resource name.
- Scenario instance selection no longer resolves prompts belonging to unselected or disabled instances.
- `scene status --instance` now restricts the queried windows.
- String boolean enable values are validated instead of interpreted by Python truthiness.


### Breaking changes

- Generated scenario runtime names now include both the source file and profile, using the same identity for tmux and Compose. Stop/remove legacy runtime resources with the previous version before upgrading.
- Project-wide parameter inspection/resolution now rejects duplicate names unless `--source` selects a source.
- Internal build/test/task forwarding service modules have been removed; use application use cases or backend protocols.

- The command is now `rigyard`, the default manifest is `rigyard.yaml`, and workspace state lives
  in `.rigyard/context.yaml`.
- `${TOOLCHAIN_ROOT}` is now `${RIGYARD_ROOT}`, and `TOOL_PARAM_*` overrides are now
  `RIGYARD_PARAM_*`.
- The import package and distribution name are now `rigyard`.
- Removed compatibility fallbacks for assembled configurations without source provenance,
  schema version 2 migration guidance, and the old Docker runner import path.
- Removed the ineffective scenario `replace` profile field and `--replace` CLI option;
  scenario starts always replace matching tmux state.
