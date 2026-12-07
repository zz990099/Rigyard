import io
from pathlib import Path

import pytest

from rigyard.cli.main import run
from rigyard.execution import CommandResult
from rigyard.images.models import BuildStepResult
from rigyard.providers.docker.image_backend import DockerImageBackend


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def config_file(tmp_path: Path) -> Path:
    config = write(
        tmp_path / "rigyard.yaml",
        """version: 3
metadata: {name: test-project}
sources:
  images: config/images.yaml
  containers: config/containers.yaml
""",
    )
    write(
        tmp_path / "config/images.yaml",
        """development:
  base:
    default: ubuntu:22.04
    prompt:
      mode: select
      message: Select base
      options: [ubuntu:22.04, ubuntu:24.04]
  tag: example/development:latest
  layers: [{name: system, dockerfile: system.Dockerfile}]
""",
    )
    write(
        tmp_path / "config/containers.yaml",
        """development:
  image: ubuntu:24.04
  privileged:
    default: false
    prompt: {mode: confirm, message: "Privileged?"}
""",
    )
    return config


def test_validate_and_inspect_use_global_project_config(tmp_path: Path, capsys):
    config = config_file(tmp_path)
    assert run(["--config", str(config), "validate"]) == 0
    assert "OK:" in capsys.readouterr().out
    assert run(["--config", str(config), "inspect", "--format", "json"]) == 0
    output = capsys.readouterr().out
    assert '"images.development.base"' in output
    assert '"mode": "select"' in output


def test_subcommand_honours_injected_output_stream(tmp_path: Path):
    output = io.StringIO()

    assert run(["--config", str(config_file(tmp_path)), "validate"], stdout=output) == 0

    assert "OK:" in output.getvalue()


