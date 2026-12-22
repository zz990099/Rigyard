"""Local-only preparation and binding; never discovers or connects to devices."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

from ..devices.models import ProbingSpec, ScriptSnapshot, ScriptSpec, TargetBinding, TargetSpec
from ..devices.transport import validate_upload_source
from ..errors import DeviceExecutionError, ResolutionError
from .models import (
    DeploymentPlan,
    DeploymentSpec,
    DeploymentTemplate,
    PlannedStep,
    PreparedDeployment,
    PreparedTarget,
)
from .templates import bind_steps


def choose_profile(
    template: DeploymentTemplate,
    requested: str | None,
    *,
    interactive: bool = False,
    input_fn: Callable[[str], str] = input,
) -> str:
    if requested:
        if requested not in template.targets:
            raise ResolutionError(f"unknown deployment target {requested!r}")
        return requested
    names = list(template.targets)
    if len(names) == 1:
        return names[0]
    if interactive:
        options = ", ".join(f"{i}) {name}" for i, name in enumerate(names, 1))
        answer = input_fn(f"Target ({options}): ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(names):
            return names[int(answer) - 1]
        raise ResolutionError("target selection cancelled or invalid")
    if template.default_target:
        return template.default_target
    raise ResolutionError("--target is required for this deployment")


def host_path(value: str, source_dir: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else source_dir / path).resolve()


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare_target(target: TargetSpec, probing: ProbingSpec, source: Path) -> PreparedTarget:
    base = source.parent
    target_data = target.model_dump()
    for field in ("identity_file", "config_file"):
        if target_data[field] is not None:
            path = host_path(target_data[field], base)
            if not path.is_file():
                raise ResolutionError(f"missing SSH {field}: {path}")
            target_data[field] = str(path)
    target = type(target).model_validate(target_data)
    try:
        probe = (
            ScriptSnapshot.capture(target.selection.script, base)
            if target.selection.script
            else None
        )
    except (OSError, UnicodeError, ValueError) as exc:
        raise ResolutionError(f"cannot prepare deployment target: {exc}") from exc
    return PreparedTarget(target=target, probing=probing, probe=probe)


def prepare(
    name: str, target_name: str, spec: DeploymentSpec, source: Path, run_id: str
) -> PreparedDeployment:
    target = prepare_target(spec.targets[target_name], spec.probing, source)
    base = source.parent
    try:
        steps = []
        for step in spec.steps:
            values = step.model_dump()
            if step.type == "local" and step.cwd:
                values["cwd"] = str(host_path(step.cwd, base))
            if step.type == "upload" and step.source:
                # Preserve the leaf so upload validation can detect symlinks.
                values["source"] = str(base / Path(step.source).expanduser())
            if step.type == "download" and step.destination:
                values["destination"] = str(host_path(step.destination, base))
            script = None
            if step.type == "script":
                script = ScriptSnapshot.capture(
                    ScriptSpec(
                        path=step.path or "",
                        interpreter=step.interpreter,
                        args=step.args,
                        cwd=step.cwd,
                        environment=step.environment,
                        timeout_seconds=step.timeout_seconds or spec.defaults.timeout_seconds,
                    ),
                    base,
                )
            values["timeout_seconds"] = step.timeout_seconds or spec.defaults.timeout_seconds
            resolved = type(step).model_validate(values)
            source_hash = None
            if resolved.type == "upload" and resolved.source:
                source_path = Path(resolved.source)
                if validate_upload_source(source_path, allow_missing=True):
                    source_hash = file_hash(source_path)
            steps.append(PlannedStep(spec=resolved, script=script, source_sha256=source_hash))
    except (OSError, UnicodeError, ValueError, DeviceExecutionError) as exc:
        raise ResolutionError(f"cannot prepare deployment: {exc}") from exc
    return PreparedDeployment(
        name=name,
        target_name=target_name,
        target=target.target,
        probing=target.probing,
        probe=target.probe,
        steps=tuple(steps),
        run_id=run_id,
        log_dir=str(host_path(spec.log_dir, base)),
        source_file=str(source),
    )


def bind(prepared: PreparedDeployment, binding: TargetBinding) -> DeploymentPlan:
    if binding.observation.status != "eligible" or binding.target != prepared.target:
        raise ResolutionError("execution requires an eligible, matching target binding")
    endpoint = binding.observation.candidate.endpoint
    expected = prepared.target.serial or prepared.target.host
    if endpoint.transport != prepared.target.transport or (
        expected is not None
        and (endpoint.address != expected or endpoint.port != prepared.target.port)
    ):
        raise ResolutionError("selected endpoint does not match the prepared target")
    if binding.probe != prepared.probe:
        raise ResolutionError("binding must use the prepared probe snapshot")
    if prepared.resolution is not None:
        steps = bind_steps(prepared.steps, prepared.resolution, binding)
        prepared = prepared.model_copy(update={"steps": steps, "resolution": None})
    return DeploymentPlan(prepared=prepared, binding=binding)


def bound_preview(plan: DeploymentPlan) -> dict[str, object]:
    return {
        **preview(plan.prepared),
        "target_status": "bound",
        "verification": plan.binding.target.connection_check,
        "executable": True,
        "binding": plan.binding.observation.model_dump(),
    }


def preview(prepared: PreparedDeployment) -> dict[str, object]:
    def script_summary(script: ScriptSnapshot | None) -> dict[str, str] | None:
        return {"path": script.path, "sha256": script.sha256} if script else None

    return {
        "deployment": prepared.name,
        "target": prepared.target_name,
        "run_id": prepared.run_id,
        "target_status": ("unresolved" if prepared.target.discovery else "unverified"),
        "executable": False,
        "connection": prepared.target.model_dump(),
        "probe": script_summary(prepared.probe),
        "steps": [
            {
                "spec": s.spec.model_dump(),
                "script": script_summary(s.script),
                "source_sha256": s.source_sha256,
            }
            for s in prepared.steps
        ],
    }
