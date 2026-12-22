"""Exercise the release attachment step without accessing a real GitHub Release."""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/offline-distribution.yml"


def workflow():
    # BaseLoader preserves the GitHub Actions key "on" as a string.
    return yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)


def test_release_trigger_and_manual_dispatch():
    config = workflow()
    assert config["on"]["release"]["types"] == ["published"]
    assert "workflow_dispatch" in config["on"]
    assert "github.event.release.tag_name" in config["env"]["RELEASE_TAG"]
    assert "inputs.release_tag" in config["env"]["RELEASE_TAG"]
    jobs = config["jobs"]
    assert jobs["attach"]["if"] == (
        "github.event_name == 'release' || "
        "(github.event_name == 'workflow_dispatch' && inputs.release_tag != '')"
    )
    assert jobs["attach"]["needs"] == "collect"
    assert jobs["attach"]["permissions"] == {"contents": "write"}
    assert jobs["wheel"]["outputs"]["source_sha"] == "${{ steps.source.outputs.sha }}"
    for job in ("build", "verify"):
        assert jobs[job]["steps"][0]["with"]["ref"] == "${{ needs.wheel.outputs.source_sha }}"
        needs = jobs[job]["needs"]
        assert needs == "wheel" or "wheel" in needs


@pytest.fixture
def fake_release(tmp_path):
    if not shutil.which("jq"):
        pytest.skip("jq is required to exercise the GitHub Actions attachment script")
    files = tmp_path / "release-files"
    files.mkdir()
    assets = tmp_path / "assets"
    assets.mkdir()
    runner = tmp_path / "runner"
    runner.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ["rigyard-1.7.0-linux.tar.gz", "rigyard-1.7.0-linux.sh", "verification.txt"]:
        (files / name).write_text(name)
    (files / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(file.read_bytes()).hexdigest()}  {file.name}\n"
            for file in sorted(files.iterdir())
            if file.suffix in (".gz", ".sh")
        )
    )
    gh = bin_dir / "gh"
    gh.write_text(
        f"#!{sys.executable}\n"
        """import json
import os
import shutil
import sys
from pathlib import Path
args = sys.argv[1:]
assert args[0] == "release" and args[2] == "v1.7.0"
assets = Path(os.environ["MOCK_ASSETS"])
if args[1] == "view":
    assert args[3:] == ["--json", "assets"]
    if os.environ.get("MOCK_MISSING"):
        sys.exit(1)
    print(json.dumps({"assets": [{"name": p.name} for p in assets.iterdir()]}))
elif args[1] == "download":
    name = args[args.index("--pattern") + 1]
    dest = Path(args[args.index("--dir") + 1])
    shutil.copyfile(assets / name, dest / name)
elif args[1] == "upload":
    for name in args[3:]:
        assert not (assets / name).exists(), "unexpected overwrite"
        shutil.copyfile(name, assets / name)
else:
    raise AssertionError(args)
"""
    )
    gh.chmod(0o755)
    script = workflow()["jobs"]["attach"]["steps"][-1]["run"]
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "MOCK_ASSETS": str(assets),
        "RUNNER_TEMP": str(runner),
        "RELEASE_TAG": "v1.7.0",
    }

    def attach(**extra_env):
        return subprocess.run(
            ["bash", "-euo", "pipefail", "-c", script],
            cwd=tmp_path,
            env={**env, **extra_env},
            capture_output=True,
            text=True,
            check=False,
        )

    return files, assets, attach


def test_attach_and_idempotent_retry(fake_release):
    files, assets, attach = fake_release
    result = attach()
    assert result.returncode == 0, result.stderr
    assert {p.name: p.read_bytes() for p in assets.iterdir()} == {
        p.name: p.read_bytes() for p in files.iterdir()
    }
    result = attach()
    assert result.returncode == 0, result.stderr


def test_existing_asset_conflict_does_not_overwrite(fake_release):
    files, assets, attach = fake_release
    existing = assets / "rigyard-1.7.0-linux.sh"
    existing.write_bytes(b"existing different asset")
    assert attach().returncode != 0
    assert existing.read_bytes() == b"existing different asset"
    assert len(list(assets.iterdir())) == 1
    assert (files / existing.name).read_bytes() != existing.read_bytes()


def test_bad_checksum_or_missing_release_does_not_upload(fake_release):
    files, assets, attach = fake_release
    assert attach(MOCK_MISSING="1").returncode != 0
    assert not list(assets.iterdir())
    (files / "rigyard-1.7.0-linux.sh").write_text("corrupted")
    assert attach().returncode != 0
    assert not list(assets.iterdir())
