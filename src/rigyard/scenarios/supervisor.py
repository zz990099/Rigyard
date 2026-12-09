"""Run headless container scenarios through one private Supervisor per scene profile."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, replace
from pathlib import Path
from typing import TypedDict, cast

from ..errors import RigyardError, ScenarioExecutionError, ScenarioPlanError
from ..execution import CommandRunner, SubprocessRunner
from .lifecycle import ComposeLifecycleBackend, ContainerLifecycleBackend
from .models import (
    ScenarioGroupPlan,
    ScenarioInstancePlan,
    ScenarioPlan,
    ScenarioResult,
    ScenarioTarget,
)
from .process import docker_exec_argv, process_argv
from .runtime import ScenarioCommandGateway
from .supervisor_program import ProgramCommand, container_worker_argv
from .supervisor_rpc import SHUTDOWN_STATE, SPAWN_ERROR, SupervisorRPC

ACTIVE = {"STARTING", "RUNNING", "BACKOFF", "STOPPING"}
_RUNTIME_PARENT = Path("/tmp")


class ProcessInfo(TypedDict):
    group: str
    name: str
    statename: str
    exitstatus: int
    spawnerr: str


def _private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ScenarioExecutionError(f"Supervisor needs a private directory owned by you: {path}")


def _write(path: Path, content: str) -> None:
    # Lifecycle writes are serialized by the run-store lock. The daemon can
    # reread an old or a new file, never a partially written one.
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".rigyard-")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class SupervisorScene:
    def __init__(self, target: ScenarioTarget) -> None:
        if target.identity is None or target.supervisor_logs is None:
            raise ScenarioPlanError(
                "Supervisor requires a resolved scenario identity and log directory"
            )
        # A short, stable path also works for boot services without a user session
        # and for workspace paths longer than the Linux Unix socket limit.
        self.root = _RUNTIME_PARENT / f"rigyard-supervisor-{os.getuid()}"
        self.directory = self.root / target.identity.key[:32]
        self.config = self.directory / "supervisord.ini"
        self.includes = self.directory / "programs"
        self.logs = target.supervisor_logs
        self.identity = target.identity.key
        self.rpc = SupervisorRPC(self.directory / "control.sock", self.identity)

    def available(self) -> bool:
        if not self.directory.exists() and not self.directory.is_symlink():
            return False
        _private_directory(self.root)
        _private_directory(self.directory)
        return self.rpc.available()

    def prepare(self) -> None:
        _private_directory(self.root)
        _private_directory(self.directory)
        _private_directory(self.includes)
        self.logs.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        log_link = self.directory / "logs"
        if log_link.is_symlink() and log_link.readlink() != self.logs.directory:
            log_link.unlink()
        if not log_link.is_symlink():
            log_link.symlink_to(self.logs.directory, target_is_directory=True)
        _write(
            self.config,
            f"""[unix_http_server]
file={self.rpc.path}
chmod=0600
[supervisord]
identifier={self.identity}
nodaemon=true
pidfile={self.directory / "supervisord.pid"}
logfile={log_link / "supervisord.log"}
logfile_maxbytes={self.logs.max_bytes}
logfile_backups={self.logs.backups}
umask=077
[rpcinterface:supervisor]
supervisor.rpcinterface_factory=supervisor.rpcinterface:make_main_rpcinterface
[supervisorctl]
serverurl=unix://{self.rpc.path}
[include]
files={self.includes / "*.ini"}
""",
        )

    def configure(self, instance: ScenarioInstancePlan, stop_grace: int) -> None:
        if instance.container is None:
            raise ScenarioPlanError(f"missing container target for {instance.name!r}")
        instance_logs = self.logs.directory / instance.name
        instance_logs.mkdir(mode=0o700, exist_ok=True)
        names = [f"{instance.name}-{index}" for index, _ in enumerate(instance.groups)]
        sections = [f"[group:{instance.name}]\nprograms={','.join(names)}"]
        for name, group in zip(names, instance.groups, strict=True):
            policy = group.supervisor
            spec = self.includes / f"{name}.json"
            digest = hashlib.sha256(f"{self.identity}/{instance.name}/{group.name}".encode())
            command = ProgramCommand(
                docker_exec_argv(instance.container, group, ()),
                digest.hexdigest(),
                process_argv(group),
                policy.stop_signal,
                stop_grace,
            )
            _write(spec, json.dumps(asdict(command)))
            group_logs = instance_logs / group.name
            group_logs.mkdir(mode=0o700, exist_ok=True)
            log = self.directory / "logs" / instance.name / group.name
            restart = str(policy.autorestart).lower()
            exits = ",".join(map(str, policy.exit_codes))
            stderr = "NONE" if policy.redirect_stderr else f"{log}/stderr.log"
            sections.append(
                f"""[program:{name}]
