"""Hook and callout timing rules shared by the renderers."""

from __future__ import annotations

import logging

import pytest

from shortsmith.overlay_timing import callout_timing, hook_duration


def test_hook_duration_defaults_to_2_6_seconds_when_missing():
    assert hook_duration({}, 30.0) == 2.6


def test_hook_duration_keeps_a_value_inside_the_bounds():
    assert hook_duration({"duration": 3.0}, 30.0) == 3.0


def test_hook_duration_raises_short_values_to_1_5_seconds():
    assert hook_duration({"duration": 1.0}, 30.0) == 1.5
    assert hook_duration({"duration": 1.5}, 30.0) == 1.5


def test_hook_duration_caps_at_30_percent_of_a_long_clip():
    assert hook_duration({"duration": 20.0}, 30.0) == pytest.approx(9.0)


def test_hook_duration_cap_never_drops_below_2_seconds_on_short_clips():
    # 30% of 5s is 1.5s, but the cap floor is 2.0s.
    assert hook_duration({"duration": 10.0}, 5.0) == 2.0


def test_hook_duration_accepts_numeric_strings():
    assert hook_duration({"duration": "3.5"}, 30.0) == 3.5


@pytest.mark.parametrize("bad", ["abc", None, [1], float("nan"), float("inf"), {}])
def test_hook_duration_falls_back_to_default_for_bad_values(bad, caplog):
    with caplog.at_level(logging.WARNING):
        result = hook_duration({"duration": bad}, 30.0)

    assert result == 2.6
    assert "using the 2.6s default" in caplog.text


def test_callout_timing_returns_start_and_duration_unchanged_in_range():
    assert callout_timing({"local_start": 5.0, "duration": 3.0}, 30.0) == (5.0, 3.0)


def test_callout_timing_default_duration_is_2_seconds():
    assert callout_timing({"local_start": 5.0}, 30.0) == (5.0, 2.0)


def test_callout_timing_clamps_negative_start_to_zero():
    assert callout_timing({"local_start": -4.0, "duration": 2.0}, 30.0) == (0.0, 2.0)


def test_callout_timing_keeps_start_half_a_second_before_clip_end():
    assert callout_timing({"local_start": 29.5, "duration": 2.0}, 30.0) == (29.5, 0.6)
    start, _ = callout_timing({"local_start": 40.0, "duration": 2.0}, 30.0)
    assert start == 29.5


def test_callout_timing_shortens_duration_to_fit_the_clip():
    assert callout_timing({"local_start": 10.0, "duration": 50.0}, 30.0) == (10.0, 20.0)


def test_callout_timing_enforces_a_0_6_second_minimum_duration():
    assert callout_timing({"local_start": 5.0, "duration": 0.1}, 30.0) == (5.0, 0.6)


def test_callout_timing_handles_a_clip_shorter_than_half_a_second():
    assert callout_timing({"local_start": 1.0, "duration": 2.0}, 0.4) == (0.0, 0.6)


@pytest.mark.parametrize(
    "callout",
    [
        None,
        "text",
        [("local_start", 1)],
        {},
        {"duration": 2.0},
        {"local_start": "x"},
        {"local_start": None},
        {"local_start": 1.0, "duration": "x"},
        {"local_start": float("nan")},
        {"local_start": 1.0, "duration": float("inf")},
    ],
)
def test_callout_timing_returns_none_for_unusable_callouts(callout):
    assert callout_timing(callout, 30.0) is None
