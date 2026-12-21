"""Step 6: word-level alignment of each edited clip.

Default engine "whisperx": re-transcribes + force-aligns each enhanced clip to
~20ms word boundaries (wav2vec2) in the sibling uv project WHISPERX_ALIGN_PROJECT.
This is what makes karaoke captions tight and reframe seams land on word gaps.

Falls back to the in-process faster-whisper re-transcribe (transcribe.py) for any
clip whisperx can't handle, or if the whisperx project/GPU is unavailable.

Why a sibling venv: whisperx pins torch 2.8 + ctranslate2 + pyannote, which we
don't want colliding with shortsmith's own faster-whisper / torch stack.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from . import names, transcribe
from ._files import atomic_write
from ._process import (
    SOURCE_TIMEOUT_S,
    TIMED_OUT_RETURNCODE,
    json_events,
    resolve_executable,
    run_command,
)
from .config import WHISPERX_ALIGN_PROJECT, Config
from .records import ClipManifest, TranscriptWord, current_media
from .story_review import approval

log = logging.getLogger(__name__)


def align_all(manifests: list[ClipManifest], cfg: Config) -> list[ClipManifest]:
    """Produce a `.words.json` next to each clip; set m['words_path']."""
    # Build the job list (clip mp4 -> sibling words.json).
    jobs: list[tuple[ClipManifest, Path, Path]] = []
    for m in manifests:
        # Same fallback chain as every other step: resuming with --from-step 6
        # loads manifests that step 4 and step 5 never touched, so the only
        # path on them is the raw cut.
        clip_path = current_media(m)
        words_out = clip_path.with_suffix(".words.json")
        jobs.append((m, clip_path, words_out))

    engine = (cfg.align_engine or "whisperx").lower()
    done_whisperx: set[str] = set()

    if engine == "whisperx":
        try:
            done_whisperx = _run_whisperx_batch(
                [(c, o) for _, c, o in jobs], cfg
            )
            log.info("WhisperX aligned %d/%d clips", len(done_whisperx), len(jobs))
        except Exception as e:  # noqa: BLE001
            log.warning(
                "WhisperX batch failed (%s). Falling back to faster-whisper "
                "re-transcribe for all clips.", e,
            )

    # Fallback per clip for anything whisperx didn't produce.
    for m, clip_path, words_out in jobs:
        _align_clip(m, clip_path, words_out, cfg, done_whisperx)

    # Respell known mishearings in every alignment, whichever engine produced
    # it, so a caption never shows "Sailor" for Saylor.
    for m in manifests:
        _fix_names(Path(m["words_path"]))
    return manifests


def _align_clip(
    m: ClipManifest, clip_path: Path, words_out: Path, cfg: Config, done_whisperx: set[str],
) -> None:
    valid_words = words_out.exists() and _valid_alignment(words_out)
    # Fresh whisperx output from THIS run.
    if (str(clip_path) in done_whisperx and valid_words) or (
        valid_words and _is_reusable(m, clip_path, words_out)
    ):
        m["words_path"] = str(words_out)
        m.pop("alignment_failed", None)
        return
    try:
        transcribe.transcribe(clip_path, words_out, cfg, reuse_existing=False)
        m["words_path"] = str(words_out)
        m.pop("alignment_failed", None)
    except Exception as e:  # noqa: BLE001
        log.error(
            "Alignment failed for %s via both whisperx and faster-whisper: %s. "
            "Captions for this clip may be loosely timed.", clip_path.name, e,
        )
        # Last resort: empty word list so downstream steps don't crash.
        atomic_write(words_out, "[]")
        m["words_path"] = str(words_out)
        m["alignment_failed"] = True


def _is_reusable(m: ClipManifest, clip_path: Path, words_out: Path) -> bool:
    """Crash-recovery reuse: an existing alignment is only valid if it's
    NEWER than the clip mp4. Step 5 rewrites the clip on every re-process, so
    a stale words.json (older than the clip) must be regenerated, otherwise
    captions drift against re-cut audio."""
    return bool(
        not m.get("alignment_failed") and words_out.stat().st_size > 2
        and clip_path.exists()
        and words_out.stat().st_mtime >= clip_path.stat().st_mtime
    )


def _valid_alignment(path: Path) -> bool:
    try:
        words = transcribe.load_words(path)
        approval.require_valid_timing(words, [])
        for index, word in enumerate(words):
            # Raw keys on purpose: names.word_text would turn text that is not a string into one.
            text = word.get("text") or word.get("word")
            if not isinstance(text, str) or not text.strip():
                raise ValueError(f"aligned word {index} needs nonempty text or word")
    except (OSError, ValueError) as exc:
        log.warning("Ignoring invalid alignment %s: %s", path, exc)
        return False
    return True


def _fix_names(words_path: Path) -> None:
    try:
        words: list[TranscriptWord] = json.loads(words_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(words, list):
        return
    fixed = names.fix_words(words)
    if fixed != words:
        atomic_write(words_path, json.dumps(fixed, indent=2, ensure_ascii=False))


def _run_whisperx_batch(jobs: list[tuple[Path, Path]], cfg: Config) -> set[str]:
    """Invoke whisperx-align/align_batch.py over all clips in one subprocess.

    Returns the set of input-clip path strings that aligned successfully.
    """
    if not WHISPERX_ALIGN_PROJECT.exists():
        raise FileNotFoundError(
            f"whisperx-align project not found at {WHISPERX_ALIGN_PROJECT}. "
            "Run setup, set SHORTSMITH_WHISPERX_ALIGN, or set SHORTSMITH_ALIGN=faster-whisper."
        )
    align_batch_py = WHISPERX_ALIGN_PROJECT / "align_batch.py"
    if not align_batch_py.exists():
        raise FileNotFoundError(f"align_batch.py not found at {align_batch_py}")

    manifest = [{"in": str(src), "out": str(dst)} for src, dst in jobs]
    result = run_command(
        [resolve_executable("uv"), "run", "--project", str(WHISPERX_ALIGN_PROJECT), "python", str(align_batch_py)],
        # tree=True: a timeout must also stop the python worker that uv started, or it
        # keeps the GPU while the caller falls back to in-process faster-whisper.
        timeout=SOURCE_TIMEOUT_S, tree=True, input=json.dumps(manifest),
        capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "WHISPERX_INITIAL_PROMPT": cfg.whisper_initial_prompt or ""},
    )
    if result.returncode == TIMED_OUT_RETURNCODE:
        raise RuntimeError(f"whisperx subprocess timed out after {SOURCE_TIMEOUT_S} s")

    ok: set[str] = set()
    for evt in json_events(result.stdout or ""):
        _handle_whisperx_event(evt, ok)

    if result.returncode != 0 and not ok:
        stderr = (result.stderr or "")[-300:]
        raise RuntimeError(f"whisperx subprocess exit={result.returncode}: {stderr}")
    return ok


def _handle_whisperx_event(evt: dict, ok: set[str]) -> None:
    ev = evt.get("event")
    if ev == "ok":
        ok.add(evt.get("in", ""))
        log.info("whisperx: %s (%d words, %.1fs)",
                 Path(evt.get("in", "?")).parent.parent.name, evt.get("words", 0),
                 evt.get("seconds", 0))
    elif ev == "fail":
        log.warning("whisperx fail: %s: %s", evt.get("in", "?"), evt.get("error"))
    elif ev == "model_loaded":
        log.info("whisperx: model loaded in %.1fs", evt.get("seconds", 0))
