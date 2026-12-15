"""Load a v3 project manifest and its referenced YAML configuration sources."""

from __future__ import annotations

import os
from collections.abc import Hashable, Mapping
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import BaseModel, RootModel, ValidationError
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, Node, SequenceNode

from ..errors import ConfigIOError, SchemaValidationError, SourceLocation
from ..parameters.templates import StringTemplateRenderer, TemplateContext
from .models import (
    BuildDefinitions,
    ContainerDefinitions,
    DeploymentDefinitions,
    ImageDefinitions,
    RigyardBranding,
    RigyardConfig,
    RigyardManifest,
    ScenarioDefinitions,
    ScenarioDirectory,
    ScenarioSourceNode,
    SourceFileInfo,
    TaskDefinitions,
    TestDefinitions,
)

ModelT = TypeVar("ModelT", bound=BaseModel)
RootModelT = TypeVar("RootModelT", bound=RootModel[Any])


class UniqueKeySafeLoader(yaml.SafeLoader):
    """Reject ambiguous mappings while retaining PyYAML's safe constructors."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._flattened_mappings: set[MappingNode] = set()
        self._active_merges: set[MappingNode] = set()

    def flatten_mapping(self, node: MappingNode) -> None:
        if node in self._flattened_mappings:
            return
        if node in self._active_merges:
            raise ConstructorError(None, None, "recursive YAML merge", node.start_mark)
        self._active_merges.add(node)

        merged: dict[Any, tuple[Node, Node]] = {}
        explicit: dict[Any, tuple[Node, Node]] = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                sources = value_node.value if isinstance(value_node, SequenceNode) else [value_node]
                # Earlier sources in a merge sequence override later sources.
                for source in reversed(sources):
                    if not isinstance(source, MappingNode):
                        raise ConstructorError(
                            "while constructing a mapping",
                            node.start_mark,
                            "expected a mapping for merging",
                            source.start_mark,
                        )
                    self.flatten_mapping(source)
                    for source_key, source_value in source.value:
                        self._merge_entry(merged, source_key, source_value)
                continue

            key = self._mapping_key(key_node)
            if key in explicit:
                first = explicit[key][0].start_mark
                raise ConstructorError(
                    None,
                    None,
                    f"duplicate key {key!r} (first defined at line {first.line + 1}, "
                    f"column {first.column + 1})",
                    key_node.start_mark,
                )
            explicit[key] = (key_node, value_node)

        # Use constructed keys so precedence is independent of string interning.
        # Keep one pair per key to bound expansion when anchors are reused.
        for key_node, value_node in explicit.values():
            self._merge_entry(merged, key_node, value_node)
        node.value = list(merged.values())
        self._active_merges.remove(node)
        self._flattened_mappings.add(node)

    def _merge_entry(
        self, merged: dict[Any, tuple[Node, Node]], key_node: Node, value_node: Node
    ) -> None:
        key = self._mapping_key(key_node)
        if key in merged:
            # Preserve SafeLoader validation of values shadowed by an override.
            self.construct_object(merged[key][1])
        merged[key] = (key_node, value_node)

    def _mapping_key(self, node: Node) -> Hashable:
        if node.tag == "tag:yaml.org,2002:value":
            node.tag = "tag:yaml.org,2002:str"
        key = self.construct_object(node)
        if not isinstance(key, Hashable):
            raise ConstructorError(None, None, "found unhashable key", node.start_mark)
        return key


def _locations(node: Node, prefix: tuple[Any, ...] = ()) -> dict[tuple[Any, ...], tuple[int, int]]:
    result = {prefix: (node.start_mark.line + 1, node.start_mark.column + 1)}
    if isinstance(node, MappingNode):
        for key_node, value_node in node.value:
            key = key_node.value
            child = prefix + (key,)
            result[child] = (key_node.start_mark.line + 1, key_node.start_mark.column + 1)
            result.update(_locations(value_node, child))
    elif isinstance(node, SequenceNode):
        for index, value_node in enumerate(node.value):
            result.update(_locations(value_node, prefix + (index,)))
    return result


def _read_yaml(path: str | Path) -> tuple[Any, dict[tuple[Any, ...], tuple[int, int]]]:
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigIOError(str(exc), SourceLocation(file_path)) from exc

    try:
        data = yaml.load(text, Loader=UniqueKeySafeLoader)
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = SourceLocation(
            file_path,
            mark.line + 1 if mark else None,
            mark.column + 1 if mark else None,
        )
        problem = getattr(exc, "problem", exc)
        raise ConfigIOError(f"invalid YAML: {problem}", location) from exc
    locations = _locations(root) if root is not None else {}
    return data, locations


def _nearest_location(
    path: Path,
    locations: dict[tuple[Any, ...], tuple[int, int]],
    error_path: tuple[Any, ...],
) -> SourceLocation:
    candidate = error_path
    while candidate not in locations and candidate:
        candidate = candidate[:-1]
    line, column = locations.get(candidate, (None, None))
    return SourceLocation(path, line, column)


def _validate_data(
    path: Path,
    data: Any,
    locations: dict[tuple[Any, ...], tuple[int, int]],
    model: type[ModelT],
    *,
    label: str,
) -> ModelT:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        first = exc.errors(include_url=False)[0]
        error_path = tuple(first.get("loc", ()))
        location = _nearest_location(path, locations, error_path)
        dotted = ".".join(str(part) for part in error_path)
        prefix = f"{dotted}: " if dotted else ""
        raise SchemaValidationError(f"{prefix}{first['msg']}", location) from exc


def _validate_file(path: Path, model: type[ModelT], *, label: str) -> ModelT:
    data, locations = _read_yaml(path)
    if data is None:
        raise SchemaValidationError(f"{label} must not be empty", SourceLocation(path))
    return _validate_data(path, data, locations, model, label=label)


def _source_path(manifest_path: Path, configured: Path) -> Path:
    source = configured.expanduser()
    if not source.is_absolute():
        source = manifest_path.parent / source
    return source.resolve()


def _source_paths(manifest_path: Path, configured: Path | tuple[Path, ...]) -> tuple[Path, ...]:
    if isinstance(configured, tuple):
        return tuple(_source_path(manifest_path, item) for item in configured)
    return (_source_path(manifest_path, configured),)


def _load_branding(
    manifest_path: Path,
    manifest: RigyardManifest,
    workspace_root: str | Path | None,
) -> RigyardBranding:
    configured = manifest.branding
    if configured.logo_file is None:
        return RigyardBranding(logo=configured.logo)

    renderer = StringTemplateRenderer(
        TemplateContext.capture(
            os.environ,
            config_path=manifest_path,
            workspace_root=workspace_root,
            variables=manifest.variables,
        )
    )
    rendered = renderer.render(str(configured.logo_file), "branding.logo_file")
    logo_path = Path(rendered).expanduser()
    if not logo_path.is_absolute():
        logo_path = manifest_path.parent / logo_path
    logo_path = logo_path.resolve()
    try:
        logo = logo_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ConfigIOError(str(exc), SourceLocation(logo_path)) from exc
    return _validate_data(
        logo_path,
        {"logo": logo},
        {},
        RigyardBranding,
        label="branding logo",
    )


def _source_description(
    path: Path,
    data: Any,
    locations: dict[tuple[Any, ...], tuple[int, int]],
) -> str | None:
    if not isinstance(data, Mapping) or "description" not in data:
        return None
    value = data["description"]
    if not isinstance(value, str) or not value.strip():
        raise SchemaValidationError(
            "source description must be a non-empty string",
            _nearest_location(path, locations, ("description",)),
        )
    return value


def _load_source_group(
    manifest_path: Path,
    configured: Path | tuple[Path, ...],
    model: type[RootModelT],
    *,
    label: str,
) -> tuple[SourceFileInfo, ...]:
    files: list[SourceFileInfo] = []
    for source in _source_paths(manifest_path, configured):
        data, locations = _read_yaml(source)
        if data is None:
            raise SchemaValidationError(f"{label} must not be empty", SourceLocation(source))
        description = _source_description(source, data, locations)
        if isinstance(data, Mapping) and "description" in data:
            data = {key: value for key, value in data.items() if key != "description"}
        validated = _validate_data(source, data, locations, model, label=label)
        files.append(
            SourceFileInfo(
                path=source,
                description=description,
                names=tuple(validated.root),
                definitions=dict(validated.root),
            )
        )
    return tuple(files)


def _load_optional_source_group(
    manifest_path: Path,
    configured: Path | tuple[Path, ...] | None,
    model: type[RootModelT],
    *,
    label: str,
) -> tuple[SourceFileInfo, ...]:
    if configured is None:
        return ()
    return _load_source_group(manifest_path, configured, model, label=label)


def _load_scenario_tree(
    manifest_path: Path,
    configured: Path | tuple[Path, ...] | None,
) -> tuple[tuple[ScenarioSourceNode, ...], tuple[SourceFileInfo, ...]]:
    """Load the navigation tree and a unique, ordered catalog of its leaves."""
    if configured is None:
        return (), ()
    cache: dict[Path, ScenarioSourceNode] = {}
    leaves: dict[Path, SourceFileInfo] = {}
    heights: dict[Path, int] = {}

    def visit(source: Path, ancestors: tuple[Path, ...]) -> ScenarioSourceNode:
        if source in ancestors:
            chain = " -> ".join(str(path) for path in (*ancestors, source))
            raise SchemaValidationError(
                f"cyclic scenario source reference: {chain}", SourceLocation(source)
            )
        if len(ancestors) >= 64:
            raise SchemaValidationError(
                "scenario source nesting exceeds 64 files", SourceLocation(source)
            )
        if source in cache:
            if len(ancestors) + heights[source] > 64:
                raise SchemaValidationError(
                    "scenario source nesting exceeds 64 files", SourceLocation(source)
                )
            return cache[source]
        data, locations = _read_yaml(source)
        if data is None:
            raise SchemaValidationError("scenario source must not be empty", SourceLocation(source))
        # YAML aliases and merges have already resolved references to these fragments.
        if isinstance(data, Mapping):
            data = {
                key: value
                for key, value in data.items()
                if not (isinstance(key, str) and key.startswith("x-"))
            }
        description = _source_description(source, data, locations)
        # Preserve existing scenarios literally named 'sources'. Their required
        # instances/profiles distinguish them from a directory declaration.
        is_directory = isinstance(data, Mapping) and "sources" in data
        if is_directory and isinstance(data["sources"], Mapping):
            is_directory = not {"instances", "profiles"}.issubset(data["sources"])
        if is_directory:
            directory = _validate_data(
                source, data, locations, ScenarioDirectory, label="scenario directory"
            )
            children = tuple(
                visit(child, (*ancestors, source))
                for child in dict.fromkeys(_source_paths(source, directory.sources.scenarios))
            )
            node = ScenarioSourceNode(path=source, description=description, children=children)
        else:
            if isinstance(data, Mapping):
                data = {key: value for key, value in data.items() if key != "description"}
            validated = _validate_data(
                source, data, locations, ScenarioDefinitions, label="scenario source"
            )
            node = ScenarioSourceNode(
                path=source,
                description=description,
                names=tuple(validated.root),
                definitions=dict(validated.root),
            )
            leaves[source] = node
        heights[source] = 1 + max((heights[child.path] for child in node.children), default=0)
        cache[source] = node
        return node

    roots = tuple(
        visit(source, ()) for source in dict.fromkeys(_source_paths(manifest_path, configured))
    )
    return roots, tuple(leaves.values())


def load_config(
    path: str | Path,
    *,
    workspace_root: str | Path | None = None,
) -> RigyardConfig:
    manifest_path = Path(path).resolve()
    manifest = _validate_file(manifest_path, RigyardManifest, label="manifest")
    branding = _load_branding(manifest_path, manifest, workspace_root)
    image_files = _load_optional_source_group(
        manifest_path, manifest.sources.images, ImageDefinitions, label="image source"
    )
    container_files = _load_optional_source_group(
        manifest_path,
        manifest.sources.containers,
        ContainerDefinitions,
        label="container source",
    )
    build_files = _load_optional_source_group(
        manifest_path, manifest.sources.builds, BuildDefinitions, label="build source"
    )
    test_files = _load_optional_source_group(
        manifest_path, manifest.sources.tests, TestDefinitions, label="test source"
    )
    task_files = _load_optional_source_group(
        manifest_path, manifest.sources.tasks, TaskDefinitions, label="task source"
    )
    deployment_files = _load_optional_source_group(
        manifest_path,
        manifest.sources.deployments,
        DeploymentDefinitions,
        label="deployment source",
    )
    scenario_tree, scenario_files = _load_scenario_tree(manifest_path, manifest.sources.scenarios)
    return RigyardConfig(
        version=manifest.version,
        metadata=manifest.metadata,
        workspace=manifest.workspace,
        branding=branding,
        sources=manifest.sources,
        variables=manifest.variables,
        scenario_tree=scenario_tree,
        source_files={
            "images": image_files,
            "containers": container_files,
            "builds": build_files,
            "tests": test_files,
            "tasks": task_files,
            "scenarios": scenario_files,
            "deployments": deployment_files,
        },
    )


def load_values(path: str | Path) -> dict[str, Any]:
    file_path = Path(path)
    data, locations = _read_yaml(file_path)
    if data is None:
        return {}
    if not isinstance(data, dict):
        line, column = locations.get((), (None, None))
        raise SchemaValidationError(
            "values file must contain a mapping",
            SourceLocation(file_path, line, column),
        )
    return data
