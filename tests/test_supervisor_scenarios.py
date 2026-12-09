from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from test_scenarios import project

from rigyard.application.autostart import PlanAutostartUseCase
from rigyard.application.requests import ResolutionRequest
from rigyard.application.scenarios import PlanScenarioUseCase
from rigyard.errors import ScenarioExecutionError, ScenarioPlanError, SchemaValidationError
from rigyard.execution import CommandResult
from rigyard.scenarios import service as service_module
from rigyard.scenarios import supervisor as module
from rigyard.scenarios.models import ScenarioControlPlan, ScenarioPlan
from rigyard.scenarios.records import FileRunStore
from rigyard.scenarios.service import ScenarioService
from rigyard.scenarios.supervisor import SupervisorExecutor, SupervisorScene
from rigyard.scenarios.supervisor_program import ProgramCommand, container_worker_argv
from rigyard.scenarios.supervisor_rpc import SupervisorRPC

YAML = """robot:
  startup: {mode: sequential, interval_seconds: 1}
  instances:
    alpha:
      container: robot-alpha
      startup: {mode: sequential, interval_seconds: 2}
      groups:
        drivers: {command: [sleep, '60']}
        navigation:
          command: [echo, hello]
          supervisor: {autorestart: false, redirect_stderr: false, start_secs: 0}
    beta:
      container: robot-beta
      groups:
        drivers: {command: [sleep, '60']}
  profiles:
    deployment:
      executor: supervisor
      supervisor: {autorestart: unexpected, start_retries: 2, exit_codes: [0, 42]}
    development: {attach: false}
"""


def build_plan(tmp_path: Path, yaml: str = YAML) -> ScenarioPlan:
    config = project(tmp_path / "config-root", yaml)
    request = ResolutionRequest(config, workspace_root=tmp_path, interactive=False)
    return PlanScenarioUseCase().plan("robot", "deployment", request)


def test_supervisor_plan_resolves_log_defaults_and_group_overrides(tmp_path):
    plan = build_plan(tmp_path)
    assert plan.executor == "supervisor"
    assert not plan.attach
    assert plan.supervisor_logs.directory.parent.parent == tmp_path / "rigyard_logs"
    drivers, navigation = plan.instances[0].groups
    assert (drivers.supervisor.autorestart, drivers.supervisor.start_retries) == ("unexpected", 2)
    assert drivers.supervisor.exit_codes == (0, 42)
    assert not navigation.supervisor.autorestart
    assert navigation.supervisor.start_secs == 0
    assert not navigation.supervisor.redirect_stderr
    assert navigation.supervisor.start_retries == 2

    target = PlanScenarioUseCase().plan(
        "robot",
        "deployment",
        ResolutionRequest(plan.identity.config_path, workspace_root=tmp_path, interactive=False),
        operation="logs",
    )
    assert target.supervisor_logs == plan.supervisor_logs
    assert target.executor == plan.executor


def test_supervisor_log_override_and_autostart_replay(tmp_path):
    plan = build_plan(tmp_path, YAML.replace("start_retries: 2", "start_retries: 2, log_dir: logs"))
    assert plan.supervisor_logs.directory.parent.parent == tmp_path / "logs"
    request = ResolutionRequest(
        plan.identity.config_path, workspace_root=tmp_path, interactive=False
    )
    boot = PlanAutostartUseCase().plan("robot", "deployment", request)
    assert boot.scenario == plan
    assert '"--registered-executor" "supervisor"' in boot.content
    with pytest.raises(ScenarioPlanError, match="applies to tmux"):
        PlanAutostartUseCase().plan("robot", "deployment", request, isolated_socket=True)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("executor: supervisor", "executor: tmux", "options require"),
        ("executor: supervisor", "executor: supervisor\n      attach: true", "scene logs"),
        ("[0, 42]", "[256]", "between 0 and 255"),
    ],
)
def test_rejects_invalid_supervisor_configuration(tmp_path, old, new, message):
    with pytest.raises(SchemaValidationError, match=message):
        build_plan(tmp_path, YAML.replace(old, new))


class RecordingRunner:
    def __init__(self):
        self.commands = []

    def run(self, argv, **_):
        self.commands.append(argv)
        if argv[:3] == ("docker", "inspect", "--format={{.State.Running}}"):
            return CommandResult(0, "true\n")
        if argv[:3] == ("docker", "inspect", "--format={{.Id}}"):
            return CommandResult(0, f"id-{argv[-1]}\n")
        if argv[0] == "tail":
            return CommandResult(0, Path(argv[-1]).read_text())
        if argv[:2] == ("docker", "compose"):
            if "config" in argv:
                return CommandResult(0, "robot\n")
            if "ps" in argv:
                return CommandResult(0, "compose-container-123\n")
        return CommandResult(0)


