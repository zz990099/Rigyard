import pytest
import yaml
from pydantic import ValidationError

from rigyard.application.deployments import PrepareDeploymentUseCase
from rigyard.application.parameters import ResolveParametersUseCase, ValidateConfigUseCase
from rigyard.application.requests import ResolutionRequest
from rigyard.config.loader import load_config
from rigyard.deployments.models import DeploymentTemplate, StepSpec
from rigyard.deployments.planner import bind, choose_profile, preview
from rigyard.devices.models import Candidate, Endpoint, ProbeResult, TargetBinding, TargetSpec
from rigyard.errors import ResolutionError


def project(tmp_path, definition=None):
    manifest = tmp_path / "rigyard.yaml"
    manifest.write_text("version: 3\nmetadata: {name: test}\nsources: {deployments: deploy.yaml}\n")
    data = definition or {
        "targets": {"usb": {"transport": "adb", "serial": "unit"}},
        "steps": [{"id": "test", "type": "run", "command": ["true"]}],
    }
    (tmp_path / "deploy.yaml").write_text(yaml.safe_dump({"app": data}))
    return manifest


def test_source_loading_preview_and_binding(tmp_path):
    config = project(tmp_path)
    ValidateConfigUseCase().execute(config)
    assert load_config(config).deployments["app"]
    prepared = PrepareDeploymentUseCase().prepare(
        "app", ResolutionRequest(config, interactive=False)
    )
    assert preview(prepared)["target_status"] == "unverified"
    assert prepared.steps[0].spec.timeout_seconds == 120
    observation = ProbeResult(
        candidate=Candidate.create(Endpoint(transport="adb", address="unit"), "test"),
        status="eligible",
    )
    plan = bind(prepared, TargetBinding(target=prepared.target, observation=observation))
    assert plan.binding.observation == observation
    with pytest.raises(ResolutionError):
        bind(
            prepared,
            plan.binding.model_copy(
                update={"observation": observation.model_copy(update={"status": "rejected"})}
            ),
        )
    with pytest.raises(ResolutionError):
        bind(prepared, plan.binding.model_copy(update={"probe": object()}))


def test_unselected_target_lazy_and_selected_script_snapshot(tmp_path):
    probe = tmp_path / "probe.sh"
    probe.write_text("printf '${KEEP_LITERAL}'\n")
    definitions = {
        "default_target": "usb",
        "targets": {
            "usb": {
                "transport": "adb",
                "discovery": {"provider": "adb-usb"},
                "selection": {"strategy": "script", "script": {"path": "${SOURCE_DIR}/probe.sh"}},
            },
            "broken": {
                "transport": "ssh",
                "host": "${env:ABSENT_FOR_TEST}",
                "selection": {"strategy": "script", "script": {"path": "no-such.sh"}},
            },
        },
        "steps": [{"id": "test", "type": "run", "command": ["echo", "${DEPLOY_RUN_ID}"]}],
    }
    config = project(tmp_path, definitions)
    ValidateConfigUseCase().execute(config)
    request = ResolutionRequest(config, interactive=False)
    result = PrepareDeploymentUseCase().prepare("app", request)
    assert result.probe.content == probe.read_text()
    assert result.steps[0].spec.command[1] == result.run_id
    assert preview(result)["target_status"] == "unresolved"
    probe.write_text("changed")
    assert result.probe.content != probe.read_text()
    ResolveParametersUseCase().execute(request)
    with pytest.raises(ResolutionError):
        PrepareDeploymentUseCase().prepare("app", request, "broken")


def test_runtime_values_precedence_and_paths(tmp_path, monkeypatch):
    definition = {
        "targets": {
            "usb": {
                "transport": "adb",
                "serial": {"default": "old", "prompt": {"mode": "input", "message": "Serial"}},
            }
        },
        "steps": [
            {"id": "local", "type": "local", "command": ["true"], "cwd": "."},
            {"id": "send", "type": "upload", "source": "artifact", "destination": "/tmp/artifact"},
            {"id": "recv", "type": "download", "source": "/tmp/receipt", "destination": "receipt"},
            {"id": "script", "type": "script", "path": "install.sh"},
        ],
    }
    config = project(tmp_path, definition)
    (tmp_path / "artifact").write_text("file")
    (tmp_path / "install.sh").write_text("exit 0")
    values = tmp_path / "values.yaml"
    values.write_text("deployments:\n  app:\n    targets:\n      usb:\n        serial: values\n")
    monkeypatch.setenv("RIGYARD_PARAM_DEPLOYMENTS_APP_TARGETS_USB_SERIAL", "env")
    request = ResolutionRequest(
        config,
        values_path=values,
        interactive=False,
        overrides={"deployments.app.targets.usb.serial": "override"},
    )
    result = PrepareDeploymentUseCase().prepare("app", request)
    assert result.target.serial == "override"
    assert result.steps[0].spec.cwd == str(tmp_path)
    assert result.steps[1].source_sha256
    assert result.steps[2].spec.destination == str(tmp_path / "receipt")
    assert result.steps[3].script.path == str(tmp_path / "install.sh")
    assert result.probe is None


