"""Sumber kebenaran root repo untuk paket ``shared`` (TASK-348 Fase A).

``shared`` adalah *symlink* ke ``core/shared`` (submodule), sehingga
``Path(__file__).resolve().parents[N]`` menghasilkan ``<repo>/core`` — bukan root repo.
Karena itu root dideteksi lewat **marker** ``config/modular-servers.json``.
"""
from __future__ import annotations

import os
from pathlib import Path

_MARKER = Path("config") / "modular-servers.json"


def repo_root() -> Path:
    for key in ("MCP_ROOT", "MCP_WORKSPACE_ROOT"):
        raw = os.environ.get(key)
        if raw and raw.strip():
            return Path(raw.strip()).resolve()
    here = Path(__file__).resolve()
    for candidate in (here, *here.parents):
        if (candidate / _MARKER).is_file():
            return candidate
    # Fallback: <repo>/core/shared/paths.py -> <repo>
    return here.parents[2]


REPO_ROOT: Path = repo_root()
REPO_ROOT_STR: str = str(REPO_ROOT)

__all__ = ["REPO_ROOT", "REPO_ROOT_STR", "repo_root"]
