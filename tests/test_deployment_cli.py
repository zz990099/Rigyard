import io
import json

import pytest
from test_deployment_config import project

from rigyard.cli.main import run
from rigyard.devices.models import Candidate, DiscoveryResult, Endpoint, ProbeResult


def call(config, *args):
    output, error = io.StringIO(), io.StringIO()
    code = run(["--config", str(config), *args], stdout=output, stderr=error)
    return code, output.getvalue(), error.getvalue()


def test_validate_inspect_resolve_dry_run_and_listing(tmp_path, monkeypatch):
    config = project(tmp_path)
    for arguments in [
        ("validate",),
        ("inspect",),
        ("resolve", "--non-interactive"),
        ("deploy", "list"),
        ("deploy", "run", "app", "--non-interactive", "--dry-run"),
    ]:
        code, out, err = call(config, *arguments)
        assert code == 0, err
        assert out
    code, out, err = call(
        config, "deploy", "run", "app", "--target", "missing", "--dry-run", "--non-interactive"
    )
    assert code == 3
    assert not (tmp_path / "rigyard_logs").exists()


def test_raw_device_discovery_does_not_require_manifest(tmp_path, monkeypatch):
    from rigyard.providers.adb.discovery import AdbDiscovery

    item = Candidate.create(Endpoint(transport="adb", address="unit"), "adb-usb")
    monkeypatch.setattr(AdbDiscovery, "discover", lambda *_: (item,))
    code, out, err = call(
        tmp_path / "nonexistent", "device", "discover", "--provider", "adb-usb", "--format", "json"
    )
    assert code == 0, err
    assert json.loads(out)["candidates"][0]["endpoint"]["address"] == "unit"


def test_filtered_discovery_and_deployment_cli(tmp_path, monkeypatch):
    from rigyard.cli.commands import deployments as module
    from rigyard.devices.transport import RemoteTransport

    config = project(tmp_path)
    found = DiscoveryResult(
        results=(
            ProbeResult(
                candidate=Candidate.create(Endpoint(transport="adb", address="unit"), "explicit"),
                status="eligible",
            ),
        )
    )

    class Discovery:
        def discover(self, *args):
            return found

    monkeypatch.setattr(module, "discovery_service", lambda *args: Discovery())
    code, out, err = call(
        config, "device", "discover", "--deployment", "app", "--non-interactive", "--format", "json"
    )
    assert code == 0 and json.loads(out)["results"][0]["status"] == "eligible", err

    class Local(RemoteTransport):
        def prefix(self):
            return ("/bin/sh", "-c")

    monkeypatch.setattr(
        module, "transport_factory", lambda executor: lambda e, t: Local(e, t, executor)
    )
    code, out, err = call(config, "deploy", "run", "app", "--non-interactive")
    assert code == 0 and "succeeded" in out, err
    assert "unsafe" not in out


def test_failed_deployment_cli_returns_four(tmp_path, monkeypatch):
    from rigyard.cli.commands import deployments as module
    from rigyard.devices.transport import RemoteTransport

    config = project(
        tmp_path,
        {
            "targets": {"usb": {"transport": "adb", "serial": "unit"}},
            "steps": [{"id": "bad", "type": "run", "command": ["/bin/sh", "-c", "exit 7"]}],
        },
    )

    class Local(RemoteTransport):
        def prefix(self):
            return ("/bin/sh", "-c")

    monkeypatch.setattr(
        module, "transport_factory", lambda executor: lambda e, t: Local(e, t, executor)
    )
    code, out, err = call(config, "deploy", "run", "app", "--non-interactive")
    assert code == 4 and "exit 7" in err


def test_discovery_dry_run_never_touches_providers(tmp_path, monkeypatch):
    from rigyard.cli.commands import deployments as module

    config = project(
        tmp_path,
        {
            "targets": {"usb": {"transport": "adb", "discovery": {"provider": "adb-usb"}}},
            "steps": [{"id": "run", "type": "run", "command": ["true"]}],
        },
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("discovery executed")

    monkeypatch.setattr(module, "discovery_service", forbidden)
    code, out, err = call(config, "deploy", "run", "app", "--dry-run", "--non-interactive")
    assert code == 0 and "unresolved" in out, err


@pytest.mark.parametrize("confirm", [True, False])
def test_deployment_menu_one_shot(tmp_path, monkeypatch, confirm):
    from test_menu import TTYBuffer

    from rigyard.cli.menu.app import MenuApp
    from rigyard.cli.menu.prompt import MenuIO
    from rigyard.devices import assembly
    from rigyard.devices.transport import RemoteTransport

    config = project(
        tmp_path,
        {
            "targets": {"usb": {"transport": "adb", "serial": "unit"}},
            "steps": [{"id": "local", "type": "local", "command": ["echo", "step-output"]}],
        },
    )
    output = TTYBuffer()

    class Local(RemoteTransport):
        def prefix(self):
            return ("/bin/sh", "-c")

    monkeypatch.setattr(
        assembly, "transport_factory", lambda executor: lambda e, t: Local(e, t, executor)
    )
    answer = "y" if confirm else "n"
    menu = MenuApp(MenuIO(TTYBuffer(f"7\n1\n1\n{answer}\n"), output))
    assert menu.run(config) == 0
    assert "Deploy…" in output.getvalue()
    assert ("\nstep-output\n" in output.getvalue()) == confirm
    assert ("status: succeeded" in output.getvalue()) == confirm


def test_target_only_discovery_does_not_prepare_steps(tmp_path):
    config = project(
        tmp_path,
        {
            "targets": {"lan": {"transport": "ssh", "host": "robot.local"}},
            "steps": [
                {"id": "deploy", "type": "script", "path": "missing.sh"},
                {
                    "id": "unresolved",
                    "type": "local",
                    "command": ["echo"],
                    "environment": {
                        "VALUE": {"prompt": {"mode": "input", "message": "Runtime-only value"}}
                    },
                },
            ],
        },
    )
    code, output, error = call(
        config, "device", "discover", "--deployment", "app", "--non-interactive", "--format", "json"
    )
    assert code == 0, error
    assert json.loads(output)["results"][0]["candidate"]["endpoint"]["address"] == "robot.local"
    code, _, error = call(
        config,
        "deploy",
        "run",
        "app",
        "--non-interactive",
        "--set",
        "deployments.app.steps.1.environment.VALUE=provided",
    )
    assert code == 3 and "missing.sh" in error
