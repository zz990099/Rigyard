"""Deployment-only template scope and selection-time step materialization."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import replace
from types import MappingProxyType

from ..devices.models import TargetBinding
from ..parameters.resolver import materialize
from ..parameters.templates import StringTemplateRenderer, TemplateContext
from .models import DeploymentResolution, PlannedStep, StepSpec

TARGET_NAMES = frozenset(
    "DEPLOY_TARGET_" + suffix
    for suffix in (
        "ADDRESS",
        "PORT",
        "USER",
        "TRANSPORT",
        "DEVICE_ID",
        "CANDIDATE_ID",
        "INTERFACE",
        "HOST_KEY_ALIAS",
    )
)

# Prompt defaults, options and input templates are checked before the selected
# value is materialized. The latter always has concrete argv indices.
_ALLOWED = re.compile(
    r"steps\.\d+\.(?:"
    r"environment\.\w+(?:\.prompt\.(?:input_template|options\.\d+))?"
    r"|args(?:\.(?:base\.|prompt\.options\.\d+\.)?\d+|\.prompt\.input_template)?"
    r"|command\.(?:(?:base\.|prompt\.options\.\d+\.)?[1-9]\d*|prompt\.input_template)"
    r")"
)


class DeploymentRenderer(StringTemplateRenderer):
    """Keep target references symbolic until an eligible endpoint is bound."""

    def __init__(
        self,
        context: TemplateContext,
        prefix: str,
        *,
        variable_names: Collection[str] = (),
        binding: TargetBinding | None = None,
    ) -> None:
        self.prefix = prefix + "."
        self.bound = binding is not None
        self.used = False
        if binding is None:
            values = {name: "${" + name + "}" for name in TARGET_NAMES}
        else:
            observation = binding.observation
            endpoint = observation.candidate.endpoint
            fields = {
                "DEPLOY_TARGET_ADDRESS": endpoint.address,
                "DEPLOY_TARGET_PORT": endpoint.port,
                "DEPLOY_TARGET_USER": binding.target.user,
                "DEPLOY_TARGET_TRANSPORT": endpoint.transport,
                "DEPLOY_TARGET_DEVICE_ID": observation.device_id,
                "DEPLOY_TARGET_CANDIDATE_ID": observation.candidate.candidate_id,
                "DEPLOY_TARGET_INTERFACE": endpoint.interface,
                "DEPLOY_TARGET_HOST_KEY_ALIAS": endpoint.host_key_alias,
            }
            values = {key: str(value) for key, value in fields.items() if value is not None}
        roots = {k: v for k, v in context.roots.items() if k not in TARGET_NAMES}
        super().__init__(
            replace(context, roots=MappingProxyType({**roots, **values})),
            variable_names=variable_names,
        )

    def _validate_expression(self, source: str, path: str) -> tuple[str, str]:
        if source in TARGET_NAMES:
            if not path.startswith(self.prefix) or not _ALLOWED.fullmatch(path[len(self.prefix) :]):
                raise self._error(
                    path, f"{source} is only valid in step arguments and environment values"
                )
            if self.bound and source not in self.context.roots:
                raise self._error(path, f"selected target does not provide {source}")
            self.used = True
        return super()._validate_expression(source, path)


def bind_steps(
    steps: tuple[PlannedStep, ...], resolution: DeploymentResolution, binding: TargetBinding
) -> tuple[PlannedStep, ...]:
    """Use original inputs, never parse previously rendered output or reread files."""
    renderer = DeploymentRenderer(resolution.context, resolution.prefix, binding=binding)
    result = []
    for index, (step, original) in enumerate(zip(steps, resolution.steps, strict=True)):
        if original.type not in {"local", "run", "wait_ready", "script"}:
            result.append(step)
            continue
        values = step.spec.model_dump()
        for field in ("args" if original.type == "script" else "command", "environment"):
            values[field] = materialize(
                getattr(original, field),
                f"{resolution.prefix}.steps.{index}.{field}",
                resolution.parameters,
                renderer,
            )
        spec = StepSpec.model_validate(values)
        script = step.script
        if script is not None:
            script = script.model_copy(update={"args": spec.args, "environment": spec.environment})
        result.append(step.model_copy(update={"spec": spec, "script": script}))
    return tuple(result)
