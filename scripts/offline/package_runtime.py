"""Assemble the installed standalone interpreter into a relocatable archive."""

from __future__ import annotations

import base64
import csv
import hashlib
import importlib.metadata
import json
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

from rigyard.version import __version__


def update_wheel_record(runtime: Path, site_packages: Path, version: str) -> None:
    """Account for the relocated launcher and omit the build-local wheel URL."""
    metadata_dir = site_packages / f"rigyard-{version}.dist-info"
    (metadata_dir / "direct_url.json").unlink(missing_ok=True)
    record = metadata_dir / "RECORD"
    with record.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.reader(stream))

    launcher = (runtime / "bin/rigyard").read_bytes()
    digest = base64.urlsafe_b64encode(hashlib.sha256(launcher).digest()).decode().rstrip("=")
    with record.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        for path, checksum, size in rows:
            if (site_packages / path).resolve() == runtime / "bin/rigyard":
                checksum, size = f"sha256={digest}", str(len(launcher))
            if not path.endswith("/direct_url.json"):
                writer.writerow([path, checksum, size])


def main() -> None:
    runtime_path, output, commit, arch, python, release, python_sha, lock_path = sys.argv[1:]
    runtime = Path(runtime_path)
    version = importlib.metadata.version("rigyard")
    if version != __version__ or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", version):
        raise ValueError(f"Unexpected Rigyard version: {version!r}, CLI {__version__!r}")
    if ".".join(map(str, sys.version_info[:3])) != python:
        raise ValueError(f"Unexpected CPython version: {sys.version}")

    site_packages = Path(sysconfig.get_path("purelib"))
    if not site_packages.is_relative_to(runtime):
        raise ValueError(f"Packages installed outside runtime: {site_packages}")
    for directory in [site_packages / "pip", *site_packages.glob("pip-*.dist-info")]:
        shutil.rmtree(directory)
    for script in (runtime / "bin").glob("pip*"):
        script.unlink()
    for directory in sorted(runtime.rglob("__pycache__"), reverse=True):
        shutil.rmtree(directory)

    update_wheel_record(runtime, site_packages, version)
    with Path(lock_path).open("rb") as stream:
        lock_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    metadata = {
        "architecture": arch,
        "glibc_baseline": "2.31",
        "python_release": release,
        "python_sha256": python_sha,
        "python_version": python,
        "requirements_sha256": lock_sha,
        "source_commit": commit,
        "version": version,
    }
    (runtime / "rigyard-build.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    package = runtime.rename(runtime.with_name(f"rigyard-{version}"))
    for entry in package.rglob("*"):
        if entry.is_symlink() and not entry.resolve().is_relative_to(package.resolve()):
            raise ValueError(f"Symlink points outside the runtime: {entry}")

    archive = Path(output) / f"rigyard-{version}-linux-{arch}.tar.gz"
    with tempfile.NamedTemporaryFile(
        dir=archive.parent, prefix=".offline-", delete=False
    ) as stream:
        temporary = Path(stream.name)
    try:
        subprocess.run(
            [
                "tar",
                "--sort=name",
                "--mtime=@0",
                "--owner=0",
                "--group=0",
                "--numeric-owner",
                "-czf",
                str(temporary),
                "-C",
                str(package.parent),
                package.name,
            ],
            check=True,
        )
        temporary.chmod(0o644)
        temporary.replace(archive)
    finally:
        temporary.unlink(missing_ok=True)
    print(version)


if __name__ == "__main__":
    main()