def test_resolve_nested_values_and_cli_override(tmp_path: Path, capsys):
    config = config_file(tmp_path)
    values = write(
        tmp_path / "values.yaml",
        """images:
  development:
    base: ubuntu:24.04
containers:
  development:
    privileged: false
""",
    )
    assert (
        run(
            [
                "--config",
                str(config),
                "resolve",
                "--values",
                str(values),
                "--set",
                "containers.development.privileged=true",
                "--non-interactive",
                "--with-sources",
                "--format",
                "json",
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert '"value": true' in output and '"source": "cli"' in output


def test_noninteractive_missing_runtime_value(tmp_path: Path, capsys):
    config = write(
        tmp_path / "rigyard.yaml",
        """version: 3
metadata: {name: test-project}
sources: {containers: config/containers.yaml}
""",
    )
    write(
        tmp_path / "config/containers.yaml",
        """dev:
  image:
    prompt: {mode: input, message: Image}
""",
    )
    assert run(["--config", str(config), "container", "create", "dev", "--non-interactive"]) == 3
    assert "missing required" in capsys.readouterr().err


def test_image_build_resolves_only_selected_image(tmp_path: Path, monkeypatch, capsys):
    config = config_file(tmp_path)
    write(tmp_path / "system.Dockerfile", "RUN echo system\n")

    class FakeBackend:
        def __init__(self):
            self.steps = []

        def check_available(self):
            pass

        def build_step(self, step):
            self.steps.append(step)
            return BuildStepResult(step.index, step.layer_name, step.output_tag, ("fake",))

    backend = FakeBackend()
    monkeypatch.setattr("rigyard.cli.commands.images.DockerImageBackend", lambda: backend)
    assert (
        run(
            [
                "--config",
                str(config),
                "image",
                "build",
                "development",
                "--non-interactive",
            ]
        )
        == 0
    )
    assert backend.steps[0].base_image == "ubuntu:22.04"
    assert backend.steps[0].context == tmp_path
    assert "Built example/development:latest" in capsys.readouterr().out


@pytest.mark.parametrize("enabled", [True, False])
def test_image_build_passes_proxy_flags_only_to_selected_layer(tmp_path, monkeypatch, enabled):
    config = config_file(tmp_path)
    write(tmp_path / "system.Dockerfile", "RUN echo ok\n")
    layers = "\n".join(
        f"    - {{name: layer{index}, dockerfile: system.Dockerfile}}" for index in range(5)
    )
    write(
        tmp_path / "config/images.yaml",
        """development:
  base: ubuntu:22.04
  tag: example/development:latest
  build_proxy:
    enabled:
      default: true
      prompt: {mode: confirm, message: "Use the proxy?"}
    only_layers: [layer4]
    build_args: {http_proxy: "http://127.0.0.1:7897", https_proxy: "http://127.0.0.1:7897"}
  layers:
"""
        + layers,
    )
    builds = []

    class RecordingRunner:
        def run(self, command, **_kwargs):
            if command[:2] == ("docker", "build"):
                builds.append(command)
            return CommandResult(0)

    backend = DockerImageBackend(RecordingRunner())
    monkeypatch.setattr("rigyard.cli.commands.images.DockerImageBackend", lambda: backend)
    args = ["--config", str(config), "image", "build", "development"]
    if not enabled:
        args += ["--non-interactive", "--set", "images.development.build_proxy.enabled=false"]
    output = io.StringIO()
    assert run(args, stdin=io.StringIO("y\n"), stdout=output) == 0
    assert output.getvalue().count("Use the proxy?") == int(enabled)
    assert len(builds) == 5
    for command in builds[:4] if enabled else builds:
        assert "--network" not in command
        assert "--build-arg" not in command
    if enabled:
        assert builds[4][6:-1] == (
            "--network",
            "host",
            "--build-arg",
            "http_proxy=http://127.0.0.1:7897",
            "--build-arg",
            "https_proxy=http://127.0.0.1:7897",
        )


def test_image_build_source_disambiguates_duplicate_names(tmp_path: Path, monkeypatch, capsys):
    config = write(
        tmp_path / "rigyard.yaml",
        """version: 3
metadata: {name: duplicate-images}
sources:
  images:
    - config/a.yaml
    - config/b.yaml
""",
    )
    write(
        tmp_path / "config/a.yaml",
        """x86_64_dev:
  base: ubuntu:22.04
  tag: example/a:latest
  layers: [{name: system, dockerfile: system.Dockerfile}]
""",
    )
    write(
        tmp_path / "config/b.yaml",
        """x86_64_dev:
  base: ubuntu:24.04
  tag: example/b:latest
  layers: [{name: system, dockerfile: system.Dockerfile}]
""",
    )
    write(tmp_path / "system.Dockerfile", "RUN echo system\n")

    class FakeBackend:
        def __init__(self):
            self.steps = []

        def check_available(self):
            pass

        def build_step(self, step):
            self.steps.append(step)
            return BuildStepResult(step.index, step.layer_name, step.output_tag, ("fake",))

    backend = FakeBackend()
    monkeypatch.setattr("rigyard.cli.commands.images.DockerImageBackend", lambda: backend)
    assert (
        run(
            [
                "--config",
                str(config),
                "image",
                "build",
                "x86_64_dev",
                "--source",
                "config/b.yaml",
                "--non-interactive",
            ]
        )
        == 0
    )
    assert backend.steps[0].base_image == "ubuntu:24.04"
    assert "Built example/b:latest" in capsys.readouterr().out


def test_selected_operation_accepts_values_for_other_operations(tmp_path: Path, monkeypatch):
    config = config_file(tmp_path)
    write(tmp_path / "system.Dockerfile", "RUN echo system\n")
    values = write(
        tmp_path / "values.yaml",
        """images: {development: {base: ubuntu:24.04}}
containers: {development: {privileged: true}}
""",
    )

    class FakeBackend:
        def check_available(self):
            pass

        def build_step(self, step):
            return BuildStepResult(step.index, step.layer_name, step.output_tag, ("fake",))

    monkeypatch.setattr("rigyard.cli.commands.images.DockerImageBackend", FakeBackend)
    assert (
        run(
            [
                "--config",
                str(config),
                "image",
                "build",
                "development",
                "--values",
                str(values),
                "--non-interactive",
            ]
        )
        == 0
    )
