"""Shared atomic file replacement."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from .errors import SourceLocation, WorkspaceError


def atomic_write(path: Path, content: str, *, mode: int | None = None) -> None:
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as stream:
            stream.write(content)
            temporary_name = stream.name
        if mode is not None:
            os.chmod(temporary_name, mode)
        os.replace(temporary_name, path)
    except OSError as exc:
        raise WorkspaceError(str(exc), SourceLocation(path)) from exc
    finally:
        if temporary_name is not None:
            Path(temporary_name).unlink(missing_ok=True)
