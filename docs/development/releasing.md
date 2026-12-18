# Release process

The repository has a Release-triggered publishing workflow. Publishing a GitHub Release with a tag
such as `v1.0.0` runs the tests, builds and checks a wheel and source distribution, exercises the
wheel with real Docker, Compose, tmux, Supervisor, and systemd, and uploads those same artifacts
to PyPI. Draft Releases do not publish. The tag must point to a commit in `main` and match the
package version exactly.

## One-time PyPI setup

Complete this before publishing the first GitHub Release. GitHub cannot configure a PyPI account
on your behalf.

1. Confirm that the distribution name `rigyard` can be registered on PyPI. A pending publisher
   does not reserve the name. If the project already exists, you must own it to add a publisher.
2. In [PyPI's publishing settings](https://pypi.org/manage/account/publishing/), register a
   **pending trusted publisher** (or add one to the existing project) with these exact values:

   | Field | Value |
   | --- | --- |
   | PyPI project | `rigyard` |
   | GitHub owner | `zz990099` |
   | GitHub repository | `Rigyard` |
   | Workflow filename | `publish.yml` |
   | Environment | `pypi` |

3. Set up the `pypi` GitHub Environment for this repository. Restrict deployment to release
   tags if you use environment deployment rules. Required reviewers are optional: enabling them
   pauses publishing until a reviewer approves the job.

The publishing job uses GitHub OIDC with `id-token: write`; it needs no long-lived PyPI API
token. The account configuration above must match the workflow and environment names precisely.
The first successful upload converts the pending publisher into a normal publisher.

## Prepare a version

1. Check that the configuration schema, CLI commands, workspace state, and upgrade behavior are
   ready to support as public interfaces. Run real project workflows in a Linux Docker environment.
2. Update `src/rigyard/version.py` and `CHANGELOG.md`; review the development-status classifier in
   `pyproject.toml` and change it only if the project's maturity changes. Hatch reads the version
   from `version.py`. Choose a new version: PyPI will
   not replace existing distribution files with the same name.
3. Review package description, URLs, README links, license, installation instructions, and
   `requires-python`. Verify the README images render on both GitHub and PyPI.
4. Merge the changes into `main` and wait for CI to pass. CI tests Python 3.10–3.13, validates
   metadata, installs both wheel and sdist into separate clean environments, and exercises
   Docker, Compose, tmux, Supervisor, and systemd with a wheel installed from the built artifact.

## Local checks

```bash
python -m pip install -e '.[dev]'
ruff check .
ruff format --check .
mypy src/rigyard
pyright src/rigyard
pytest --cov=rigyard --cov-report=term-missing --cov-fail-under=90
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
python scripts/verify_distributions.py dist
```

Before creating the Release, also check the built artifacts against the intended tag. For
version 1.1.0, run:

```bash
python scripts/verify_distributions.py dist --tag v1.1.0
```

Use the version you intend to publish (`1.1.0` is also accepted). Creating a tag does not
change the package version: update `src/rigyard/version.py`, rebuild into a clean distribution
directory, and merge the version change before tagging the tested commit. A tag/version
mismatch stops the publishing workflow before upload to PyPI.

The Docker smoke tests require an accessible daemon, Docker Compose v2, tmux, Supervisor,
systemd, and an installed `rigyard` command:

```bash
bash tests/integration/smoke.sh
bash tests/integration/supervisor.sh
```

The scripts create temporary project files, disposable containers and Compose projects,
and temporary systemd services, then remove them on exit. Run them on a disposable host if
your Docker daemon is remote.

## Publish

1. Create a tag `vX.Y.Z` (or `X.Y.Z`) on the tested `main` commit and open a draft GitHub
   Release for that tag.
2. From `main`, run the [Offline distribution workflow](../../.github/workflows/offline-distribution.yml)
   with `release_tag` set to the draft's tag. Wait for all six Ubuntu and architecture combinations
   to pass and verify that the draft has the archives, installers, `SHA256SUMS`, and
   `verification.txt` attached.
3. Publish the draft. This triggers [`publish.yml`](../../.github/workflows/publish.yml). Its PyPI
   job runs after tests, artifact validation, and both Docker smoke tests succeed.

The workflow builds once and downloads the same artifacts in the isolated publishing job.
Check the workflow result and the files on PyPI, then install the released version into a clean
environment and run `rigyard --version`.

TestPyPI is a separate index and account. If you use it for a practice upload, configure its
Trusted Publisher separately and perform that upload before creating the production Release.
This production workflow does not publish to TestPyPI.
