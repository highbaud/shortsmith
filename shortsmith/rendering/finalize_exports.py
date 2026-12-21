"""Which shorts finalize may export, and holding exports that are no longer current.

Owns the finalize folders. Code that needs them reads them from this module at
call time, so one patch here moves every phase.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from pathlib import Path

from shortsmith.config import AUTO_SHORTS_ROOT, REPO_ROOT
from shortsmith.rendering.project_selection import select_projects

from . import project_inputs

log = logging.getLogger("finalize")

WORK_ROOT = REPO_ROOT / "work"
KIT_RENDERS = AUTO_SHORTS_ROOT.parent.parent / "renders"
ALL_DIR = KIT_RENDERS / "_all"


def _hold_exports(paths: Iterator[Path]) -> None:
    """Move old exports out of _all without deleting or overwriting media."""
    export_root = ALL_DIR.resolve()
    render_root = ALL_DIR.parent.resolve()
    held = ALL_DIR.parent / "_held"
    held_root = held.resolve()
    for path in paths:
        if not path.is_file():
            continue
        if held_root.parent != render_root or held_root == export_root:
            raise RuntimeError(f"Unsafe hold folder: {held}")
        if path.resolve().parent != export_root:
            raise RuntimeError(f"Cannot safely hold export outside {ALL_DIR}: {path}")
        held.mkdir(parents=True, exist_ok=True)
        target = held / path.name
        if target.exists() or target.is_symlink():
            target = held / f"{path.stem}.{uuid.uuid4().hex}{path.suffix}"
        if target.resolve().parent != held_root:
            raise RuntimeError(f"Unsafe hold target: {target}")
        path.rename(target)
        log.warning("  Held previous export: %s -> %s", path.name, target)


def hold_project_export(source_name: str, project_name: str) -> None:
    base = f"{source_name}__{project_name}"
    _hold_exports(ALL_DIR / f"{base}{suffix}" for suffix in (".mp4", ".txt", ".sources.json"))


def _current_projects(source_dir: Path) -> list[Path]:
    """Select current projects and hold exports no longer backed by a pick."""
    error = None
    try:
        projects = select_projects(source_dir, WORK_ROOT)
    except ValueError as exc:
        projects, error = [], exc
    metadata = (WORK_ROOT / source_dir.name / "clips.json", source_dir / "_clips.json")
    if error is None and not any(p.exists() or p.is_symlink() for p in metadata):
        return projects  # No picks record can establish that a legacy export was held.
    _hold_exports(iter(_stale_exports(source_dir, {p.name for p in projects})))
    if error is not None:
        raise RuntimeError(str(error)) from error
    return projects


def _stale_exports(source_dir: Path, allowed: set[str]) -> list[Path]:
    """This source's exports in _all whose short is not in `allowed`."""
    prefix = f"{source_dir.name}__"
    stale = []
    for path in ALL_DIR.iterdir() if ALL_DIR.is_dir() else ():
        if not path.name.startswith(prefix):
            continue
        for suffix in (".sources.json", ".mp4", ".txt"):
            if path.name.endswith(suffix):
                project_name = path.name[len(prefix):-len(suffix)]
                if project_name.startswith("short-") and project_name not in allowed:
                    stale.append(path)
                break
    return stale


def best_render(proj: Path) -> Path | None:
    """The best non-SFX render for one short, or None if it has none.

    Prefers the Remotion output (captions + b-roll) so whatever consumes it
    carries everything; falls back to the raw newest render, project-level or
    kit-level.
    """
    remotion = proj / "renders" / "final_remotion.mp4"
    if remotion.exists():
        return remotion
    cands = project_inputs.non_sfx_renders(proj, KIT_RENDERS)
    if not cands:
        return None
    return max(cands, key=lambda p: p.stat().st_mtime)


def scoped_projects(slugs: set[str] | None) -> Iterator[tuple[Path, Path]]:
    """(source folder, short project) for every scaffolded short under
    auto-shorts/, in name order.

    `slugs` is the --slug filter: None means the whole library, a set keeps
    only those source folders. Phases 0 and 2 walk the same tree with the same
    filter, so the walk lives here rather than in each of them.
    """
    for src_dir in sorted(AUTO_SHORTS_ROOT.iterdir()):
        if not src_dir.is_dir():
            continue
        if slugs is not None and src_dir.name not in slugs:
            continue
        for proj in _current_projects(src_dir):
            yield src_dir, proj


def find_current_finalization_render(work_slug: str, rank: int) -> tuple[Path, Path] | None:
    src_dir = AUTO_SHORTS_ROOT / work_slug
    if not src_dir.exists():
        return None
    for proj in _current_projects(src_dir):
        if not proj.name.startswith(f"short-{rank:02d}-"):
            continue
        found = best_render(proj)
        if found:
            return proj, found
    return None