class RecordingRPC:
    def __init__(self):
        self.path = None
        self.running = False
        self.groups = {}
        self.commands = []
        self.start_state = "RUNNING"

    def available(self):
        return self.running

    def listening(self):
        return self.running

    def call(self, method, *args, **_):
        self.commands.append((method, *args))
        if method == "getAllProcessInfo":
            return [item.copy() for items in self.groups.values() for item in items]
        if method == "startProcess":
            group, name = args[0].split(":")
            item = next(item for item in self.groups[group] if item["name"] == name)
            item["statename"] = self.start_state
        if method == "stopProcessGroup":
            for item in self.groups[args[0]]:
                item["statename"] = "STOPPED"
        if method == "removeProcessGroup":
            del self.groups[args[0]]
        if method == "addProcessGroup":
            self.add(args[0], ["drivers"] if args[0] == "beta" else ["drivers", "navigation"])
        if method == "shutdown":
            self.running = False
            self.groups.clear()

    def add(self, name, programs):
        self.groups[name] = [
            {"group": name, "name": item, "statename": "STOPPED", "exitstatus": 0, "spawnerr": ""}
            for item in programs
        ]


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "_RUNTIME_PARENT", tmp_path)
    rpc = RecordingRPC()

    def connect(path, _identity):
        rpc.path = path
        return rpc

    monkeypatch.setattr(module, "SupervisorRPC", connect)
    runner = RecordingRunner()
    sleeps = []
    backend = SupervisorExecutor(runner=runner, sleep_fn=sleeps.append)

    def spawn(scene):
        rpc.running = True
        for path in sorted(scene.includes.glob("*.ini")):
            rpc.call("addProcessGroup", path.stem)

    monkeypatch.setattr(backend, "_spawn", spawn)
    monkeypatch.setattr(ProgramCommand, "stop", lambda *_: 0)
    return backend, rpc, runner, sleeps


def test_supervisor_start_partial_stop_and_logs(tmp_path, runtime, monkeypatch):
    backend, rpc, runner, sleeps = runtime
    monkeypatch.setattr(module, "SupervisorExecutor", lambda: backend)
    plan = build_plan(tmp_path)
    service = ScenarioService()
    service.start(plan)
    assert sleeps == [2, 1]
    scene = SupervisorScene(plan)
    config = (scene.includes / "alpha.ini").read_text()
    assert "programs=alpha-0,alpha-1" in config
    assert "autorestart=unexpected" in config
    assert "autorestart=false" in config
    assert "stderr.log" in config
    assert "exitcodes=0,42" in config
    assert "startretries=2" in config
    spec = ProgramCommand.read(scene.includes / "alpha-0.json")
    assert spec.docker == ("docker", "exec", "id-robot-alpha")
    assert spec.argv == ("sleep", "60")
    command = spec.command("run", "id", spec.argv)
    assert command[3:5] == ("/bin/sh", "-c")
    assert command[-2:] == spec.argv
    assert "alpha/drivers RUNNING" in service.status(plan).detail

    selected = replace(plan, partial=True, instances=(plan.instances[1],))
    service.start(selected)
    assert ("removeProcessGroup", "beta") in rpc.commands
    assert ("removeProcessGroup", "alpha") not in rpc.commands
    assert "alpha/drivers" not in service.status(selected).detail

    log_file = scene.logs.directory / "alpha/drivers/stdout.log"
    log_file.write_text("ready\n")
    assert service.logs(plan, "alpha", "drivers").detail == "ready"
    assert service.logs(plan, "alpha", "drivers", follow=True).detail == "ready"
    with pytest.raises(ScenarioPlanError, match="--instance"):
        service.logs(plan)
    with pytest.raises(ScenarioPlanError, match="unknown Supervisor group"):
        service.logs(plan, "alpha", "other")
    with pytest.raises(ScenarioExecutionError, match="no logs"):
        service.logs(plan, "beta")
    with pytest.raises(ScenarioPlanError, match="logs --follow"):
        service.attach(plan)
    assert service.stop(plan).detail == "stopped"
    assert ("docker", "stop", "robot-alpha") in runner.commands
    assert ("docker", "stop", "robot-beta") in runner.commands
    assert service.status(plan).detail == "not running"
    store = FileRunStore(plan.identity.config_path)
    assert store.records()[0].state == "stopped"
    assert not store.stoppable_records()
    assert service.stop(plan).detail == "not running"

    plan.identity.source_path.unlink()
    target = PlanScenarioUseCase().plan(
        "robot", "deployment", ResolutionRequest(plan.identity.config_path), operation="logs"
    )
    assert service.logs(target, "alpha", "drivers").detail == "ready"


