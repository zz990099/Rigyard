"""Shared preparation, discovery and binding for deployment frontends."""

from __future__ import annotations

import uuid
from dataclasses import replace
from types import MappingProxyType

from ..config.catalog import DefinitionCatalog
from ..deployments.models import (
    DeploymentResolution,
    DeploymentSpec,
    DeploymentTemplate,
    PreparedDeployment,
)
from ..deployments.planner import choose_profile, prepare
from ..deployments.templates import DeploymentRenderer
from ..errors import ResolutionError
from ..parameters.sources import DynamicSources
from ..parameters.templates import TemplateContext
from .parameters import resolve_template
from .project import project_context
from .requests import ResolutionRequest


class PrepareDeploymentUseCase:
    def __init__(self, sources: DynamicSources | None = None) -> None:
        self.sources = dict(sources or {})

    def prepare(
        self, name: str, request: ResolutionRequest, target_name: str | None = None
    ) -> PreparedDeployment:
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
        selected = match.value.model_copy(
            update={"targets": {profile: match.value.targets[profile]}}
        )
        renderer = DeploymentRenderer(context, match.prefix)
        spec, resolved = resolve_template(
            project.config,
            selected,
            request,
            match.prefix,
            DeploymentSpec,
            renderer,
            sources=self.sources,
            environment=project.environment,
        )
        return prepare(name, profile, spec, match.source_path, run_id).model_copy(
            update={
                "host_environment": project.environment,
                "resolution": DeploymentResolution(selected.steps, match.prefix, resolved, context)
                if renderer.used
                else None,
            }
        )
