"""End-to-end orchestration on a local remote-shell contract, plus lifecycle failures."""

import json
from pathlib import Path

import pytest
from test_deployment_config import project

from rigyard.application.deployments import PrepareDeploymentUseCase
from rigyard.application.requests import ResolutionRequest
from rigyard.deployments.planner import bind
from rigyard.deployments.service import DeploymentService
from rigyard.devices.discovery import DiscoveryService
from rigyard.devices.models import ProbeResult, TargetBinding
from rigyard.devices.transport import RemoteTransport
from rigyard.errors import DeviceExecutionError, ResolutionError
from rigyard.execution.process import BoundedProcessExecutor, Deadline, ProcessResult


class Local(RemoteTransport):
    def prefix(self):
        return ("/bin/sh", "-c")

    def _copy(self, source, destination, deadline, *, upload):
        Path(destination).write_bytes(Path(source).read_bytes())


def setup(tmp_path, steps, *, script=False):
    selection = {"strategy": "manual"}
    if script:
        (tmp_path / "probe.sh").write_text(
            'printf \'{"schema_version":1,"device_id":"robot-001"}\''
        )
        selection = {"strategy": "script", "script": {"path": "probe.sh"}}
    config = project(
        tmp_path,
        {
            "targets": {"local": {"transport": "ssh", "host": "local", "selection": selection}},
            "steps": steps,
            "log_dir": str(tmp_path / "logs"),
        },
    )
    prepared = PrepareDeploymentUseCase().prepare(
        "app", ResolutionRequest(config, interactive=False)
    )
    executor = BoundedProcessExecutor()

    def factory(e, t):
        return Local(e, t, executor)

    found = DiscoveryService({}, factory).discover(
        prepared.target, prepared.probing, prepared.probe
    )
    plan = bind(
        prepared,
        TargetBinding(target=prepared.target, observation=found.eligible[0], probe=prepared.probe),
    )
    return plan, factory, executor, found


def test_all_transfer_command_script_wait_steps(tmp_path):
    artifact = tmp_path / "artifact"
    artifact.write_text("payload")
    upload = tmp_path / "uploaded"
    receipt = tmp_path / "receipt"
    install = tmp_path / "install.sh"
    install.write_text('printf "%s" "$KEY"; printf "warn" >&2; test -r "$1"')
    steps = [
        {"id": "local", "type": "local", "command": ["/bin/sh", "-c", "printf local"]},
        {"id": "run", "type": "run", "command": ["printf", "run"]},
        {"id": "upload", "type": "upload", "source": "artifact", "destination": str(upload)},
        {
            "id": "script",
            "type": "script",
            "path": "install.sh",
            "args": [str(upload)],
            "environment": {"KEY": "ok"},
        },
        {"id": "wait", "type": "wait_ready", "command": ["test", "-f", str(upload)]},
        {"id": "download", "type": "download", "source": str(upload), "destination": str(receipt)},
    ]
    plan, factory, executor, found = setup(tmp_path, steps, script=True)
    messages = []
    output = []
    result = DeploymentService(
        factory,
        executor,
        display=messages.append,
        output=lambda name, data: output.append((name, data)),
    ).execute(plan, found)
    assert result.status == "succeeded"
    assert receipt.read_text() == "payload" and len(result.steps) == 6
    assert len(messages) == 6 and any(channel == "stderr" for channel, _ in output)
    directory = Path(plan.prepared.log_dir) / "app" / plan.prepared.run_id
    assert json.loads((directory / "result.json").read_text())["status"] == "succeeded"
    assert json.loads((directory / "preflight.json").read_text())["device_id"] == "robot-001"
    assert json.loads((directory / "discovery.json").read_text())["complete"]
    assert (directory / "steps/script.stdout.log").read_text() == "ok"
    assert len((directory / "events.jsonl").read_text().splitlines()) == 15


