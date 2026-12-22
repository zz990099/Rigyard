"""Selection-time expansion with frozen inputs and real local subprocesses."""

import json

import pytest
from test_deployment_cli import call
from test_deployment_config import project
from test_deployment_service import Local, setup

from rigyard.application.deployments import PrepareDeploymentUseCase
from rigyard.application.parameters import ValidateConfigUseCase
from rigyard.application.requests import ResolutionRequest
from rigyard.cli.commands import deployments
from rigyard.deployments.planner import bind, preview
from rigyard.deployments.service import DeploymentService
from rigyard.devices.models import Candidate, DiscoveryResult, Endpoint, ProbeResult, TargetBinding
from rigyard.devices.selection import select
from rigyard.errors import ResolutionError

LAN = {"transport": "ssh", "user": "robot", "discovery": {"provider": "mdns"}}
ADDRESS = "${DEPLOY_TARGET_ADDRESS}"
PORT = "${DEPLOY_TARGET_PORT}"


def devices():
    return DiscoveryResult(
        results=tuple(
            ProbeResult(
                status="eligible",
                candidate=Candidate.create(
                    Endpoint(
                        transport="ssh",
                        address=f"192.0.2.{i}",
                        port=2200 + i,
                        interface="eth0",
                        host_key_alias=f"unit-{i}",
                    ),
                    "mdns",
                ),
            )
            for i in (1, 2)
        )
    )


def test_offline_then_select_second_endpoint(tmp_path, monkeypatch):
    found = devices()
    calls = []

    class Discovery:
        def discover(self, *args):
            calls.append(args)
            return found

    monkeypatch.setattr(deployments, "discovery_service", lambda *_: Discovery())
    monkeypatch.setattr(
        deployments, "transport_factory", lambda executor: lambda e, t: Local(e, t, executor)
    )
    config = project(
        tmp_path,
        {
            "targets": {"lan": LAN},
            "log_dir": str(tmp_path / "logs"),
            "steps": [
                {
                    "type": "local",
                    "id": "host",
                    "command": [
                        "sh",
                        "-c",
                        'printf "%s" "$1:$PORT" > "$2"',
                        "sh",
                        ADDRESS,
                        str(tmp_path / "out"),
                    ],
                    "environment": {"PORT": PORT},
                }
            ],
        },
    )
    args = ("deploy", "run", "app", "--non-interactive")
    for command in [
        ("validate",),
        ("inspect",),
        ("resolve", "--non-interactive"),
        (*args, "--dry-run"),
    ]:
        code, out, err = call(config, *command)
        assert code == 0, err
    assert ADDRESS in out and PORT in out and not calls
    assert not (tmp_path / "logs").exists()
    chosen = found.eligible[1].candidate
    code, _, err = call(config, *args, "--candidate", chosen.candidate_id)
    assert code == 0, err
    assert len(calls) == 1
    assert (tmp_path / "out").read_text() == "192.0.2.2:2202"
    record = json.loads(next((tmp_path / "logs").rglob("plan.json")).read_text())
    assert record["target_status"] == "bound"
    assert record["steps"][0]["spec"]["environment"]["PORT"] == "2202"


def test_prompt_snapshot_and_single_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("LITERAL", ADDRESS)
    script = tmp_path / "probe.sh"
    script.write_text("echo original")
    config = project(
        tmp_path,
        {
            "targets": {"lan": LAN},
            "steps": [
                {
                    "id": "task",
                    "type": "script",
                    "path": "probe.sh",
                    "args": [
                        ADDRESS,
                        "$" + ADDRESS,
                        "${env:LITERAL}",
                        "${DEPLOY_RUN_ID}",
                        "${DEPLOY_TARGET_TRANSPORT}",
                        "${DEPLOY_TARGET_USER}",
                        "${DEPLOY_TARGET_INTERFACE}",
                        "${DEPLOY_TARGET_HOST_KEY_ALIAS}",
                        "${DEPLOY_TARGET_CANDIDATE_ID}",
                    ],
                    "environment": {
                        "KEY": {
                            "prompt": {
                                "mode": "input",
                                "message": "label",
                                "input_template": "${INPUT}@" + ADDRESS + ":" + PORT,
                            }
                        }
                    },
                }
            ],
        },
    )
    ValidateConfigUseCase().execute(config)
    answers = iter(["test"])
    prepared = PrepareDeploymentUseCase().prepare(
        "app", ResolutionRequest(config, interactive=True, input_fn=lambda _: next(answers))
    )
    assert "resolution" not in prepared.model_dump()
    script.unlink()
    monkeypatch.setenv("LITERAL", "changed")
    found = devices()
    lines = []
    chosen = select(
        found, prepared.target, interactive=True, input_fn=lambda _: "2", display=lines.append
    )
    assert "192.0.2.2:2202" in lines[1]
    plan = bind(prepared, TargetBinding(target=prepared.target, observation=chosen))
    step = plan.prepared.steps[0]
    assert step.script.content == "echo original"
    assert step.script.sha256 == prepared.steps[0].script.sha256
    assert (
        step.script.args
        == step.spec.args
        == (
            "192.0.2.2",
            ADDRESS,
            ADDRESS,
            prepared.run_id,
            "ssh",
            "robot",
            "eth0",
            "unit-2",
            chosen.candidate.candidate_id,
        )
    )
    assert step.script.environment == step.spec.environment == {"KEY": "test@192.0.2.2:2202"}
    assert preview(prepared)["steps"][0]["spec"]["args"][0] == ADDRESS