def test_supervisor_failed_program_reports_log_path_and_preserves_record(
    tmp_path, runtime, monkeypatch
):
    backend, rpc, _, _ = runtime
    monkeypatch.setattr(module, "SupervisorExecutor", lambda: backend)
    plan = build_plan(tmp_path)
    rpc.start_state = "FATAL"
    with pytest.raises(ScenarioExecutionError, match=r"alpha/drivers: FATAL.*stdout.log"):
        ScenarioService().start(plan)
    assert not rpc.running
    store = FileRunStore(plan.identity.config_path)
    assert store.records()[0].state == "failed"
    assert ScenarioService().stop(plan).detail == "stopped"


def test_scope_conflicts_precede_supervisor_destructive_operations(tmp_path, runtime, monkeypatch):
    backend, _, runner, _ = runtime
    monkeypatch.setattr(module, "SupervisorExecutor", lambda: backend)
    plan = build_plan(tmp_path)
    service = ScenarioService()
    service.start(plan)
    with pytest.raises(ScenarioPlanError, match="runtime identity changed"):
        service.start(replace(plan, executor="tmux", session="other"))
    changed = replace(plan.instances[1], container=plan.instances[0].container)
    runner.commands.clear()
    with pytest.raises(ScenarioPlanError, match="unselected instance"):
        service.start(replace(plan, instances=(changed,), partial=True))
    assert not runner.commands


def test_partial_supervisor_rejects_shared_container_id_alias(tmp_path, runtime, monkeypatch):
    backend, _, _, _ = runtime
    plan = build_plan(tmp_path)
    monkeypatch.setattr(module, "SupervisorExecutor", lambda: backend)
    service = ScenarioService()
    service.start(plan)

    class DockerAliases:
        def run(self, command, **_):
            assert command[:4] == ("docker", "inspect", "--type=container", "--format={{.Id}}")
            return CommandResult(0, "a" * 64 + "\n")

    monkeypatch.setattr(service_module, "SubprocessRunner", DockerAliases)
    alias = replace(plan.instances[1], container="a" * 12)
    with pytest.raises(ScenarioPlanError, match="unselected instance"):
        service.start(replace(plan, instances=(alias,), partial=True))


def test_supervisor_compose_start_stop_and_no_recreation_on_partial(tmp_path, runtime):
    backend, _, runner, _ = runtime
    root = tmp_path / "config-root"
    root.mkdir()
    (root / "compose.yaml").write_text("services: {robot: {image: test}}\n")
    yaml = YAML.replace("robot:\n", "robot:\n  compose: {file: compose.yaml}\n", 1)
    yaml = yaml.replace("container: robot-alpha", "service: robot")
    yaml = yaml.replace("container: robot-beta", "service: robot")
    plan = build_plan(tmp_path, yaml)
    backend.start(plan)
    backend.start(replace(plan, partial=True, instances=(plan.instances[1],)))
    backend.stop(plan)
    assert sum("down" in argv for argv in runner.commands) == 2
    assert any("--no-recreate" in argv for argv in runner.commands)


def test_short_command_uses_accepted_exit_code(tmp_path, runtime):
    backend, rpc, _, _ = runtime
    plan = build_plan(tmp_path, YAML.replace("start_retries: 2", "start_retries: 2, start_secs: 0"))
    rpc.start_state = "EXITED"
    backend.start(plan)


@pytest.fixture
def shell_worker(tmp_path, monkeypatch):
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir()
    for tool in (
        "sh",
        "flock",
        "setsid",
        "id",
        "stat",
        "readlink",
        "sed",
        "tr",
        "grep",
        "mkdir",
        "mv",
        "rm",
        "sleep",
        "true",
    ):
        executable = shutil.which(tool)
        assert executable is not None, f"missing test utility: {tool}"
        (tools_dir / tool).symlink_to(executable)
    monkeypatch.setenv("PATH", str(tools_dir))
    assert shutil.which("python3") is None

    key = "test-" + uuid.uuid4().hex
    workdir = Path("/tmp") / f"rigyard-worker-{os.getuid()}" / key

    def command(action, attempt, *argv):
        return container_worker_argv(action, key, attempt, *argv)

    try:
        subprocess.run(container_worker_argv("probe"), check=True)
        yield command
    finally:
        subprocess.run(command("stop", "", "KILL", "0"), check=True, timeout=4)
        shutil.rmtree(workdir, ignore_errors=True)


def _wait_for_marker(marker: Path) -> None:
    deadline = time.monotonic() + 4
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists()


def test_shell_worker_blocks_restart_after_lost_launcher(tmp_path, shell_worker):
    started = tmp_path / "ready"
    argv = ("/bin/sh", "-c", ': >"$1"; exec sleep 60', "test-workload", str(started))
    # Killing the transport must leave a detectable old workload, while the
    # lock itself is released.
    with subprocess.Popen(shell_worker("run", "first", *argv), start_new_session=True) as launcher:
        try:
            _wait_for_marker(started)
            launcher.kill()
            launcher.wait(timeout=4)
            retry = subprocess.run(
                shell_worker("run", "second", "true"), capture_output=True, timeout=4
            )
            assert retry.returncode == 125
            assert b"previous process group is still alive" in retry.stderr
            subprocess.run(shell_worker("stop", "", "TERM", "1"), check=True, timeout=4)
            subprocess.run(shell_worker("run", "second", "true"), check=True, timeout=4)
        finally:
            if launcher.poll() is None:
                launcher.kill()


