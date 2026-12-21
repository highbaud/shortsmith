"""Load, merge, and validate the b-roll slide list for a short."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .. import broll_assets, source_broll

log = logging.getLogger(__name__)


class BrollSpecError(RuntimeError):
    """A hand-authored b-roll slide list that cannot be read.

    An exception rather than sys.exit: finalize renders the whole library in
    one process and guards each short with `except Exception`, which SystemExit
    walks straight through, so one unreadable broll.json used to end the run.
    """


def _load_broll(short_dir: Path, broll_arg: str | None) -> list[dict]:
    if broll_arg:
        path = Path(broll_arg)
    else:
        path = short_dir / "broll.json"
        if not path.exists():
            return []
    if not path.exists():
        raise BrollSpecError(f"B-roll list not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        raise BrollSpecError(f"B-roll JSON cannot be read ({e}): {path}") from e
    if not isinstance(data, list):
        raise BrollSpecError(f"B-roll JSON must be a list of slides: {path}")
    return data


def merge_broll(short_dir: Path, broll_arg: str | None, sources: str | None = None) -> list[dict]:
    """Merge auto (broll.auto.json) + manual (broll.json / --broll) slide lists.
    Manual slides win on time overlap — auto slides that collide with a manual
    one are dropped, so hand edits always take precedence over generated ones."""
    auto_path = short_dir / "broll.auto.json"
    auto: list[dict] = []
    if auto_path.exists():
        try:
            data = json.loads(auto_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                auto = data
        except (json.JSONDecodeError, OSError):
            log.warning("! ignoring malformed %s", auto_path.name)
    if auto:
        # Auto person slides are re-verified here, not trusted: a broll.auto.json
        # from before identity verification still names a keyword-search photo.
        # Manual slides are left as written (the escape hatch for a guest with
        # no Wikidata item). Deferred import: gen_broll imports this module.
        auto = broll_assets.verify_person_slides(auto, short_dir)

    manual = _load_broll(short_dir, broll_arg)
    try:
        auto = source_broll.filter_slides(auto, short_dir, sources=sources)
        manual = source_broll.filter_slides(manual, short_dir, sources=sources)
    except ValueError as e:
        raise BrollSpecError(str(e)) from e

    def span(s: dict) -> tuple[float, float] | None:
        try:
            return float(s["start"]), float(s["end"])
        except (KeyError, ValueError, TypeError):
            return None

    manual_spans = [sp for sp in (span(s) for s in manual) if sp]
    kept_auto = []
    for s in auto:
        sp = span(s)
        if sp and any(sp[0] < mb and sp[1] > ma for ma, mb in manual_spans):
            log.warning("! auto b-roll %s-%ss overridden by a manual slide", sp[0], sp[1])
            continue
        kept_auto.append(s)

    def sort_key(s: dict) -> float:
        # Tolerant: a hand-written slide with a missing or non-numeric start
        # used to raise here, before validate_broll could report it and drop
        # it. Unsortable slides go first and are named there.
        sp = span(s)
        return sp[0] if sp else 0.0

    merged = manual + kept_auto
    merged.sort(key=sort_key)
    return merged


_REQUIRED_FIELD: dict[str, str] = {
    "text": "title",
    "list": "items",
    "logo": "src",
    "person": "src",
    "image": "src",
}


def _missing_payload(slide: dict) -> str:
    """The required field this slide lacks, or "" when it is renderable."""
    kind = slide.get("type")
    if kind == "stat":
        to = slide.get("to")
        numeric_to = isinstance(to, (int, float)) and not isinstance(to, bool)
        return "" if slide.get("value") or numeric_to else "value"
    if kind == "list":
        items = slide.get("items")
        return "" if isinstance(items, list) and items else "items"
    field = _REQUIRED_FIELD.get(str(kind))
    if field is None:
        return f"type ({kind!r} is not a slide type)"
    return "" if slide.get(field) else field


def validate_broll(broll: list[dict], overlays: list[dict], duration: float) -> list[dict]:
    """Drop slides that collide with a Hyperframes overlay window or run past the
    clip; warn about each. Returns the kept slides."""
    kept: list[dict] = []
    for s in broll:
        try:
            a, b = float(s["start"]), float(s["end"])
        except (KeyError, ValueError, TypeError):
            log.warning("! skipping b-roll slide with bad start/end: %r", s)
            continue
        if b <= a:
            log.warning("! skipping b-roll slide with end<=start: %s-%s", a, b)
            continue
        if b > duration + 0.05:
            log.warning("! skipping b-roll slide past clip end (%s-%s > %.1fs)", a, b, duration)
            continue
        missing = _missing_payload(s)
        if missing:
            log.warning("! skipping b-roll slide missing %s: %r", missing, s)
            continue
        clash = next((w for w in overlays if a < w["end"] and b > w["start"]), None)
        if clash:
            log.warning(
                "! skipping b-roll %s-%ss: collides with Hyperframes overlay %s-%ss",
                a, b, clash["start"], clash["end"],
            )
            continue
        kept.append(s)
    return kept
