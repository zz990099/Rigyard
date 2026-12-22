"""Strict deployment templates, resolved steps and immutable plans."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, InstanceOf, model_validator

from ..devices.models import (
    NAME,
    Number,
    ProbingSpec,
    ScriptSnapshot,
    Strings,
    TargetBinding,
    TargetSpec,
    TargetTemplate,
    Text,
    validate_environment,
    validate_remote,
    validate_strings,
)
from ..immutable import FrozenModel
from ..parameters.context import ResolvedContext
from ..parameters.templates import TemplateContext

StepType = Literal["local", "run", "script", "upload", "download", "wait_ready", "reboot"]


class StepTemplate(FrozenModel):
    id: str = Field(pattern=NAME.pattern)
    type: StepType
    terminal: Literal["pipe", "inherit"] = "pipe"
    command: Strings | None = None
    path: Text | None = None
    interpreter: Text = "/bin/sh"
    args: Strings = ()
    source: Text | None = None
    destination: Text | None = None
    cwd: Text | None = None
    environment: Mapping[str, Text] = Field(default_factory=dict)
    timeout_seconds: Number | None = None
    interval_seconds: Number = 2

    @model_validator(mode="after")
    def step_shape(self) -> StepTemplate:
        validate_step(self)
        return self


class StepSpec(FrozenModel):
    id: str = Field(pattern=NAME.pattern)
    type: StepType
    terminal: Literal["pipe", "inherit"] = "pipe"
    command: tuple[str, ...] | None = None
    path: str | None = None
    interpreter: str = "/bin/sh"
    args: tuple[str, ...] = ()
    source: str | None = None
    destination: str | None = None
    cwd: str | None = None
    environment: Mapping[str, str] = Field(default_factory=dict)
    timeout_seconds: float | None = Field(default=None, gt=0, le=86400)
    interval_seconds: float = Field(default=2, gt=0, le=300)

    @model_validator(mode="after")
    def step_shape(self) -> StepSpec:
        validate_step(self)
        if self.command is not None and (not self.command or not self.command[0]):
            raise ValueError("command must contain an executable")
        validate_strings((*(self.command or ()), *self.args, *self.environment.values()))
        validate_environment(self.environment)
        if self.type != "local" and self.cwd is not None:
            validate_remote(self.cwd)
        if self.type == "script":
            validate_remote(self.interpreter)
        if self.type == "upload" and self.destination:
            validate_remote(self.destination)
        if self.type == "download" and self.source:
            validate_remote(self.source)
        return self


def validate_step(step: StepTemplate | StepSpec) -> None:
    required = {
        "local": ("command",),
        "run": ("command",),
        "script": ("path",),
        "upload": ("source", "destination"),
        "download": ("source", "destination"),
        "wait_ready": (),
        "reboot": (),
    }[step.type]
    for field in required:
        if getattr(step, field) is None:
            raise ValueError(f"{step.type} requires {field}")
    allowed = {"id", "type", "timeout_seconds"}
    if step.type in {"run", "local", "wait_ready"}:
        allowed |= {"command", "cwd", "environment"}
    if step.type == "local":
        allowed.add("terminal")
    if step.type == "wait_ready":
        allowed.add("interval_seconds")
    if step.type == "script":
        allowed |= {"path", "interpreter", "args", "cwd", "environment"}
    if step.type in {"upload", "download"}:
        allowed |= {"source", "destination"}
    defaults = {name: field.default for name, field in type(step).model_fields.items()}
    for name in step.model_fields_set - allowed:
        value = getattr(step, name)
        # Materialization serializes defaults too; reject only meaningful extra values.
        if value != defaults.get(name) and value not in ({}, ()):
            raise ValueError(f"{step.type} does not accept {name}")


class Defaults(FrozenModel):
    timeout_seconds: float = Field(default=120, gt=0, le=86400)


class DeploymentTemplate(FrozenModel):
    description: str | None = None
    default_target: str | None = None
    targets: Mapping[str, TargetTemplate] = Field(min_length=1)
    probing: ProbingSpec = Field(default_factory=ProbingSpec)
    defaults: Defaults = Field(default_factory=Defaults)
    log_dir: Text = "${WORKSPACE_ROOT}/rigyard_logs/deployments"
    steps: tuple[StepTemplate, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def names(self) -> DeploymentTemplate:
        if any(not NAME.fullmatch(key) for key in self.targets):
            raise ValueError("invalid target name")
        if self.default_target is not None and self.default_target not in self.targets:
            raise ValueError("default_target must reference a configured target")
        if len({s.id for s in self.steps}) != len(self.steps):
            raise ValueError("duplicate deployment step ID")
        for name, target in self.targets.items():
            validate_connection_steps(target, self.steps, name)
        return self


class DeploymentSpec(FrozenModel):
    description: str | None = None
    default_target: str | None = None
    targets: Mapping[str, TargetSpec]
    probing: ProbingSpec = Field(default_factory=ProbingSpec)
    defaults: Defaults = Field(default_factory=Defaults)
    log_dir: str
    steps: tuple[StepSpec, ...]

    @model_validator(mode="after")
    def connection_steps(self) -> DeploymentSpec:
        for name, target in self.targets.items():
            validate_connection_steps(target, self.steps, name)
        return self


def validate_connection_steps(
    target: TargetTemplate | TargetSpec,
    steps: tuple[StepTemplate | StepSpec, ...],
    name: str,
) -> None:
    if target.connection_check == "external":
        for step in steps:
            if step.type != "local":
                raise ValueError(
                    f"target {name!r} with connection_check: external requires local steps; "
                    f"{step.id!r} uses {step.type}"
                )


class PlannedStep(FrozenModel):
    spec: StepSpec
    script: ScriptSnapshot | None = None
    source_sha256: str | None = None


@dataclass(frozen=True)
class DeploymentResolution:
    steps: tuple[StepTemplate, ...]
    prefix: str
    parameters: ResolvedContext
    context: TemplateContext


class PreparedTarget(FrozenModel):
    target: TargetSpec
    probing: ProbingSpec
    probe: ScriptSnapshot | None = None
    host_environment: Mapping[str, str] = Field(default_factory=dict, exclude=True, repr=False)


class PreparedDeployment(PreparedTarget):
    name: str
    target_name: str
    steps: tuple[PlannedStep, ...]
    run_id: str
    log_dir: str
    source_file: str
    resolution: InstanceOf[DeploymentResolution] | None = Field(
        default=None, exclude=True, repr=False
    )


class DeploymentPlan(FrozenModel):
    prepared: PreparedDeployment
    binding: TargetBinding


class StepResult(FrozenModel):
    id: str
    status: Literal["succeeded", "failed", "unknown"]
    returncode: int | None = None
    duration_seconds: float = 0
    error: str | None = None


class DeploymentResult(FrozenModel):
    name: str
    run_id: str
    status: Literal["succeeded", "failed", "unknown"]
    phase: str
    steps: tuple[StepResult, ...] = ()
    error: str | None = None
