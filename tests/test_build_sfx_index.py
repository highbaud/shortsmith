"""Pin scripts/build_sfx_index.py: tagging, slot matrix, buckets, probing, catalog output."""

from __future__ import annotations

import pytest

from scripts import build_sfx_index as bsi


@pytest.mark.parametrize(
    ("stem", "category"),
    [
        ("Cash Register 1", "money"),
        ("fastwhoosh_2", "whoosh-fast"),  # beats the plain "whoosh" rule
        ("camera-whoosh", "camera"),  # camera beats whoosh
        ("Big-SWIPE", "whoosh"),
        ("anime-shine", "magic"),
        ("door-bell", "ding"),
        ("gong-hit", "impact"),
        ("mouse-pop", "click"),  # click rules come before pop
        ("level-up-beep", "beep"),
        ("my-icon", "ui"),
        ("zzz", "unknown"),
    ],
)
def test_categorize_uses_first_matching_keyword_case_insensitively(
    stem: str, category: str
) -> None:
    assert bsi.categorize(stem) == category


@pytest.mark.parametrize(
    ("category", "duration", "slots"),
    [
        ("whoosh", 0.4, ["whoosh", "swipe-in", "swipe-out", "hook-impact"]),
        ("whoosh", 1.2, ["whoosh", "hook-impact"]),  # too long for the swipe slots
        (
            "whoosh",
            10.0,
            ["whoosh", "swipe-in", "swipe-out", "hook-impact"],
        ),  # nothing fits: fall back
        ("whoosh", None, ["whoosh", "swipe-in", "swipe-out", "hook-impact"]),
        ("whoosh", 0.0, ["whoosh", "swipe-in", "swipe-out", "hook-impact"]),
        ("whoosh-fast", 1.5, ["whoosh"]),  # 1.0 * 1.5 is inclusive
        ("whoosh-fast", 1.51, ["swipe-in", "swipe-out", "whoosh"]),  # just past: fall back
        ("money", 0.25, ["cash-register"]),
        ("error", 1.0, ["wrong-answer"]),
        ("unknown", 1.0, []),
        ("nonsense", 1.0, []),
    ],
)
def test_suggest_slots_filters_by_duration_band_with_fallback(
    category: str, duration: float | None, slots: list[str]
) -> None:
    assert bsi.suggest_slots(category, duration) == slots


def test_suggest_slots_returns_a_copy_of_the_category_table() -> None:
    bsi.suggest_slots("ding", None).append("junk")

    assert bsi.CATEGORY_TO_SLOTS["ding"] == ["ding"]


@pytest.mark.parametrize(
    ("value", "bucket"),
    [
        (None, "unknown"),
        (0.24, "very-short"),
        (0.25, "short"),
        (0.59, "short"),
        (0.6, "medium"),
        (1.49, "medium"),
        (1.5, "long"),
    ],
)
def test_duration_bucket_boundaries(value: float | None, bucket: str) -> None:
    assert bsi.duration_bucket(value) == bucket


@pytest.mark.parametrize(
    ("peak", "bucket"),
    [
        (None, "unknown"),
        (0.0, "loud"),
        (-3.0, "loud"),
        (-3.1, "normal"),
        (-9.0, "normal"),
        (-9.1, "soft"),
        (-18.0, "soft"),
        (-18.1, "quiet"),
    ],
)
def test_loudness_bucket_boundaries(peak: float | None, bucket: str) -> None:
    assert bsi.loudness_bucket(peak) == bucket


@pytest.mark.parametrize(
    ("args", "text"),
    [
        (("whoosh", "short", "loud"), "short loud whoosh"),
        (("whoosh", "unknown", "unknown"), "whoosh"),
        (("whoosh", "medium", "unknown"), "medium whoosh"),
        (("unknown", "short", "loud"), "short loud unknown"),
    ],
)
def test_describe_drops_unknown_buckets_before_the_category(args: tuple, text: str) -> None:
    assert bsi.describe(*args) == text
