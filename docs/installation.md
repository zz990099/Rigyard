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
python -m pip install --upgrade rigyard==1.2.0
rigyard --version
```

The previous `scripts/bootstrap.sh`, `scripts/bootstrap_from_pypi.sh`, and `scripts/activate.sh`
entry points were removed. Update automation that downloads or sources those scripts to use the
PyPI or source installation steps above. If you choose a different Python installation for the upgrade,
put its command directory on `PATH` and run `rigyard init -f <manifest>` from your workspace to create
its project alias. Restart services through the usual scene commands when you want them to use
your updated installation. If you moved Rigyard after registering a systemd scene, register the
scene again with the new installation so its service uses the new Python executable.

## External tools

Install these tools separately for the features you use:

| Feature | Host requirement | Container requirement |
| --- | --- | --- |
| Images, containers, builds, tests, and tasks | Docker CLI and an accessible Docker daemon | Tools required by project scripts |
| Compose scenarios | Docker Compose v2 (`docker compose`) | Tools required by scenario commands |
| tmux scenarios | tmux and Docker CLI | An interactive shell |
| Scene autostart | Linux with systemd and local Docker | Tools required by scenario commands |

Rigyard validates the dependencies needed by each operation at runtime. Configuration validation
and supported `--dry-run` plan previews do not require Docker or tmux.
