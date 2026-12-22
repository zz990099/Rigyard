"""Bind a working directory to one Rigyard project manifest."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

from ._files import atomic_write
from .aliases import apply_environment_alias, plan_environment_alias
from .config.loader import load_config
from .errors import SourceLocation, WorkspaceError

WORKSPACE_DIR = ".rigyard"
WORKSPACE_FILE = "context.yaml"
DEFAULT_CONFIG_FILE = "rigyard.yaml"
WORKSPACE_VERSION = 1


@dataclass(frozen=True)
class WorkspaceInitialization:
    root: Path
    config_path: Path
    stored_path: Path
    changed: bool
    alias_path: Path | None = None
    alias_changed: bool = False


@dataclass(frozen=True)
class ConfigResolution:
    """Explain how one invocation selected its root manifest."""

    config_path: Path
    source: Literal["explicit", "workspace", "default"]
    current_directory: Path
    workspace_root: Path
    workspace_marker: Path | None = None


def workspace_file(root: str | Path) -> Path:
    return Path(root).resolve() / WORKSPACE_DIR / WORKSPACE_FILE


def resolve_config_path(
    explicit_path: str | Path | None,
    *,
    root: str | Path | None = None,
) -> Path:
    """Resolve the manifest from an explicit path or the nearest workspace."""

    return resolve_config(explicit_path, root=root).config_path


def resolve_config(
    explicit_path: str | Path | None,
    *,
    root: str | Path | None = None,
) -> ConfigResolution:
    """Resolve the manifest and retain the source of the selection for diagnostics."""

    workspace_root = Path.cwd().resolve() if root is None else Path(root).resolve()
    if explicit_path is not None:
        return ConfigResolution(
            _resolve_from_root(workspace_root, Path(explicit_path).expanduser()),
            "explicit",
            workspace_root,
            workspace_root,
        )

    for candidate_root in (workspace_root, *workspace_root.parents):
        marker = workspace_file(candidate_root)
        if marker.is_file():
            return ConfigResolution(
                _read_workspace_config(marker, candidate_root),
                "workspace",
                workspace_root,
                candidate_root,
                marker,
            )
    return ConfigResolution(
        (workspace_root / DEFAULT_CONFIG_FILE).resolve(),
        "default",
        workspace_root,
        workspace_root,
    )


def initialize_workspace(
    config_path: str | Path,
    *,
    root: str | Path | None = None,
    force: bool = False,
    alias: str | None = None,
    use_config_alias: bool = True,
) -> WorkspaceInitialization:
    """Validate a manifest and persist its binding in the selected directory."""

    workspace_root = Path.cwd().resolve() if root is None else Path(root).resolve()
    manifest_path = _resolve_from_root(workspace_root, Path(config_path).expanduser())
    config = load_config(manifest_path, workspace_root=workspace_root)
    selected_alias = alias
    if selected_alias is None and use_config_alias:
        selected_alias = config.workspace.command_alias

    marker = workspace_file(workspace_root)
    stored_path = _portable_path(manifest_path, workspace_root)
    alias_plan = (
        plan_environment_alias(selected_alias, force=force) if selected_alias is not None else None
    )
    binding_changed = True
    if marker.exists():
        current_path = _read_workspace_config(marker, workspace_root)
        if current_path == manifest_path:
            binding_changed = False
        elif not force:
            raise WorkspaceError(
                f"workspace is already initialized with {current_path}; use --force to replace it",
                SourceLocation(marker),
            )

    if binding_changed:
        marker.parent.mkdir(parents=True, exist_ok=True)
        payload = yaml.safe_dump(
            {"version": WORKSPACE_VERSION, "config": str(stored_path)},
            sort_keys=False,
            allow_unicode=True,
        )
        atomic_write(marker, payload)

    try:
        alias_result = apply_environment_alias(alias_plan) if alias_plan is not None else None
    except WorkspaceError as exc:
        if binding_changed:
            raise WorkspaceError(
                f"workspace binding written to {marker}, but alias creation failed: {exc}"
            ) from exc
        raise
    return WorkspaceInitialization(
        workspace_root,
        manifest_path,
        stored_path,
        binding_changed,
        alias_result.path if alias_result is not None else None,
        alias_result.changed if alias_result is not None else False,
    )


def _resolve_from_root(root: Path, path: Path) -> Path:
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def _portable_path(config_path: Path, root: Path) -> Path:
    try:
        return config_path.relative_to(root)
    except ValueError:
        return config_path


def _read_workspace_config(marker: Path, root: Path) -> Path:
    try:
        data: Any = yaml.safe_load(marker.read_text(encoding="utf-8"))
    except OSError as exc:
        raise WorkspaceError(str(exc), SourceLocation(marker)) from exc
    except yaml.YAMLError as exc:
        raise WorkspaceError(f"invalid workspace YAML: {exc}", SourceLocation(marker)) from exc

    if not isinstance(data, dict):
        raise WorkspaceError("workspace context must be a mapping", SourceLocation(marker))
    if data.get("version") != WORKSPACE_VERSION:
        raise WorkspaceError(
            f"unsupported workspace context version: {data.get('version')!r}",
            SourceLocation(marker),
        )
    configured = data.get("config")
    if not isinstance(configured, str) or not configured.strip():
        raise WorkspaceError("workspace config must be a non-empty path", SourceLocation(marker))
    return _resolve_from_root(root, Path(configured).expanduser())