def test_shell_worker_cancellation_and_exit_code(shell_worker):
    subprocess.run(shell_worker("stop", "cancelled", "TERM", "0"), check=True, timeout=4)
    cancelled = subprocess.run(shell_worker("run", "cancelled", "true"), timeout=4)
    assert cancelled.returncode == 125
    exited = subprocess.run(shell_worker("run", "normal", "sh", "-c", "exit 42"), timeout=4)
    assert exited.returncode == 42


def test_shell_worker_int_reaches_workload_and_new_session_child(tmp_path, shell_worker):
    grep = Path(shutil.which("grep"))
    real_grep = grep.resolve()
    grep.unlink()
    grep.write_text(f"#!/bin/sh\nsleep 0.4\nexec '{real_grep}' \"$@\"\n")
    grep.chmod(0o700)
    ready, stopped, detached = (tmp_path / name for name in ("ready", "stopped", "detached"))
    program = (
        """trap 'echo signalled >"$2"; exit 42' INT; """
        """setsid /bin/sh -c 'echo "$$" >"$1"; exec sleep 60' child "$3" & """
        """: >"$1"; wait"""
    )
    argv = ("/bin/sh", "-c", program, "test-workload", str(ready), str(stopped), str(detached))
    with subprocess.Popen(
        shell_worker("run", "signals", *argv), start_new_session=True
    ) as launcher:
        try:
            _wait_for_marker(ready)
            _wait_for_marker(detached)
            pid = detached.read_text().strip()
            subprocess.run(shell_worker("stop", "", "INT", "1"), check=True, timeout=5)
            assert launcher.wait(timeout=4) == 42
            assert stopped.read_text() == "signalled\n"
            try:
                fields = (Path("/proc") / pid / "stat").read_text().rsplit(")", 1)[1].split()
            except FileNotFoundError:
                pass
            else:
                assert fields[0] in {"Z", "X"}
            subprocess.run(shell_worker("run", "next", "true"), check=True, timeout=4)
        finally:
            if launcher.poll() is None:
                launcher.kill()


def test_shell_worker_propagates_signal_exit_code(tmp_path, shell_worker):
    marker = tmp_path / "ready"
    argv = ("/bin/sh", "-c", ': >"$1"; exec sleep 60', "test-workload", str(marker))
    with subprocess.Popen(shell_worker("run", "killed", *argv), start_new_session=True) as launcher:
        try:
            _wait_for_marker(marker)
            subprocess.run(shell_worker("stop", "", "TERM", "1"), check=True, timeout=4)
            assert launcher.wait(timeout=4) == 143
        finally:
            if launcher.poll() is None:
                launcher.kill()


def test_rpc_refuses_foreign_or_unavailable_manager(tmp_path, monkeypatch):
    rpc = SupervisorRPC(tmp_path / "socket", "ours")

    def request(method, *args):
        if method == "getIdentification":
            return "ours"
        return {"args": args}

    monkeypatch.setattr(rpc, "_request", request)
    assert rpc.available()
    assert rpc.call("status", "instance") == {"args": ("instance",)}
    monkeypatch.setattr(rpc, "_request", lambda *_: "foreign")
    with pytest.raises(ScenarioExecutionError, match="unexpected Supervisor identity"):
        rpc.available()

    def missing(*_):
        raise FileNotFoundError

    monkeypatch.setattr(rpc, "_request", missing)
    assert not rpc.available()
    with pytest.raises(ScenarioExecutionError, match="shutdown"):
        rpc.call("shutdown")


def test_launch_daemon_uses_private_config_and_path(tmp_path, runtime, monkeypatch):
    backend, rpc, _, _ = runtime
    scene = SupervisorScene(build_plan(tmp_path))
    scene.prepare()

    def popen(command, **kwargs):
        assert command[1:] == ("-c", str(scene.config), "-n")
        assert kwargs["start_new_session"]
        assert kwargs["env"]["RIGYARD_SUPERVISOR_LAUNCHER"]
        rpc.running = True
        return None

    monkeypatch.setattr(subprocess, "Popen", popen)
    SupervisorExecutor._spawn(backend, scene)
    assert scene.available()
    assert scene.config.stat().st_mode & 0o777 == 0o600
    assert f"identifier={scene.identity}" in scene.config.read_text()
    assert isinstance(ScenarioControlPlan.from_start(build_plan(tmp_path)), ScenarioControlPlan)
