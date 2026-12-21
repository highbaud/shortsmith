"""clean_all refuses speech that no longer matches the approved story review."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from shortsmith import clean_clips, cut_clips, find_clips
from shortsmith.config import Config

RANK = 1
MESSAGE = (
    f"Clip {RANK}: cleaned speech differs from the approved story review. "
    "Run again with --from-step 3 --story-check."
)


def _words(text: str) -> list[dict]:
    return [
        {"text": w, "start": round(i * 0.6, 3), "end": round(i * 0.6 + 0.4, 3)}
        for i, w in enumerate(text.split())
    ]


def _fake_media(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv, **kwargs):
        calls.append(argv)
        if Path(argv[0]).stem.lower() == "ffprobe":
            return subprocess.CompletedProcess(argv, 0, stdout="8.5\n")
        Path(argv[-1]).touch()
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def _approve_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    def create(**kwargs):
        payload = json.loads(kwargs["messages"][0]["content"])
        reviews = [
            {"clip_id": c["clip_id"], "decision": "pass", "reason": "Complete.", "issues": []}
            for c in payload["clips"]
        ]
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=json.dumps(reviews))],
        )

    monkeypatch.setattr(
        "anthropic.Anthropic",
        lambda **_: SimpleNamespace(messages=SimpleNamespace(create=create)),
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")


@pytest.fixture
def approved(monkeypatch, tmp_path):
    """(source words, cfg, work dir, manifest carrying an approved review)."""
    source = _words("Prelude. How do you know this works? Um, we we tested it. Next.")
    clip = {"rank": RANK, "slug": "proof", "start": 0.5, "end": 7.1, "segments": [[0.5, 7.1]]}
    _approve_everything(monkeypatch)
    cfg = Config()
    checked = find_clips.check_stories([clip], source, tmp_path / "story_review.json", cfg)[0]
    _fake_media(monkeypatch)
    manifest = cut_clips.cut_one(checked, source, tmp_path / "source.mp4", tmp_path, cfg)
    return source, cfg, tmp_path, manifest


def test_clean_all_raises_when_cleaned_speech_differs_from_review(approved):
    source, cfg, work, manifest = approved
    cfg.fillers.append("know")  # now cleaning removes a word the review approved

    with pytest.raises(ValueError) as err:
        clean_clips.clean_all([manifest], source, work, cfg)

    assert str(err.value) == MESSAGE


def test_clean_all_raises_when_segment_durations_differ_from_review(approved):
    source, cfg, work, manifest = approved
    manifest["story_review"]["cut_segment_durations"] = [
        d + 0.5 for d in manifest["segment_durations"]
    ]

    with pytest.raises(ValueError) as err:
        clean_clips.clean_all([manifest], source, work, cfg)

    assert str(err.value) == MESSAGE


def test_clean_all_accepts_a_matching_review(approved, monkeypatch):
    source, cfg, work, manifest = approved
    _fake_media(monkeypatch)

    cleaned = clean_clips.clean_all([manifest], source, work, cfg)[0]

    assert cleaned["story_review"]["decision"] == "pass"
    assert Path(cleaned["cleaned_path"]).exists()


def test_require_approved_cleaning_direct_calls(approved):
    source, cfg, _work, manifest = approved
    snapped = manifest["snapped_segments"]
    plan = clean_clips.plan_cleaning(
        source,
        snapped,
        cfg,
        segment_durations=manifest["segment_durations"],
        xfade_seconds=manifest["seam_xfade_seconds"],
    )
    review = manifest["story_review"]

    clean_clips._require_approved_cleaning(manifest, review, source, snapped, plan)

    stale = {**review, "cut_segment_durations": [99.0]}
    with pytest.raises(ValueError) as err:
        clean_clips._require_approved_cleaning(manifest, stale, source, snapped, plan)
    assert str(err.value) == MESSAGE
