"""Shared preparation, discovery and binding for deployment frontends."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType

from ..config.catalog import DefinitionCatalog
from ..deployments.models import (
    DeploymentResolution,
    DeploymentSpec,
    DeploymentTemplate,
    PreparedDeployment,
    PreparedTarget,
)
from ..deployments.planner import choose_profile, prepare, prepare_target
from ..deployments.templates import DeploymentRenderer
from ..devices.models import TargetSpec
from ..errors import ResolutionError
from ..parameters.sources import DynamicSources
from ..parameters.templates import TemplateContext
from .parameters import resolve_template
from .project import ProjectContext, project_context
from .requests import ResolutionRequest


@dataclass(frozen=True)
class DeploymentInputs:
    project: ProjectContext
    template: DeploymentTemplate
    source_path: Path
    prefix: str
    profile: str
    context: TemplateContext
    run_id: str


class PrepareDeploymentUseCase:
    def __init__(self, sources: DynamicSources | None = None) -> None:
        self.sources = dict(sources or {})

    def _inputs(
        self, name: str, request: ResolutionRequest, target_name: str | None
    ) -> DeploymentInputs:
        project = project_context(
            request.config_path, request.project, workspace_root=request.workspace_root
        )
        match = DefinitionCatalog(project.config, project.config_path).find(
            "deployments", name, request.source_path
        )
        if match is None or not isinstance(match.value, DeploymentTemplate):
            raise ResolutionError(f"unknown deployment {name!r}")
        profile = choose_profile(
            match.value, target_name, interactive=request.interactive, input_fn=request.input_fn
        )
        run_id = project.timestamp.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:12]
        context = TemplateContext.capture(
            project.environment,
            now=project.timestamp,
            config_path=project.config_path,
            workspace_root=project.workspace_root,
            variables=project.config.variables,
        ).with_source(match.source_path)
        context = replace(
            context, roots=MappingProxyType({**context.roots, "DEPLOY_RUN_ID": run_id})
        )
        return DeploymentInputs(
            project, match.value, match.source_path, match.prefix, profile, context, run_id
        )

    def prepare_target(
        self, name: str, request: ResolutionRequest, target_name: str | None = None
    ) -> PreparedTarget:
        inputs = self._inputs(name, request, target_name)
        spec, _ = resolve_template(
            inputs.project.config,
            inputs.template.targets[inputs.profile],
            request,
            f"{inputs.prefix}.targets.{inputs.profile}",
            TargetSpec,
            DeploymentRenderer(inputs.context, inputs.prefix),
            sources=self.sources,
            environment=inputs.project.environment,
        )
        return prepare_target(spec, inputs.template.probing, inputs.source_path).model_copy(
            update={"host_environment": inputs.project.environment}
        )

    def prepare(
        self, name: str, request: ResolutionRequest, target_name: str | None = None
    ) -> PreparedDeployment:
        inputs = self._inputs(name, request, target_name)
        selected = inputs.template.model_copy(
            update={"targets": {inputs.profile: inputs.template.targets[inputs.profile]}}
        )
        renderer = DeploymentRenderer(inputs.context, inputs.prefix)
        spec, resolved = resolve_template(
            inputs.project.config,
            selected,
            request,
            inputs.prefix,
            DeploymentSpec,
            renderer,
            sources=self.sources,
            environment=inputs.project.environment,
        )
        return prepare(name, inputs.profile, spec, inputs.source_path, inputs.run_id).model_copy(
            update={
                "host_environment": inputs.project.environment,
                "resolution": DeploymentResolution(
                    selected.steps, inputs.prefix, resolved, inputs.context
                )
                if renderer.used
                else None,
            }
        )