@pytest.mark.parametrize(
    "step,expected",
    [
        ({"id": "bad", "type": "run", "command": ["/bin/sh", "-c", "exit 7"]}, "failed"),
        (
            {
                "id": "bad",
                "type": "local",
                "command": ["/bin/sh", "-c", "sleep 2"],
                "timeout_seconds": 0.03,
            },
            "unknown",
        ),
        (
            {
                "id": "bad",
                "type": "wait_ready",
                "command": ["false"],
                "timeout_seconds": 0.05,
                "interval_seconds": 0.01,
            },
            "unknown",
        ),
        (
            {"id": "bad", "type": "wait_ready", "command": ["/nonexistent"], "timeout_seconds": 1},
            "unknown",
        ),
    ],
)
def test_failure_stops_following_steps(tmp_path, step, expected):
    marker = tmp_path / "never"
    plan, factory, executor, found = setup(
        tmp_path, [step, {"id": "never", "type": "local", "command": ["touch", str(marker)]}]
    )
    result = DeploymentService(factory, executor).execute(plan, found)
    assert result.status == expected and len(result.steps) == 1 and not marker.exists()
    assert result.steps[0].returncode == 7 if expected == "failed" else result.error


def test_recheck_failure_prevents_even_local_command(tmp_path):
    marker = tmp_path / "never"
    plan, factory, executor, found = setup(
        tmp_path, [{"id": "local", "type": "local", "command": ["touch", str(marker)]}], script=True
    )

    class Replaced(Local):
        def run_script(self, *args, **kwargs):
            return ProcessResult(0, b'{"schema_version":1,"device_id":"different"}')

    result = DeploymentService(lambda e, t: Replaced(e, t, executor), executor).execute(plan, found)
    assert result.phase == "preflight" and result.status == "failed" and not marker.exists()
    assert not result.steps


def test_changed_upload_and_missing_snapshot_are_not_executed(tmp_path):
    artifact = tmp_path / "artifact"
    artifact.write_text("before")
    destination = tmp_path / "upload"
    plan, factory, executor, found = setup(
        tmp_path,
        [{"id": "upload", "type": "upload", "source": "artifact", "destination": str(destination)}],
    )
    artifact.write_text("after")
    result = DeploymentService(factory, executor).execute(plan, found)
    assert result.status == "failed" and "changed" in result.error and not destination.exists()


def test_executor_rejects_mismatched_binding(tmp_path):
    plan, factory, executor, _ = setup(
        tmp_path, [{"id": "run", "type": "run", "command": ["true"]}]
    )
    with pytest.raises(DeviceExecutionError):
        DeploymentService(factory, executor).execute(
            plan.model_copy(
                update={
                    "binding": plan.binding.model_copy(
                        update={
                            "observation": plan.binding.observation.model_copy(
                                update={"status": "rejected"}
                            )
                        }
                    )
                }
            )
        )
    with pytest.raises(DeviceExecutionError):
        DeploymentService(factory, executor).execute(
            plan.model_copy(update={"binding": plan.binding.model_copy(update={"probe": object()})})
        )


def test_keyboard_interrupt_records_unknown(tmp_path):
    plan, factory, executor, found = setup(
        tmp_path, [{"id": "run", "type": "run", "command": ["true"]}]
    )

    class Interrupt(Local):
        def run(self, *args, **kwargs):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        DeploymentService(lambda e, t: Interrupt(e, t, executor), executor).execute(plan, found)
    result = Path(plan.prepared.log_dir) / "app" / plan.prepared.run_id / "result.json"
    assert json.loads(result.read_text())["status"] == "unknown"


class BootDevice:
    def __init__(self, ids, request=None):
        self.ids = iter(ids)
        self.request = request or ProcessResult(0)

    def run(self, *args, **kwargs):
        return ProcessResult(0, next(self.ids).encode())

    def check_connection(self, *args):
        return ProcessResult(0)

    def request_reboot(self, *args):
        return self.request


OLD = "11111111-1111-1111-1111-111111111111"
NEW = "22222222-2222-2222-2222-222222222222"