@pytest.mark.parametrize(
    "target",
    [
        {"transport": "adb", "serial": "x", "discovery": {"provider": "adb-usb"}},
        {"transport": "adb"},
        {"transport": "ssh", "host": "x", "serial": "x"},
        {"transport": "adb", "serial": "x", "port": 22},
        {"transport": "ssh", "discovery": {"provider": "mdns"}, "port": 22},
        {"transport": "ssh", "discovery": {"provider": "adb-usb"}},
        {"transport": "adb", "serial": "x", "selection": {"strategy": "unique"}},
        {"transport": "adb", "serial": "x", "selection": {"strategy": "script"}},
        {
            "transport": "adb",
            "serial": "x",
            "selection": {"strategy": "manual", "script": {"path": "a"}},
        },
        {"transport": "ssh", "host": "-bad"},
        {"transport": "ssh", "host": "bad@host"},
        {"transport": "ssh", "host": "x", "port": 70000},
        {"transport": "ssh", "host": "x", "connect_timeout_seconds": 0},
    ],
)
def test_invalid_target_rejected(target):
    with pytest.raises(ValidationError):
        TargetSpec.model_validate(target) if target.get("selection", {}).get("strategy") not in {
            "script",
            "manual",
        } else DeploymentTemplate.model_validate(
            {"targets": {"a": target}, "steps": [{"id": "x", "type": "run", "command": ["true"]}]}
        )


@pytest.mark.parametrize(
    "step",
    [
        {"id": "x", "type": "run"},
        {"id": "x", "type": "script"},
        {"id": "x", "type": "upload", "source": "a"},
        {"id": "x", "type": "run", "command": []},
        {"id": "x", "type": "run", "command": ["true"], "source": "a"},
        {"id": "x", "type": "download", "source": "relative", "destination": "a"},
        {"id": "x", "type": "upload", "source": "a", "destination": "relative"},
        {"id": "x", "type": "script", "path": "a", "interpreter": "bash"},
        {"id": "x", "type": "run", "command": ["true"], "environment": {"bad key": "x"}},
        {"id": "x", "type": "run", "command": ["\x00"]},
        {"id": "x", "type": "run", "command": ["true"], "cwd": "~"},
    ],
)
def test_invalid_step_rejected(step):
    with pytest.raises(ValidationError):
        StepSpec.model_validate(step)


def test_profile_selection_errors(tmp_path):
    template = DeploymentTemplate(
        targets={
            "a": {"transport": "adb", "serial": "a"},
            "b": {"transport": "adb", "serial": "b"},
        },
        steps=[{"id": "x", "type": "run", "command": ["true"]}],
    )
    assert choose_profile(template, None, interactive=True, input_fn=lambda _: "2") == "b"
    with pytest.raises(ResolutionError):
        choose_profile(template, None)
    with pytest.raises(ResolutionError):
        choose_profile(template, "missing")
    with pytest.raises(ResolutionError):
        choose_profile(template, None, interactive=True, input_fn=lambda _: "0")
    with pytest.raises(ValidationError):
        DeploymentTemplate(**{**template.model_dump(), "default_target": "x"})
    with pytest.raises(ValidationError):
        DeploymentTemplate(**{**template.model_dump(), "steps": [template.steps[0]] * 2})
    with pytest.raises(ValidationError):
        DeploymentTemplate(**{**template.model_dump(), "targets": {"!": template.targets["a"]}})
    with pytest.raises(ResolutionError):
        PrepareDeploymentUseCase().prepare(
            "missing", ResolutionRequest(project(tmp_path), interactive=False)
        )


def test_missing_script_and_key_fail_locally(tmp_path):
    config = project(
        tmp_path,
        {
            "targets": {"lan": {"transport": "ssh", "host": "alias", "identity_file": "no-key"}},
            "steps": [{"id": "s", "type": "script", "path": "none.sh"}],
        },
    )
    with pytest.raises(ResolutionError, match="identity_file"):
        PrepareDeploymentUseCase().prepare("app", ResolutionRequest(config, interactive=False))
    (tmp_path / "no-key").write_text("test")
    with pytest.raises(ResolutionError, match="prepare"):
        PrepareDeploymentUseCase().prepare("app", ResolutionRequest(config, interactive=False))
