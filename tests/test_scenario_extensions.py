"""Scenario-only extension fragments and their normal CLI entry points."""

import io

import pytest
import yaml
from test_loader import manifest, write

from rigyard.application.autostart import PlanAutostartUseCase
from rigyard.application.requests import ResolutionRequest
from rigyard.application.scenarios import PlanScenarioUseCase
from rigyard.cli.main import run
from rigyard.config.catalog import DefinitionCatalog
from rigyard.config.loader import load_config, load_values
from rigyard.errors import ConfigIOError, SchemaValidationError

SCENES = """\
description: Shared processes
x-setup: &setup [install/setup.bash]
x-process: &process
  setup: *setup
  interpreter: [/bin/bash, -eo, pipefail]
  command: [echo, ready]
x-unused:
  command: ${not-a-template}
  prompt: {mode: input, message: Ignored fragment}
x-scene:
  instances:
    unused:
      container: unused
      groups: {unused: *process}
  profiles: {default: {}}
robot:
  instances:
    robot1:
      container: existing
      groups:
        driver: *process
        x-observer:
          <<: *process
          command: [echo, observed]
  profiles:
    default: {attach: false}
    supervised: {executor: supervisor, attach: false}
"""


def test_scenario_extensions_are_absent_from_catalog_and_parameter_inspection(tmp_path):
    root = manifest(tmp_path, "  scenarios: scenes.yaml")
    write(tmp_path / "scenes.yaml", SCENES + "x-scalar: hello\nx-null: null\n")
    config = load_config(root)

    assert list(config.scenarios) == ["robot"]
    assert config.source_files["scenarios"][0].names == ("robot",)
    assert config.scenario_tree[0].names == ("robot",)
    assert [entry.name for entry in DefinitionCatalog(config, root).entries] == ["robot"]
    assert config.source_files["scenarios"][0].description == "Shared processes"
    for action in ("validate", "inspect"):
        output = io.StringIO()
        assert run(["--config", str(root), action], stdout=output) == 0
        assert "Ignored fragment" not in output.getvalue()


@pytest.mark.parametrize("profile", ["default", "supervised"])
@pytest.mark.parametrize("compose", [False, True])
def test_extension_reuse_preserves_start_and_autostart_plans(tmp_path, profile, compose):
    root = manifest(tmp_path, "  scenarios: scenes.yaml")
    content = SCENES
    if compose:
        content = content.replace("robot:\n", "robot:\n  compose: {file: compose.yaml}\n", 1)
        content = content.replace("container: existing", "service: existing")
        write(tmp_path / "compose.yaml", "services: {existing: {image: ubuntu}}\n")
    source = write(tmp_path / "scenes.yaml", content)
    request = ResolutionRequest(root, interactive=False, workspace_root=tmp_path)
    plan = PlanScenarioUseCase().plan("robot", profile, request)
    boot = PlanAutostartUseCase().plan("robot", profile, request)

    assert [(group.name, group.command, group.setup) for group in plan.instances[0].groups] == [
        ("driver", ("echo", "ready"), ("install/setup.bash",)),
        ("x-observer", ("echo", "observed"), ("install/setup.bash",)),
    ]
    assert boot.scenario.instances == plan.instances
    for operation in (["start"], ["autostart", "enable"]):
        assert (
            run(
                [
                    "--config",
                    str(root),
                    "scene",
                    *operation,
                    "robot",
                    profile,
                    "--dry-run",
                    "--non-interactive",
                ],
                stdout=io.StringIO(),
            )
            == 0
        )

    # Compare with a fully expanded source using the same source/runtime identity.
    expanded = yaml.safe_load(content)
    write(source, yaml.safe_dump({"robot": expanded["robot"]}, sort_keys=False))
    assert PlanScenarioUseCase().plan("robot", profile, request) == plan
    assert PlanAutostartUseCase().plan("robot", profile, request) == boot


def test_directory_extensions_resolve_before_directory_validation(tmp_path):
    root = manifest(tmp_path, "  scenarios: index.yaml")
    write(
        tmp_path / "index.yaml", "x-leaves: &leaves [scenes.yaml]\nsources: {scenarios: *leaves}\n"
    )
    write(tmp_path / "scenes.yaml", SCENES)

    config = load_config(root)
    assert config.scenario_tree[0].children[0].names == ("robot",)
    assert list(config.scenarios) == ["robot"]


@pytest.mark.parametrize(
    ("content", "error", "message"),
    [
        ("x-bad: {a: 1, a: 2}\n" + SCENES, ConfigIOError, "duplicate key"),
        (SCENES.replace("driver: *process", "driver: *missing"), ConfigIOError, "undefined alias"),
        (SCENES.replace("setup: *setup", "setupp: *setup"), SchemaValidationError, "setupp"),
        ("unknown: {}\n" + SCENES, SchemaValidationError, "unknown.instances"),
    ],
)
def test_extension_errors_and_referenced_fields_are_validated(tmp_path, content, error, message):
    root = manifest(tmp_path, "  scenarios: scenes.yaml")
    source = write(tmp_path / "scenes.yaml", content)
    with pytest.raises(error, match=message) as failure:
        load_config(root)
    assert str(source) in str(failure.value)


def test_directory_anchors_are_local_to_each_yaml_document(tmp_path):
    root = manifest(tmp_path, "  scenarios: index.yaml")
    write(
        tmp_path / "index.yaml", "x-description: &label Local\nsources: {scenarios: scenes.yaml}\n"
    )
    write(tmp_path / "scenes.yaml", "description: *label\n" + SCENES)
    with pytest.raises(ConfigIOError, match="undefined alias"):
        load_config(root)


def test_extensions_apply_only_at_scenario_file_roots(tmp_path):
    root = manifest(tmp_path, "  containers: containers.yaml\n  scenarios: scenes.yaml")
    write(tmp_path / "containers.yaml", "x-container: {image: ubuntu}\n")
    source = write(tmp_path / "scenes.yaml", SCENES)
    assert list(load_config(root).containers) == ["x-container"]
    values = write(tmp_path / "values.yaml", "x-value: retained\n")
    assert load_values(values) == {"x-value": "retained"}

    write(root, root.read_text() + "x-root: {}\n")
    with pytest.raises(SchemaValidationError, match="x-root"):
        load_config(root)
    write(root, root.read_text().replace("x-root: {}\n", ""))
    write(source, SCENES.replace("      container: existing", "      x-container: existing"))
    with pytest.raises(SchemaValidationError, match="x-container"):
        load_config(root)


def test_non_string_scenario_keys_still_fail_validation(tmp_path):
    root = manifest(tmp_path, "  scenarios: scenes.yaml")
    write(tmp_path / "scenes.yaml", "123: {}\n" + SCENES)
    with pytest.raises(SchemaValidationError):
        load_config(root)