def test_reboot_changed_boot_id_and_failed_request(tmp_path):
    plan, factory, executor, _ = setup(tmp_path, [{"id": "reboot", "type": "reboot"}])
    service = DeploymentService(factory, executor)
    service._reboot(BootDevice([OLD, NEW]), plan, Deadline.after(1))
    with pytest.raises(DeviceExecutionError, match="invalid"):
        service._boot_id(BootDevice(["invalid"]), Deadline.after(1))
    with pytest.raises(DeviceExecutionError, match="permission"):
        service._reboot(
            BootDevice([OLD], ProcessResult(1, stderr=b"permission denied")),
            plan,
            Deadline.after(1),
        )
    with pytest.raises(DeviceExecutionError, match="timeout"):
        service._reboot(BootDevice([OLD, OLD]), plan, Deadline.after(0.01))


@pytest.mark.parametrize("when", ["before", "after", "generated"])
def test_upload_preserves_source_path_and_rejects_symlinks(tmp_path, when):
    data = tmp_path / "data"
    data.write_text("payload")
    source = tmp_path / "source"
    destination = tmp_path / "received"
    steps = [{"id": "send", "type": "upload", "source": "source", "destination": str(destination)}]
    if when == "before":
        source.symlink_to(data)
        with pytest.raises(ResolutionError, match="upload source must be a regular file"):
            setup(tmp_path, steps)
        return
    if when == "generated":
        steps.insert(
            0, {"id": "generate", "type": "local", "command": ["cp", str(data), str(source)]}
        )
    else:
        source.write_text("payload")
    plan, factory, executor, found = setup(tmp_path, steps)
    if when == "after":
        source.unlink()
        source.symlink_to(data)
    result = DeploymentService(factory, executor).execute(plan, found)
    if when == "generated":
        assert result.status == "succeeded" and destination.read_text() == "payload"
    else:
        assert result.error and "regular file" in result.error and not destination.exists()


@pytest.mark.parametrize("observed_id", ["robot-001", "another-device"])
def test_reboot_retries_boot_id_read_but_checks_identity(tmp_path, monkeypatch, observed_id):
    plan, factory, executor, _ = setup(tmp_path, [{"id": "restart", "type": "reboot"}], script=True)
    service = DeploymentService(factory, executor)

    class ReconnectingDevice(BootDevice):
        def __init__(self):
            super().__init__([OLD, NEW])
            self.reads = 0
            self.requests = 0

        def run(self, *args, **kwargs):
            self.reads += 1
            if self.reads == 2:
                return ProcessResult(255, stderr=b"connection reset")
            return super().run(*args, **kwargs)

        def request_reboot(self, *args):
            self.requests += 1
            return super().request_reboot(*args)

    device = ReconnectingDevice()
    monkeypatch.setattr("rigyard.deployments.service.time.sleep", lambda _: None)
    monkeypatch.setattr(
        "rigyard.deployments.service.probe",
        lambda candidate, *_: ProbeResult(
            candidate=candidate, status="eligible", device_id=observed_id
        ),
    )
    if observed_id == "robot-001":
        service._reboot(device, plan, Deadline.after(1))
    else:
        with pytest.raises(DeviceExecutionError, match="identity changed"):
            service._reboot(device, plan, Deadline.after(1))
    assert device.requests == 1
    assert device.reads == 3


def test_reboot_stops_on_permanent_reconnection_failure(tmp_path):
    plan, factory, executor, _ = setup(tmp_path, [{"id": "restart", "type": "reboot"}])
    service = DeploymentService(factory, executor)

    class WrongHost(BootDevice):
        def check_connection(self, *args):
            return ProcessResult(255, stderr=b"Host key verification failed")

    with pytest.raises(DeviceExecutionError, match="Host key verification failed"):
        service._reboot(WrongHost([OLD]), plan, Deadline.after(1))


@pytest.mark.parametrize(
    "command,code", [(["/bin/sh", "-c", "exit 255"], 255), (["/missing"], None)]
)
def test_local_exit_and_start_failure_are_definite(tmp_path, command, code):
    plan, factory, executor, found = setup(
        tmp_path, [{"id": "local", "type": "local", "command": command}]
    )
    result = DeploymentService(factory, executor).execute(plan, found)
    assert result.status == result.steps[0].status == "failed"
    assert result.steps[0].returncode == code
