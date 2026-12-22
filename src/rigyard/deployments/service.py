"""Sequential deployment on the selected target."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from ..devices.discovery import TransportFactory
from ..devices.models import DiscoveryResult
from ..devices.ports import Transport
from ..devices.probe import probe, require_identity
from ..devices.transport import require, validate_upload_source
from ..errors import DeviceExecutionError
from ..execution.process import Deadline, ProcessExecutor, ProcessResult, ProcessStartError, Sink
from ..execution.terminal import foreground_terminal, run_in_terminal
from .models import (
    DeploymentPlan,
    DeploymentResult,
    PlannedStep,
    PreparedDeployment,
    StepResult,
    validate_connection_steps,
)
from .planner import file_hash
from .records import RunRecords


class StepNotStarted(DeviceExecutionError):
    """A step precondition failed before running the operation."""


class BootIdUnavailable(DeviceExecutionError):
    """A transport interruption prevented reading the boot ID."""


def _connection_rejected(diagnostic: str) -> bool:
    return any(
        text in diagnostic.lower()
        for text in (
            "permission denied",
            "authentication failed",
            "host key verification failed",
            "remote host identification has changed",
            "unsupported",
        )
    )


def ensure_execution_terminal(prepared: PreparedDeployment, *, interactive: bool) -> None:
    if any(step.spec.terminal == "inherit" for step in prepared.steps):
        if not interactive:
            raise DeviceExecutionError("terminal: inherit cannot run with --non-interactive")
        with foreground_terminal():
            pass


class DeploymentService:
    def __init__(
        self,
        factory: TransportFactory,
        executor: ProcessExecutor,
        display: Callable[[str], None] | None = None,
        output: Sink | None = None,
    ) -> None:
        self.factory = factory
        self.executor = executor
        self.display = display or (lambda _: None)
        self.output = output

    def execute(
        self,
        plan: DeploymentPlan,
        discovery: DiscoveryResult | None = None,
        *,
        interactive: bool = True,
    ) -> DeploymentResult:
        prepared, binding = plan.prepared, plan.binding
        if prepared.resolution is not None:
            raise DeviceExecutionError("deployment steps require target binding")
        if binding.observation.status != "eligible" or binding.target != prepared.target:
            raise DeviceExecutionError("unverified or mismatched deployment binding")
        if binding.probe != prepared.probe:
            raise DeviceExecutionError("probe snapshot changed after planning")
        external = binding.target.connection_check == "external"
        try:
            validate_connection_steps(
                binding.target, tuple(step.spec for step in prepared.steps), prepared.target_name
            )
        except ValueError as exc:
            raise DeviceExecutionError(str(exc)) from exc
        if external and binding.probe is not None:
            raise DeviceExecutionError("external connection checks cannot run a remote probe")
        ensure_execution_terminal(prepared, interactive=interactive)
        try:
            records = RunRecords(plan, discovery)
        except OSError as exc:
            raise DeviceExecutionError(f"cannot create deployment records: {exc}") from exc
        transport = None
        steps: list[StepResult] = []
        phase = "preflight"
        try:
            if external:
                records.event("preflight_skipped", verification="external")
            else:
                transport = self.factory(binding.observation.candidate.endpoint, binding.target)
                deadline = Deadline.after(
                    binding.target.connect_timeout_seconds
                    + (binding.probe.timeout_seconds if binding.probe else 0)
                )
                if binding.probe:
                    current = probe(
                        binding.observation.candidate, transport, binding.probe, deadline
                    )
                    records.write("preflight.json", current.model_dump())
                    require_identity(current, binding.observation)
                else:
                    require(transport.check_connection(deadline), "selected target connection")
                records.event("preflight_succeeded")
            for index, step in enumerate(prepared.steps, 1):
                phase = step.spec.id
                self.display(f"[{index}/{len(prepared.steps)}] {phase}")
                records.event("step_started", step=phase, type=step.spec.type)
                start = time.monotonic()

                def sink(channel: str, chunk: bytes, step_id: str = phase) -> None:
                    records.output(step_id, channel, chunk)
                    if self.output:
                        self.output(channel, chunk)

                try:
                    result = self._step(step, transport, plan, sink)
                except (OSError, ValueError, DeviceExecutionError) as exc:
                    steps.append(
                        StepResult(
                            id=phase,
                            status="failed"
                            if isinstance(exc, (StepNotStarted, ProcessStartError))
                            else "unknown",
                            error=str(exc),
                            duration_seconds=time.monotonic() - start,
                        )
                    )
                    raise
                status: Literal["succeeded", "unknown", "failed"] = (
                    "succeeded"
                    if result.ok
                    else (
                        "unknown"
                        if result.reason
                        or (
                            binding.observation.candidate.endpoint.transport == "ssh"
                            and step.spec.type in {"run", "script"}
                            and result.returncode == 255
                        )
                        else "failed"
                    )
                )
                steps.append(
                    StepResult(
                        id=phase,
                        status=status,
                        returncode=result.returncode,
                        error=None if result.ok else result.diagnostic(),
                        duration_seconds=time.monotonic() - start,
                    )
                )
                records.event("step_finished", **steps[-1].model_dump())
                require(result, f"step {phase}")
        except KeyboardInterrupt:
            records.finish(
                DeploymentResult(
                    name=prepared.name,
                    run_id=prepared.run_id,
                    status="unknown",
                    phase=phase,
                    steps=tuple(steps),
                    error="interrupted",
                )
            )
            raise
        except (OSError, ValueError, DeviceExecutionError) as exc:
            outcome = DeploymentResult(
                name=prepared.name,
                run_id=prepared.run_id,
                status="unknown" if steps and steps[-1].status == "unknown" else "failed",
                phase=phase,
                steps=tuple(steps),
                error=str(exc),
            )
            records.finish(outcome)
            return outcome
        outcome = DeploymentResult(
            name=prepared.name,
            run_id=prepared.run_id,
            status="succeeded",
            phase="complete",
            steps=tuple(steps),
        )
        records.finish(outcome)
        return outcome

    def _step(
        self, step: PlannedStep, transport: Transport | None, plan: DeploymentPlan, sink: Sink
    ) -> ProcessResult:
        spec = step.spec
        deadline = Deadline.after(spec.timeout_seconds or 120)
        if spec.type == "local":
            cwd = Path(spec.cwd) if spec.cwd else None
            environment = {**plan.prepared.host_environment, **spec.environment}
            if spec.terminal == "inherit":
                return run_in_terminal(
                    spec.command or (), deadline=deadline, cwd=cwd, environment=environment
                )
            return self.executor.run(
                spec.command or (),
                deadline=deadline,
                cwd=cwd,
                environment=environment,
                stdout_limit=None,
                sink=sink,
            )
        if transport is None:
            raise DeviceExecutionError("a remote deployment step requires a Rigyard transport")
        if spec.type == "run":
            return transport.run(
                spec.command or (),
                deadline=deadline,
                cwd=spec.cwd,
                environment=spec.environment,
                stdout_limit=None,
                sink=sink,
            )
        if spec.type == "script":
            if step.script is None:
                raise StepNotStarted("missing planned script snapshot")
            return transport.run_script(step.script, deadline, sink=sink, stdout_limit=None)
        if spec.type == "upload":
            path = Path(spec.source or "")
            try:
                validate_upload_source(path)
                digest = file_hash(path)
            except (DeviceExecutionError, OSError) as exc:
                raise StepNotStarted(str(exc)) from exc
            if step.source_sha256 and digest != step.source_sha256:
                raise StepNotStarted(f"upload artifact changed after planning: {path}")
            sink("stdout", f"sha256={digest}\n".encode())
            transport.upload(path, spec.destination or "", deadline)
        elif spec.type == "download":
            transport.download(spec.source or "", Path(spec.destination or ""), deadline)
        elif spec.type == "wait_ready":
            self._wait(step, transport, deadline)
        elif spec.type == "reboot":
            self._reboot(transport, plan, deadline)
        return ProcessResult(0)

    def _wait(self, step: PlannedStep, transport: Transport, deadline: Deadline) -> None:
        last = "not ready"
        while deadline.remaining:
            spec = step.spec
            result = transport.check_connection(deadline.within(5))
            if result.ok and spec.command:
                result = transport.run(
                    spec.command,
                    deadline=deadline.within(5),
                    cwd=spec.cwd,
                    environment=spec.environment,
                )
            if result.ok:
                return
            last = result.diagnostic()
            if result.returncode in {126, 127} or any(
                text in last for text in ("Permission denied", "Host key verification failed")
            ):
                raise DeviceExecutionError(f"readiness check failed: {last}")
            time.sleep(min(step.spec.interval_seconds, deadline.remaining))
        raise DeviceExecutionError(f"readiness timeout: {last}")

    @staticmethod
    def _boot_id(transport: Transport, deadline: Deadline) -> str:
        result = transport.run(("cat", "/proc/sys/kernel/random/boot_id"), deadline=deadline)
        if (
            not result.ok
            and (result.reason == "timeout" or result.returncode == 255)
            and not _connection_rejected(result.diagnostic())
        ):
            raise BootIdUnavailable(f"read Linux boot_id: {result.diagnostic()}")
        require(result, "read Linux boot_id")
        value = result.stdout.decode("ascii").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
            raise DeviceExecutionError("unsupported or invalid Linux boot_id")
        return value

    def _reboot(self, transport: Transport, plan: DeploymentPlan, deadline: Deadline) -> None:
        old = self._boot_id(transport, deadline.within(5))
        request = transport.request_reboot(deadline.within(5))
        if not request.ok and (
            _connection_rejected(request.diagnostic())
            or (request.returncode != 255 and request.reason != "timeout")
        ):
            require(request, "reboot request")
        while deadline.remaining:
            if self._reboot_observed(transport, plan, old, deadline):
                return
            time.sleep(min(2, deadline.remaining))
        raise DeviceExecutionError("reboot timeout: same device with changed boot_id not observed")

    def _reboot_observed(
        self, transport: Transport, plan: DeploymentPlan, old: str, deadline: Deadline
    ) -> bool:
        connection = transport.check_connection(deadline.within(5))
        if not connection.ok:
            if _connection_rejected(connection.diagnostic()):
                require(connection, "reconnect after reboot")
            return False
        try:
            if self._boot_id(transport, deadline.within(5)) == old:
                return False
        except BootIdUnavailable:
            return False

        binding = plan.binding
        if binding.probe:
            current = probe(binding.observation.candidate, transport, binding.probe, deadline)
            if current.status == "unreachable" and not _connection_rejected(current.reason or ""):
                return False
            require_identity(current, binding.observation)
        return True
