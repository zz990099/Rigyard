import io
from dataclasses import FrozenInstanceError

import pytest

from rigyard.application.containers import CreateContainerUseCase
from rigyard.application.parameters import ResolveParametersUseCase
from rigyard.application.requests import ResolutionRequest
from rigyard.cli.main import run
from rigyard.cli.menu.app import MenuApp
from rigyard.cli.menu.prompt import MenuIO
from rigyard.containers.models import ContainerCreateResult, ContainerSpec
from rigyard.containers.planner import ContainerRunPlanner
from rigyard.errors import (
    BackendUnavailableError,
    ContainerCreateError,
    ContainerPlanError,
    ResolutionError,
    SchemaValidationError,
)
from rigyard.execution import CommandResult
from rigyard.parameters.sources import DynamicOption
from rigyard.providers.docker.container_backend import DockerContainerBackend


def make_plan(tmp_path, host_environment=None, **kwargs):
    return ContainerRunPlanner().plan(
        "dev",
        ContainerSpec(image="ubuntu:24.04", **kwargs),
        tmp_path / "rigyard.yaml",
        host_environment or {},
    )


class FakeRunner:
    def __init__(self, result=None):
        self.result = result or CommandResult(0, "abc123\n")
        self.calls = []

    def run(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if command[:2] == ("docker", "ps"):
            return CommandResult(0)
        return self.result


class FakeBackend:
    def __init__(self):
        self.plans = []

    def create(self, plan):
        self.plans.append(plan)
        return ContainerCreateResult(plan.container_name, "abc123")


def test_defaults_create_immutable_detached_plan(tmp_path):
    plan = make_plan(tmp_path)
    assert DockerContainerBackend().command(plan) == (
        "docker",
        "run",
        "-i",
        "-t",
        "-d",
        "--name=dev",
        "ubuntu:24.04",
    )
    with pytest.raises(FrozenInstanceError):
        plan.image = "other"


@pytest.mark.parametrize(
    "setting,answer,enabled",
    [("true", None, True), ("false", None, False), ("prompt", "y", True), ("prompt", "n", False)],
)
def test_gpu_request_from_container_config(tmp_path, setting, answer, enabled):
    config = write_config(tmp_path)
    if setting == "prompt":
        setting = '{default: false, prompt: {mode: confirm, message: "Expose GPUs?"}}'
    (tmp_path / "config/containers.yaml").write_text(
        f"development:\n  image: ubuntu:24.04\n  gpus: {setting}\n"
    )
    answers = iter([answer] if answer is not None else [])
    plan = CreateContainerUseCase(FakeBackend()).plan(
        "development", ResolutionRequest(config, input_fn=lambda _: next(answers))
    )
    assert list(answers) == []
    gpu_args = ("--gpus", "all") if enabled else ()
    assert DockerContainerBackend().command(plan) == (
        "docker",
        "run",
        "-i",
        "-t",
        "-d",
        *gpu_args,
        "--name=development",
        "ubuntu:24.04",
    )


@pytest.mark.parametrize("answer", ["y", "n"])
def test_gpu_block_shares_one_choice_for_flag_and_environment(tmp_path, answer):
    config = write_config(tmp_path)
    (tmp_path / "config/containers.yaml").write_text("""development:
  image: ubuntu:24.04
  environment: {DISPLAY: ":0"}
  gpu:
    enabled:
      default: false
      prompt: {mode: confirm, message: "Enable GPU?"}
    environment:
      NVIDIA_DRIVER_CAPABILITIES: "compute,utility,graphics,display"
""")
    prompts = []

    def respond(prompt):
        prompts.append(prompt)
        return answer

    plan = CreateContainerUseCase(FakeBackend()).plan(
        "development", ResolutionRequest(config, input_fn=respond)
    )
    assert len(prompts) == 1
    command = DockerContainerBackend().command(plan)
    assert "--env=DISPLAY=:0" in command
    capability_argument = "--env=NVIDIA_DRIVER_CAPABILITIES=compute,utility,graphics,display"
    if answer == "y":
        assert command[5:7] == ("--gpus", "all")
        assert capability_argument in command
    else:
        assert "--gpus" not in command
        assert capability_argument not in command


def test_gpu_block_defaults_to_disabled_and_skips_host_lookup(tmp_path):
    plan = make_plan(tmp_path, gpu={"environment": {"DRIVER_CAPS": {"env": "UNSET_CAPS"}}})
    assert not plan.gpus
    assert not plan.environment


@pytest.mark.parametrize("operation", ["create", "resolve"])
def test_gpu_environment_templates_depend_on_resolved_switch(tmp_path, monkeypatch, operation):
    monkeypatch.delenv("RIGYARD_TEST_GPU_CAPABILITIES", raising=False)
    config = write_config(tmp_path)
    (tmp_path / "config/containers.yaml").write_text("""development:
  image: ubuntu:24.04
  gpu:
    enabled:
      default: false
      prompt: {mode: confirm, message: "Enable GPU?"}
    environment:
      NVIDIA_DRIVER_CAPABILITIES: "${env:RIGYARD_TEST_GPU_CAPABILITIES}"
""")
    path = "containers.development.gpu.enabled"
    disabled = ResolutionRequest(config, interactive=False)
    enabled = ResolutionRequest(config, interactive=False, overrides={path: True})

    if operation == "create":
        use_case = CreateContainerUseCase(FakeBackend())
        plan = use_case.plan("development", disabled)
        assert not plan.gpus
        assert not plan.environment
        with pytest.raises(ResolutionError, match="missing environment variable"):
            use_case.plan("development", enabled)
        monkeypatch.setenv("RIGYARD_TEST_GPU_CAPABILITIES", "graphics,utility")
        plan = use_case.plan("development", enabled)
        assert plan.gpus
        assert plan.environment == (("NVIDIA_DRIVER_CAPABILITIES", "graphics,utility"),)
    else:
        resolve = ResolveParametersUseCase()
        assert resolve.execute(disabled)[path] is False
        with pytest.raises(ResolutionError, match="missing environment variable"):
            resolve.execute(enabled)
        monkeypatch.setenv("RIGYARD_TEST_GPU_CAPABILITIES", "graphics,utility")
        assert resolve.execute(enabled)[path] is True


def test_enabled_gpu_rejects_conflicting_environment(tmp_path):
    with pytest.raises(ContainerPlanError, match=r"gpu.environment conflicts.*DRIVER_CAPS"):
        make_plan(
            tmp_path,
            environment={"DRIVER_CAPS": "utility"},
            gpu={"enabled": True, "environment": {"DRIVER_CAPS": "graphics"}},
        )


def test_config_rejects_two_explicit_gpu_settings_even_when_false(tmp_path):
    config = write_config(tmp_path)
    (tmp_path / "config/containers.yaml").write_text(
        "development: {image: ubuntu:24.04, gpus: false, gpu: {enabled: false}}"
    )
    with pytest.raises(SchemaValidationError, match="configure either gpus or gpu"):
        CreateContainerUseCase(FakeBackend()).plan("development", ResolutionRequest(config))


def test_flat_mount_syntax_normalizes_bind_volume_and_read_only(tmp_path):
    plan = make_plan(
        tmp_path,
        mounts=[
            "../:/workspace",
            "/dev:/dev",
            "cache:/cache:ro",
        ],
    )
    assert [(m.type, m.source, m.target, m.read_only) for m in plan.mounts] == [
        ("bind", str(tmp_path.parent), "/workspace", False),
        ("bind", "/dev", "/dev", False),
        ("volume", "cache", "/cache", True),
    ]
    command = DockerContainerBackend().command(plan)
    assert "--mount=type=volume,source=cache,target=/cache,readonly" in command


@pytest.mark.parametrize(
    "mount",
    [
        "/dev",
        ":/dev",
        "/dev:relative",
        "/dev:/dev:cached",
        "/a:/same",
        "/a,b:/target",
        "bad name:/target",
    ],
)
def test_invalid_mounts_fail_before_docker(tmp_path, mount):
    mounts = [mount]
    if mount == "/a:/same":
        mounts.append("/b:/same")
    with pytest.raises(ContainerPlanError):
        make_plan(tmp_path, mounts=mounts)


def test_robot_options_and_host_environment(tmp_path):
    plan = make_plan(
        tmp_path,
        host_environment={"DISPLAY": ":0", "USER": "developer"},
        name="robot-dev",
        privileged=True,
        devices=["/dev/dri"],
        group_add=["video"],
        network="host",
        ipc="host",
        workdir="/workspace",
        mounts=["/dev:/dev"],
        environment={"DISPLAY": {"env": "DISPLAY"}, "USER": {"env": "USER"}},
        command=["/bin/bash"],
    )
    command = DockerContainerBackend().command(plan)
    assert "--privileged" in command and "--device=/dev/dri" in command
    assert "--group-add=video" in command
    assert "--network=host" in command and "--ipc=host" in command
    assert "--env=DISPLAY=:0" in command and command[-2:] == ("ubuntu:24.04", "/bin/bash")


def test_missing_host_environment_is_actionable(tmp_path):
    with pytest.raises(ContainerPlanError, match="missing host environment"):
        make_plan(tmp_path, environment={"DISPLAY": {"env": "MISSING"}})


def test_backend_never_invokes_a_shell_and_redacts_environment(tmp_path):
    plan = make_plan(tmp_path, environment={"TOKEN": "sensitive"}, command=["echo", "$USER"])
    runner = FakeRunner(CommandResult(125, stderr="bad sensitive"))
    with pytest.raises(ContainerCreateError) as error:
        DockerContainerBackend(runner).create(plan)
    assert "sensitive" not in str(error.value)
    assert len(runner.calls) == 2
    assert runner.calls[-1][0][-2:] == ("echo", "$USER")


def test_backend_missing_and_empty_id(tmp_path):
    class MissingRunner:
        def run(self, *args, **kwargs):
            raise FileNotFoundError("docker")

    with pytest.raises(BackendUnavailableError):
        DockerContainerBackend(MissingRunner()).create(make_plan(tmp_path))
    with pytest.raises(ContainerCreateError, match="container ID"):
        DockerContainerBackend(FakeRunner(CommandResult(0))).create(make_plan(tmp_path))


def write_config(tmp_path):
    path = tmp_path / "rigyard.yaml"
    path.write_text("""version: 3
metadata: {name: container-test}
sources: {containers: config/containers.yaml}
""")
    source = tmp_path / "config/containers.yaml"
    source.parent.mkdir()
    source.write_text("""development:
    name:
      default: robot-dev
      prompt: {mode: input, message: Container name}
    image: ubuntu:24.04
    privileged:
      default: false
      prompt: {mode: confirm, message: "Privileged?"}
    mounts:
      default: ["../:/workspace"]
      prompt: {mode: input, repeat: true, message: Mount}
    environment: {TOKEN: never-print-this}
""")
    return path


def test_use_case_resolves_selected_inline_values(tmp_path):
    config = write_config(tmp_path)
    values = tmp_path / "values.yaml"
    values.write_text("""containers:
  development:
    privileged: true
""")
    use_case = CreateContainerUseCase(FakeBackend())
    plan = use_case.plan(
        "development",
        ResolutionRequest(
            config,
            values_path=values,
            overrides={"containers.development.name": "chosen"},
            interactive=False,
        ),
    )
    assert plan.container_name == "chosen" and plan.privileged is True


def test_use_case_selects_container_image_from_dynamic_provider(tmp_path):
    config = tmp_path / "rigyard.yaml"
    config.write_text(
        """version: 3
metadata: {name: dynamic-image}
sources: {containers: containers.yaml}
"""
    )
    (tmp_path / "containers.yaml").write_text(
        """development:
  image:
    default: example/robot:latest
    prompt:
      mode: select
      message: Select the image
      source:
        provider: docker-images
        filter: "^example/robot:"
"""
    )
    calls = []

    def images(source):
        calls.append(source)
        return (
            DynamicOption("example/robot:cuda", "bbbbbbbbbbbb, 3 hours ago, 4.2GB"),
            DynamicOption("example/robot:latest", "aaaaaaaaaaaa, 2 days ago, 4.1GB"),
        )

    plan = CreateContainerUseCase(FakeBackend(), sources={"docker-images": images}).plan(
        "development",
        ResolutionRequest(
            config,
            interactive=True,
            input_fn=lambda _: "example/robot:cuda",
        ),
    )

    assert plan.image == "example/robot:cuda"
    assert len(calls) == 1


def test_container_composes_name_and_appends_a_templated_mount(tmp_path):
    config = tmp_path / "rigyard.yaml"
    config.write_text(
        """version: 3
metadata: {name: composed-container}
sources: {containers: containers.yaml}
"""
    )
    (tmp_path / "containers.yaml").write_text(
        """cross-aarch64:
  image: ubuntu:24.04
  name:
    default: example_cross
    prompt:
      mode: input
      message: Container prefix
      input_template: ${INPUT}_dev
  mounts:
    base:
      - ${RIGYARD_ROOT}:/workspace
    default: ~/sysroots/aarch64
    prompt:
      mode: input
      message: Sysroot path
      merge: append
      input_template: ${INPUT}:/opt/sysroots/aarch64
"""
    )

    plan = CreateContainerUseCase(FakeBackend()).plan(
        "cross-aarch64",
        ResolutionRequest(
            config,
            overrides={
                "containers.cross-aarch64.name": "selected",
                "containers.cross-aarch64.mounts": "/data/sysroot",
            },
            interactive=False,
        ),
    )

    assert plan.container_name == "selected_dev"
    assert [(mount.source, mount.target) for mount in plan.mounts] == [
        (str(tmp_path), "/workspace"),
        ("/data/sysroot", "/opt/sysroots/aarch64"),
    ]


def test_cli_uses_default_project_config_and_path_overrides(tmp_path, monkeypatch, capsys):
    write_config(tmp_path)
    monkeypatch.chdir(tmp_path)
    backend = FakeBackend()
    monkeypatch.setattr(
        "rigyard.cli.commands.containers.DockerContainerBackend", lambda **_: backend
    )
    command = [
        "container",
        "create",
        "development",
        "--non-interactive",
        "--set",
        "containers.development.name=chosen",
        "--set",
        'containers.development.mounts=["./:/workspace"]',
    ]
    assert run([*command, "--dry-run"]) == 0
    assert "Container: chosen" in capsys.readouterr().out
    assert run(command) == 0
    assert backend.plans[0].container_name == "chosen"


@pytest.mark.parametrize("answer,expected", [("y", 1), ("n", 0)])
def test_menu_resolves_prompts_before_confirmation(tmp_path, answer, expected):
    config = write_config(tmp_path)
    backend = FakeBackend()
    output = io.StringIO()
    # Create container, select development, accept name/default mounts,
    # answer privileged, then confirm or cancel. The process exits after the action.
    inputs = io.StringIO(f"2\n1\n\n{answer}\n\n{answer}\n")
    app = MenuApp(MenuIO(inputs, output), container_backend_factory=lambda: backend)
    assert app.run(config) == 0
    assert len(backend.plans) == expected
    assert "never-print-this" not in output.getvalue()


@pytest.mark.parametrize("answer", [False, True])
def test_existing_container_requires_confirmation_and_forced_removal(tmp_path, answer):
    class ExistingRunner(FakeRunner):
        def run(self, command, **kwargs):
            self.calls.append((command, kwargs))
            if command[:2] == ("docker", "ps"):
                return CommandResult(0, "original dev\nunrelated dev-other\n")
            return CommandResult(0, "new-id\n")

    prompts = []
    runner = ExistingRunner()
    backend = DockerContainerBackend(
        runner,
        confirm_replace=lambda message: prompts.append(message) or answer,
    )
    if answer:
        assert backend.create(make_plan(tmp_path)).container_id == "new-id"
        assert runner.calls[1][0] == ("docker", "rm", "-f", "original")
        assert runner.calls[2][0][:2] == ("docker", "run")
    else:
        with pytest.raises(ContainerCreateError, match="cancelled"):
            backend.create(make_plan(tmp_path))
        assert len(runner.calls) == 1
    assert len(prompts) == 1
