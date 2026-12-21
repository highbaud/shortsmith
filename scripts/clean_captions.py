"""Clean caption text + clip data in place: strip hashtags and normalize
em/en/figure dashes (and the U+FFFD mojibake a corrupted em-dash becomes) to
plain punctuation — a hyphen between digits (ranges), a comma in prose.

Scaffold now does both at generation time, but files/data written earlier still
carry hashtag blocks and dash characters. This back-fills them.

Covers:
  * caption .txt — per-source `<short>.txt`, per-project `caption.txt`, `_all/*.txt`
    (strip hashtags + normalize dashes)
  * clip JSON — `work/<slug>/clips.json` + `auto-shorts/<src>/_clips.json`
    (normalize dashes in ALL string values so future scaffolds/renders + metadata
    are clean; hashtags are left in clips.json — they're stripped at caption write)

Idempotent and safe to re-run.

Usage:
    uv run python scripts/clean_captions.py            # clean everything
    uv run python scripts/clean_captions.py --dry-run  # report only
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from shortsmith._files import atomic_write
from shortsmith.captions import normalize_dashes, strip_hashtags
from shortsmith.config import AUTO_SHORTS_ROOT, KIT_ROOT

REPO_ROOT = Path(__file__).resolve().parent.parent
WORK_ROOT = REPO_ROOT / "work"


def _caption_files():
    roots = [AUTO_SHORTS_ROOT, KIT_ROOT / "renders" / "_all"]
    seen = set()
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*.txt"):
            if p in seen:
                continue
            seen.add(p)
            yield p


def _clip_json_files():
    if WORK_ROOT.exists():
        for p in WORK_ROOT.glob("*/clips.json"):
            yield p
    if AUTO_SHORTS_ROOT.exists():
        for p in AUTO_SHORTS_ROOT.glob("*/_clips.json"):
            yield p


def _deep_norm(obj):
    """Recursively dash-normalize all string values. Returns (new, changed)."""
    if isinstance(obj, str):
        n = normalize_dashes(obj)
        return n, n != obj
    if isinstance(obj, list):
        changed = False
        out = []
        for v in obj:
            nv, c = _deep_norm(v)
            out.append(nv)
            changed = changed or c
        return out, changed
    if isinstance(obj, dict):
        changed = False
        out = {}
        for k, v in obj.items():
            nv, c = _deep_norm(v)
            out[k] = nv
            changed = changed or c
        return out, changed
    return obj, False


def _clean_captions(dry_run: bool) -> tuple[int, bool]:
    """Clean caption .txt files; return (changed count, any read failure)."""
    txt = 0
    failed = False
    for p in _caption_files():
        try:
            original = p.read_text(encoding="utf-8")
        except (OSError, ValueError) as e:
            failed = True
            print(f"  skip {p} ({e})")
            continue
        cleaned = normalize_dashes(strip_hashtags(original)).rstrip("\n") + "\n"
        if cleaned == original:
            continue
        txt += 1
        print(f"{'WOULD CLEAN' if dry_run else 'cleaned'} txt: {p}")
        if not dry_run:
            atomic_write(p, cleaned)
    return txt, failed


def _clean_clip_json(dry_run: bool) -> tuple[int, bool]:
    """Clean clip json files; return (changed count, any read failure)."""
    js = 0
    failed = False
    for p in _clip_json_files():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            failed = True
            print(f"  skip {p} ({e})")
            continue
        new, changed = _deep_norm(data)
        if not changed:
            continue
        js += 1
        print(f"{'WOULD CLEAN' if dry_run else 'cleaned'} json: {p}")
        if not dry_run:
            atomic_write(p, json.dumps(new, indent=2, ensure_ascii=False))
    return js, failed


def main() -> int:
    ap = argparse.ArgumentParser(description="Strip hashtags + normalize dashes in captions and clip data.")
    ap.add_argument("--dry-run", action="store_true", help="Report changes; write nothing.")
    args = ap.parse_args()

    txt, txt_failed = _clean_captions(args.dry_run)
    js, js_failed = _clean_clip_json(args.dry_run)

    verb = "would change" if args.dry_run else "changed"
    print(f"\n{verb}: {txt} caption .txt, {js} clip-json files.")
    return 1 if txt_failed or js_failed else 0


if __name__ == "__main__":
    sys.exit(main())
