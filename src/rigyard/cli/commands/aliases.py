"""Installation-level command alias management."""

from __future__ import annotations

import argparse
from typing import Any

from ...aliases import (
    create_environment_alias,
    list_environment_aliases,
    remove_environment_alias,
)
from ...config.loader import load_config
from ...errors import ConfigIOError, WorkspaceError
from ..common import print_fields


def register_alias_commands(commands: Any) -> None:
    alias = commands.add_parser("alias", help="manage Rigyard command aliases")
    actions = alias.add_subparsers(dest="alias_command", required=True)
    add = actions.add_parser("add", help="create an installation-level command alias")
    add.add_argument("name", metavar="NAME", help="alias name")
    add.add_argument("--force", action="store_true", help="replace an existing file or link")
    add.set_defaults(handler=_add_alias, requires_project=False)
    listing = actions.add_parser("list", help="list aliases in the current installation")
    listing.set_defaults(handler=_list_aliases, requires_project=False)
    remove = actions.add_parser("remove", help="remove a Rigyard-generated alias")
    remove.add_argument(
        "name",
        nargs="?",
        help="alias name; defaults to workspace.command_alias",
    )
    remove.set_defaults(handler=_remove_alias, requires_project=lambda args: args.name is None)


def _add_alias(args: argparse.Namespace, _: argparse.ArgumentParser) -> int:
    result = create_environment_alias(args.name, force=args.force)
    message = (
        f"Created command alias: {result.path}"
        if result.changed
        else f"Already available command alias: {result.path}"
    )
    print_fields(
        args.style,
        (message, f"Command directory (must be on PATH): {result.path.parent}"),
        stream=args.output,
    )
    return 0


def _remove_alias(args: argparse.Namespace, _: argparse.ArgumentParser) -> int:
    name = args.name
    if name is None:
        try:
            config = load_config(args.config_path, workspace_root=args.workspace_root)
        except ConfigIOError as exc:
            raise WorkspaceError(
                f"{exc}. To remove by name, use rigyard alias remove NAME"
            ) from exc
        name = config.workspace.command_alias
    if name is None:
        raise WorkspaceError(
            "no command alias was supplied or configured; pass an alias name to remove"
        )
    result = remove_environment_alias(name)
    message = (
        f"Removed command alias: {result.path}"
        if result.removed
        else f"Command alias already absent: {result.path}"
    )
    print_fields(args.style, (message,), stream=args.output)
    return 0


def _list_aliases(args: argparse.Namespace, _: argparse.ArgumentParser) -> int:
    result = list_environment_aliases()
    fields = [f"Command directory: {result.directory}"]
    if result.aliases:
        width = max(len("NAME"), *(len(alias.name) for alias in result.aliases))
        fields.extend(("", f"{'NAME':<{width}}  PATH"))
        fields.extend(f"{alias.name:<{width}}  {alias.path}" for alias in result.aliases)
    else:
        fields.extend(("", "No Rigyard command aliases found."))
    print_fields(args.style, fields, stream=args.output)
    for path in result.unreadable:
        print(f"Warning: could not inspect command file: {path}", file=args.error)
    return 0