process_name={group.name}
command=%(ENV_RIGYARD_SUPERVISOR_LAUNCHER)s {spec}
autostart=false
autorestart={restart}
startsecs={policy.start_secs}
startretries={policy.start_retries}
exitcodes={exits}
stopsignal=TERM
stopwaitsecs={stop_grace + 5}
redirect_stderr={"true" if policy.redirect_stderr else "false"}
stdout_logfile={log}/stdout.log
stdout_logfile_maxbytes={self.logs.max_bytes}
stdout_logfile_backups={self.logs.backups}
stderr_logfile={stderr}
stderr_logfile_maxbytes={self.logs.max_bytes}
stderr_logfile_backups={self.logs.backups}"""
            )
        _write(self.includes / f"{instance.name}.ini", "\n\n".join(sections) + "\n")

    def processes(self) -> list[ProcessInfo]:
        return cast(list[ProcessInfo], self.rpc.call("getAllProcessInfo"))

    def stop_groups(self, names: set[str], timeout: float) -> None:
        running = {process["group"] for process in self.processes()} & names
        for name in sorted(running):
            self.rpc.call("stopProcessGroup", name, False)
        deadline = time.monotonic() + timeout
        while any(
            process["group"] in running and process["statename"] in ACTIVE
            for process in self.processes()
        ):
            if time.monotonic() >= deadline:
                raise ScenarioExecutionError(
                    f"Supervisor groups did not stop: {', '.join(running)}"
                )
            time.sleep(0.1)


class SupervisorExecutor:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        environment: Mapping[str, str] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.runner = runner or SubprocessRunner()
        self.environment = os.environ if environment is None else environment
        self.sleep = sleep_fn
        self.commands = ScenarioCommandGateway(self.runner)
        self.containers = ContainerLifecycleBackend(self.commands, sleep_fn)
        self.compose = ComposeLifecycleBackend(self.commands, self.environment)

    def preflight(self, plan: ScenarioPlan) -> None:
        self.commands.require(("supervisord", "--version"), "Supervisor")
        # Validate the directory before restarting any container.
        scene = SupervisorScene(plan)
        try:
            scene.logs.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not os.access(scene.logs.directory, os.W_OK | os.X_OK):
                raise PermissionError(scene.logs.directory)
        except OSError as exc:
            raise ScenarioExecutionError(f"cannot create Supervisor log directory: {exc}") from exc

    def start(self, plan: ScenarioPlan) -> ScenarioResult:
        scene = SupervisorScene(plan)
        self.preflight(plan)
        self.containers.require()
        if plan.compose:
            self.compose.preflight(plan)
        partial = plan.partial and scene.available()
        selected = {instance.name for instance in plan.instances}
        preparing_environment = False
        try:
            if partial:
                self._remove_groups(scene, selected, plan.stop_grace_seconds)
            else:
                self._shutdown(scene, plan.stop_grace_seconds)
            preparing_environment = True
            runtime_plan = self._prepare(plan)
            scene.prepare()
            if not partial:
                for path in scene.includes.glob("*.ini"):
                    path.unlink()
                for path in scene.includes.glob("*.json"):
                    path.unlink()
            for instance in runtime_plan.instances:
                scene.configure(instance, plan.stop_grace_seconds)
            if partial:
                scene.rpc.call("reloadConfig")
                for instance in runtime_plan.instances:
                    scene.rpc.call("addProcessGroup", instance.name)
            else:
                self._spawn(scene)
            self._start_groups(scene, plan)
        except BaseException as exc:
            try:
                if partial and scene.available():
                    self._remove_groups(scene, selected, plan.stop_grace_seconds)
                elif not partial:
                    self._shutdown(scene, plan.stop_grace_seconds)
                    if preparing_environment and not plan.partial and plan.owner_unit is None:
                        self._stop_environment(plan)
            except (OSError, RigyardError) as cleanup:
                raise ScenarioExecutionError(
                    f"{exc}; Supervisor cleanup failed: {cleanup}"
                ) from exc
            if isinstance(exc, OSError):
                raise ScenarioExecutionError(f"cannot start Supervisor scene: {exc}") from exc
            raise
        return self._result(plan, f"supervisor:{scene.identity[:12]}")

    def _prepare(self, plan: ScenarioPlan) -> ScenarioPlan:
        if plan.compose:
            if not plan.partial:
                self.compose.remove(plan)
            plan = self.compose.prepare(plan)
        else:
            self.containers.restart(plan)
        self.containers.check(plan)
        probed = set()
        instances = []
        for instance in plan.instances:
            container = self.containers.target(instance)
            if plan.compose is None:
                container = self.commands.checked(
                    ("docker", "inspect", "--format={{.Id}}", container),
                    f"cannot resolve container ID for {container!r}",
                ).stdout.strip()
            for group in instance.groups:
                key = (container, group.user)
                if key not in probed:
                    self.commands.checked(
                        docker_exec_argv(container, group, container_worker_argv("probe")),
                        "cannot run the Supervisor shell launcher inside the container for "
                        f"{instance.name}/{group.name}",
                    )
                    probed.add(key)
            instances.append(replace(instance, container=container))
        return replace(plan, instances=tuple(instances))

    def _spawn(self, scene: SupervisorScene) -> None:
        scene.rpc.path.unlink(missing_ok=True)
        environment = dict(self.environment)
        launcher = Path(__file__).with_name("supervisor_program.py")
        environment["RIGYARD_SUPERVISOR_LAUNCHER"] = shlex.join((sys.executable, str(launcher)))
        with (scene.directory / "startup.log").open("w") as output:
            daemon = subprocess.Popen(
                ("supervisord", "-c", str(scene.config), "-n"),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=environment,
            )
        try:
            deadline = time.monotonic() + 10
            while not scene.available():
                if daemon.poll() is not None or time.monotonic() >= deadline:
                    detail = (scene.directory / "startup.log").read_text().strip()
                    raise ScenarioExecutionError(f"Supervisor did not start: {detail}")
                self.sleep(0.05)
        except BaseException:
            if daemon.poll() is None:
                daemon.terminate()
                daemon.wait(timeout=5)
            raise

    def _start_groups(self, scene: SupervisorScene, plan: ScenarioPlan) -> None:
        pending: dict[tuple[str, str], tuple[ScenarioGroupPlan, float]] = {}
        for instance_index, instance in enumerate(plan.instances):
            for group_index, group in enumerate(instance.groups):
                key = (instance.name, group.name)
                scene.rpc.call(
                    "startProcess", f"{instance.name}:{group.name}", False, ignore_fault=SPAWN_ERROR
                )
                retries = group.supervisor.start_retries
                seconds = group.supervisor.start_secs
                timeout = 10 + (retries + 1) * (seconds + 1) + retries * (retries + 1) / 2
                pending[key] = (group, time.monotonic() + timeout)
                if instance.startup.mode == "sequential" and group_index + 1 < len(instance.groups):
                    self.sleep(instance.startup.interval_seconds)
            if plan.startup.mode == "sequential" and instance_index + 1 < len(plan.instances):
                self.sleep(plan.startup.interval_seconds)
        while pending:
            for process in scene.processes():
                key = (process["group"], process["name"])
                if key not in pending:
                    continue
                group, deadline = pending[key]
                state = process["statename"]
                if state == "RUNNING" or (
                    state == "EXITED"
                    and group.supervisor.start_secs == 0
                    and process["exitstatus"] in group.supervisor.exit_codes
                ):
                    del pending[key]
                elif state not in ACTIVE or time.monotonic() >= deadline:
                    raise ScenarioExecutionError(
                        f"Supervisor {key[0]}/{key[1]}: {state} "
                        f"(exit {process['exitstatus']}, {process['spawnerr'] or 'see logs'}). "
                        f"Logs: {scene.logs.directory / key[0] / key[1] / 'stdout.log'}"
                    )
            if pending:
                if any(time.monotonic() >= deadline for _, deadline in pending.values()):
                    raise ScenarioExecutionError(f"Supervisor startup timed out: {sorted(pending)}")
                self.sleep(0.1)

    def _remove_groups(self, scene: SupervisorScene, names: set[str], grace: int) -> None:
        active = {process["group"] for process in scene.processes()} & names
        scene.stop_groups(active, grace + 7)
        for name in sorted(active):
            for spec in sorted(scene.includes.glob(f"{name}-*.json")):
                # Only the numeric program suffix belongs to this instance.
                if spec.stem.removeprefix(f"{name}-").isdigit():
                    program = ProgramCommand.read(spec)
                    if program.stop():
                        raise ScenarioExecutionError(
                            f"could not clear Supervisor instance {name!r}"
                        )
                    spec.unlink()
            scene.rpc.call("removeProcessGroup", name)
            (scene.includes / f"{name}.ini").unlink(missing_ok=True)

    def _shutdown(self, scene: SupervisorScene, grace: int) -> None:
        if not scene.available():
            return
        scene.stop_groups({process["group"] for process in scene.processes()}, grace + 7)
        try:
            scene.rpc.call("shutdown", ignore_fault=SHUTDOWN_STATE)
        except RigyardError:
            if scene.rpc.listening():
                raise
        deadline = time.monotonic() + 5
        while scene.rpc.listening():
            if time.monotonic() >= deadline:
                raise ScenarioExecutionError("Supervisor did not close its control socket")
            self.sleep(0.1)

    def _stop_environment(self, plan: ScenarioTarget) -> None:
        if plan.compose:
            self.compose.require()
            self.compose.remove(plan)
        else:
            self.containers.stop(plan)

    def stop(self, plan: ScenarioTarget) -> ScenarioResult:
        if plan.partial:
            raise ScenarioPlanError("scene stop does not support partial instance selection")
        scene = SupervisorScene(plan)
        self.containers.require()
        failure = None
        try:
            self._shutdown(scene, plan.stop_grace_seconds)
        except RigyardError as exc:
            failure = exc
        self._stop_environment(plan)
        if failure is not None:
            raise failure
        try:
            shutil.rmtree(scene.directory)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ScenarioExecutionError(
                f"could not remove Supervisor runtime files: {exc}"
            ) from exc
        return self._result(plan, "stopped")

    def status(self, plan: ScenarioTarget) -> ScenarioResult:
        scene = SupervisorScene(plan)
        if not scene.available():
            return self._result(plan, "not running")
        selected = {instance.name for instance in plan.instances}
        statuses = [
            f"{item['group']}/{item['name']} {item['statename']} (exit {item['exitstatus']})"
            for item in scene.processes()
            if not plan.partial or item["group"] in selected
        ]
        return self._result(plan, "\n".join(statuses) or "not running")

    def attach(
        self,
        plan: ScenarioTarget,
        instance_name: str | None = None,
        group_name: str | None = None,
    ) -> ScenarioResult:
        raise ScenarioPlanError("use scene logs --follow for Supervisor processes")

    def logs(
        self,
        plan: ScenarioTarget,
        instance_name: str | None = None,
        group_name: str | None = None,
        *,
        follow: bool = False,
    ) -> ScenarioResult:
        scene = SupervisorScene(plan)
        if instance_name is None and len(plan.instances) == 1:
            instance_name = plan.instances[0].name
        instance = next((item for item in plan.instances if item.name == instance_name), None)
        if instance is None:
            raise ScenarioPlanError("select a valid scenario instance with --instance")
        if group_name is None and instance.groups:
            group_name = instance.groups[0].name
        if group_name not in {item.name for item in instance.groups}:
            raise ScenarioPlanError(f"unknown Supervisor group {group_name!r}")
        paths = tuple(
            str(path)
            for name in ("stdout.log", "stderr.log")
            if (path := scene.logs.directory / instance.name / group_name / name).is_file()
        )
        if not paths:
            raise ScenarioExecutionError(f"no logs yet for {instance.name}/{group_name}")
        try:
            result = self.commands.checked(
                ("tail", "-n", "100", *(("-F",) if follow else ()), "--", *paths),
                "cannot read Supervisor logs",
                capture=not follow,
            )
        except KeyboardInterrupt:
            if not follow:
                raise
            return self._result(plan, "")
        return self._result(plan, result.stdout.rstrip())

    @staticmethod
    def _result(plan: ScenarioTarget, detail: str) -> ScenarioResult:
        return ScenarioResult(plan.scene_name, plan.profile_name, detail)
