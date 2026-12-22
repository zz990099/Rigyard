# Installation and requirements

Rigyard requires Python 3.10 or newer.

## From PyPI

```bash
python -m pip install rigyard
```

To select a release, use `python -m pip install rigyard==VERSION`.

## From source

```bash
git clone https://github.com/zz990099/Rigyard.git
cd Rigyard
python -m pip install .
```

For editable installation and development checks, see the [contribution guide](../CONTRIBUTING.md).

Verify the installation with `rigyard --version`, then follow [Getting started](getting-started.md).
The command directory must be on `PATH` for `rigyard` and generated command aliases to be found.

## Custom command aliases

Create, list, or remove a command alias without a project configuration:

```bash
rigyard alias add robot
robot --version
rigyard alias list
rigyard alias remove robot
```

Aliases are executable wrappers installed in the running Rigyard installation's Python
scripts directory. Rigyard prints the directory on creation. Ensure it is writable and
on `PATH`. For an installation whose scripts directory is not on `PATH`, invoke the
alias by its full path or add the directory to your environment. Rigyard does not modify
shell startup files. Each alias uses the interpreter of that installation and can be
shared by several workspaces. See the [CLI reference](reference/cli.md#command-aliases).

## Offline on Ubuntu

| Ubuntu | CPU architectures | Formats |
| --- | --- | --- |
| 20.04, 22.04, 24.04 | x86_64 and aarch64 | Portable archive (`.tar.gz`) and installer (`.sh`) |

Use `dpkg --print-architecture` on the destination to identify its user space. Ubuntu calls
the architectures `amd64` and `arm64`, respectively. The package includes a standalone
Python and the Rigyard dependencies. The host tools listed below apply to the features you use.

Copy the selected file and `SHA256SUMS` from [GitHub Releases](https://github.com/zz990099/Rigyard/releases)
to the offline machine. Replace `VERSION` in these examples with the published version:

```bash
sha256sum --ignore-missing --check SHA256SUMS
tar -xzf rigyard-VERSION-ubuntu22.04-aarch64.tar.gz
./rigyard-VERSION/bin/rigyard --version
```

For a user-level install or an upgrade, run the matching self-extracting installer:

```bash
bash rigyard-VERSION-ubuntu22.04-aarch64.sh
rigyard --version
```

The installer stores each version under
`${XDG_DATA_HOME:-$HOME/.local/share}/rigyard/versions/` and creates a stable
`~/.local/bin/rigyard` command. For unattended installation use `--batch`. If
`~/.local/bin` is missing from PATH, the interactive installer can add it to `~/.bashrc`.
Use `--modify-path` to opt in in batch mode. To update the current terminal, run
`export PATH="$HOME/.local/bin:$PATH"`. If another installation masks the command, the
installer displays the resolved path.

An upgrade stages and checks the new version before switching the command. Previous
versions stay installed. Switch back with
`bash rigyard-VERSION-ubuntu22.04-aarch64.sh --rollback PREVIOUS_VERSION`.
Existing project aliases and systemd scenes use the interpreter they were configured with.
Re-create aliases with `rigyard alias add NAME` in the new installation, or rerun
`rigyard init -f <manifest>`. Re-register scenes to switch them to the new version
before removing an older runtime directory. The installer exposes the main `rigyard` command
in `~/.local/bin`; generated aliases remain in the selected runtime's scripts directory.

For release maintainers, publish a GitHub Release with a tag that matches the Rigyard
version and points to a commit on `main` containing the release workflows. **Offline distribution**
runs automatically and attaches the exact tested archives and installers, `SHA256SUMS` and the
verification report after all six offline matrix checks pass. Consumers should wait for the
attachments to appear. A manual dispatch with the Release tag can also prepare a draft or
retry a published Release. See the [release process](development/releasing.md#publish) for details,
including the immutable Release restriction.

## Upgrading from 1.1

To upgrade a PyPI installation in place, use the Python executable for your existing Rigyard installation:

```bash
python -m pip install --upgrade rigyard
rigyard --version
```

The previous `scripts/bootstrap.sh`, `scripts/bootstrap_from_pypi.sh`, and `scripts/activate.sh`
entry points were removed. Update automation that downloads or sources those scripts to use the
PyPI or source installation steps above.

For an in-place upgrade of the legacy bootstrap installation, use its Python directly. If it was
created without pip, the version check falls back to installing pip into that same environment.

```bash
legacy_python="${XDG_DATA_HOME:-$HOME/.local/share}/rigyard/venv/bin/python"
"$legacy_python" -m pip --version || "$legacy_python" -m ensurepip
"$legacy_python" -m pip install --upgrade rigyard
```

If you install into a different Python instead, put its command directory on `PATH` and run
`rigyard alias add NAME` or initialize your workspace to create its alias. Re-register any
systemd scenes with the new installation so their services use the new Python executable.

## External tools

Install these tools separately for the features you use:

| Feature | Host requirement | Container requirement |
| --- | --- | --- |
| Images, containers, builds, tests, and tasks | Docker CLI and an accessible Docker daemon | Tools required by project scripts |
| Compose scenarios | Docker Compose v2 (`docker compose`) | Tools required by scenario commands |
| tmux scenarios | tmux and Docker CLI | An interactive shell |
| Supervisor scenarios | supervisord and Docker CLI | `/bin/sh`, `util-linux`, standard Linux utilities, and writable `/tmp` |
| Scene autostart | Linux with systemd and local Docker | Tools required by scenario commands |

Rigyard validates the dependencies needed by each operation at runtime. Configuration validation
and supported `--dry-run` plan previews do not require Docker, tmux, or Supervisor.

## Edge deployment dependencies

ADB deployments need workstation adb and a USB adbd supporting shell_v2/remote exit codes.
SSH deployments need workstation OpenSSH 8.7+ ssh/scp (SFTP is forced with scp -s), trusted host keys and non-interactive key
or agent authentication; the target needs sshd and the transfer protocol used by scp.
mDNS discovery additionally needs workstation avahi-browse and an Avahi daemon, plus an
SSH service announcement on the target. These are feature-specific dependencies; native
deployment does not require Docker, tmux, Supervisor, target Python or target Rigyard.
Project scripts choose their own interpreters/tools. See [devices](features/devices.md).