@pytest.mark.parametrize(
    "step",
    [
        {"type": "local", "command": [ADDRESS]},
        {"type": "run", "command": ["true"], "cwd": ADDRESS},
        {"type": "script", "path": ADDRESS},
        {"type": "script", "path": "test", "interpreter": ADDRESS},
        {"type": "upload", "source": ADDRESS, "destination": "/tmp/a"},
        {"type": "download", "source": "/tmp/a", "destination": ADDRESS},
        {"type": "local", "command": ["true", "${DEPLOY_TARGET_UNKNOWN}"]},
    ],
)
def test_invalid_scope_before_discovery(tmp_path, step):
    config = project(tmp_path, {"targets": {"lan": LAN}, "steps": [{"id": "invalid", **step}]})
    with pytest.raises(ResolutionError, match="DEPLOY_TARGET"):
        ValidateConfigUseCase().execute(config)
    with pytest.raises(ResolutionError, match="DEPLOY_TARGET"):
        PrepareDeploymentUseCase().prepare("app", ResolutionRequest(config, interactive=False))


@pytest.mark.parametrize("variable", [PORT, "${DEPLOY_TARGET_DEVICE_ID}"])
def test_missing_value_fails_only_at_binding(tmp_path, variable):
    config = project(
        tmp_path,
        {
            "targets": {"usb": {"transport": "adb", "serial": "unit"}},
            "steps": [{"type": "local", "id": "print", "command": ["echo", variable]}],
        },
    )
    prepared = PrepareDeploymentUseCase().prepare(
        "app", ResolutionRequest(config, interactive=False)
    )
    candidate = Candidate.create(Endpoint(transport="adb", address="unit"), "explicit")
    with pytest.raises(ResolutionError, match=r"steps.0.command.1: selected target"):
        bind(
            prepared,
            TargetBinding(
                target=prepared.target,
                observation=ProbeResult(candidate=candidate, status="eligible"),
            ),
        )


def test_probe_identity_passed_to_remote_steps(tmp_path):
    key = "${DEPLOY_TARGET_DEVICE_ID}"
    (tmp_path / "verify.sh").write_text('test "$1" = robot-001 && test "$ID" = robot-001')
    plan, factory, executor, found = setup(
        tmp_path,
        [
            {"id": "run", "type": "run", "command": ["test", key, "=", "robot-001"]},
            {
                "id": "verify",
                "type": "script",
                "path": "verify.sh",
                "args": [key],
                "environment": {"ID": key},
            },
            {"id": "wait", "type": "wait_ready", "command": ["test", ADDRESS, "=", "local"]},
        ],
        script=True,
    )
    assert DeploymentService(factory, executor).execute(plan, found).status == "succeeded"


def test_dynamic_select_runs_once_and_target_cannot_be_overridden(tmp_path):
    from rigyard.parameters.sources import DynamicOption

    config = project(
        tmp_path,
        {
            "targets": {"lan": LAN},
            "steps": [
                {
                    "type": "local",
                    "id": "local",
                    "command": ["echo", ADDRESS],
                    "environment": {
                        "IMAGE": {
                            "prompt": {
                                "mode": "select",
                                "message": "Image",
                                "source": {"provider": "docker-image"},
                            }
                        }
                    },
                }
            ],
        },
    )
    with config.open("a") as f:
        f.write("variables: {DEPLOY_TARGET_ADDRESS: wrong}\n")
    calls = []

    def images(source):
        calls.append(source)
        return [DynamicOption("build")]

    prepared = PrepareDeploymentUseCase({"docker-image": images}).prepare(
        "app", ResolutionRequest(config, interactive=True, input_fn=lambda _: "1")
    )
    for item in devices().eligible:
        plan = bind(prepared, TargetBinding(target=prepared.target, observation=item))
        spec = plan.prepared.steps[0].spec
        assert spec.environment["IMAGE"] == "build"
        assert spec.command[1] == item.candidate.endpoint.address
    assert len(calls) == 1


def test_probe_and_target_fields_cannot_depend_on_selection(tmp_path):
    for target in [
        {"transport": "ssh", "host": ADDRESS},
        {**LAN, "selection": {"strategy": "script", "script": {"path": "test", "args": [ADDRESS]}}},
    ]:
        config = project(
            tmp_path,
            {
                "targets": {"lan": target},
                "steps": [{"id": "local", "type": "local", "command": ["true"]}],
            },
        )
        with pytest.raises(ResolutionError, match="DEPLOY_TARGET_ADDRESS"):
            ValidateConfigUseCase().execute(config)
