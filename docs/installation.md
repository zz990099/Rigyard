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
`rigyard init -f <manifest>` from your workspace to create its project alias. Re-register any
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
