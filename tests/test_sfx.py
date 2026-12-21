"""Tests for sfx.plan_events — deterministic SFX placement."""
from __future__ import annotations

from pathlib import Path

import pytest

from shortsmith import sfx
from shortsmith.config import Config
from shortsmith.sfx import load_sfx_map, plan_events

# Pretend every slot has a file.
FULL_MAP = {s: Path(f"{s}.wav") for s in
            ("swipe-in", "swipe-out", "hook-impact", "cash-register",
             "wrong-answer", "ding", "whoosh")}


def _words(spec):
    return [{"text": t, "start": s, "end": e} for t, s, e in spec]


@pytest.mark.parametrize("manifest_text", ["{", "[]", '{"swipe-in": "hit.wav"}'])
def test_invalid_pack_uses_fallback_and_reports_the_problem(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, manifest_text: str,
) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "pack.json").write_text(manifest_text, encoding="utf-8")
    fallback = tmp_path / "swipe-in.wav"
    fallback.write_bytes(b"audio")

    assert load_sfx_map(tmp_path) == {"swipe-in": [fallback]}
    assert "pack.json" in caplog.text


def test_pack_ignores_invalid_entries_and_directories(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "pack.json").write_text(
        '{"swipe-in": ["hit.wav", "folder"], "ding": [42]}', encoding="utf-8",
    )
    hit = pack / "hit.wav"
    hit.write_bytes(b"audio")
    (pack / "folder").mkdir()

    assert load_sfx_map(tmp_path) == {"swipe-in": [hit]}
    assert "ding" in caplog.text


def test_invalid_callout_timing_is_reported(caplog: pytest.LogCaptureFixture) -> None:
    events = plan_events({"callouts": [{"local_start": "invalid"}]}, [], FULL_MAP, Config(), 30.0)
    assert events == []
    assert "callout" in caplog.text


def test_hook_impact_at_start():
    clip = {"hook": {"text": "Big claim"}, "callouts": []}
    ev = plan_events(clip, [], FULL_MAP, Config(), 30.0)
    assert any(e.slot == "hook-impact" and e.t < 0.2 for e in ev)


def test_callout_swipe_in_only_by_default():
    # swipe-out is opt-in; default config emits only swipe-in on a callout.
    clip = {"callouts": [{"local_start": 10.0, "duration": 2.5, "text": "POINT"}]}
    ev = plan_events(clip, [], FULL_MAP, Config(), 30.0)
    ins = [e for e in ev if e.slot == "swipe-in"]
    outs = [e for e in ev if e.slot == "swipe-out"]
    assert len(ins) == 1 and abs(ins[0].t - 10.0) < 0.01
    assert outs == []


def test_callout_swipe_out_when_enabled():
    cfg = Config()
    cfg.sfx_swipe_out = True
    clip = {"callouts": [{"local_start": 10.0, "duration": 2.5, "text": "POINT"}]}
    ev = plan_events(clip, [], FULL_MAP, cfg, 30.0)
    outs = [e for e in ev if e.slot == "swipe-out"]
    assert len(outs) == 1 and abs(outs[0].t - 12.5) < 0.01


def test_bigstat_suppresses_its_swipe():
    # The bigstat callout should get a ding and NOT also a swipe-in at the same t.
    clip = {"callouts": [{"local_start": 5.0, "duration": 2.0, "text": "$293M", "style": "bigstat"}]}
    ev = plan_events(clip, [], FULL_MAP, Config(), 30.0)
    at5 = [e for e in ev if abs(e.t - 5.0) < 0.01]
    slots = {e.slot for e in at5}
    assert "ding" in slots and "swipe-in" not in slots


def test_bigstat_dollar_gets_ding():
    clip = {"callouts": [
        {"local_start": 5.0, "duration": 2.0, "text": "$293M", "style": "bigstat"},
        {"local_start": 9.0, "duration": 2.0, "text": "JUST WORDS", "style": "punch"},
    ]}
    ev = plan_events(clip, [], FULL_MAP, Config(), 30.0)
    dings = [e for e in ev if e.slot == "ding"]
    assert len(dings) == 1 and abs(dings[0].t - 5.0) < 0.01  # only the bigstat $


def test_sparing_cash_register_first_money_only():
    cfg = Config()
    cfg.sfx_semantic_mode = "sparing"
    words = _words([
        ("I", 0.0, 0.2), ("made", 0.3, 0.6), ("a", 0.7, 0.8),
        ("million", 1.0, 1.5), ("dollars", 1.6, 2.1),
        ("then", 5.0, 5.3), ("another", 5.4, 5.9), ("million", 6.0, 6.5),
    ])
    ev = plan_events({"callouts": []}, words, FULL_MAP, cfg, 30.0)
    cash = [e for e in ev if e.slot == "cash-register"]
    assert len(cash) == 1
    assert abs(cash[0].t - 1.0) < 0.01  # first money word ("million")


def test_every_mode_multiple_cash():
    cfg = Config()
    cfg.sfx_semantic_mode = "every"
    words = _words([("million", 1.0, 1.5), ("cash", 6.0, 6.4), ("rich", 12.0, 12.4)])
    ev = plan_events({"callouts": []}, words, FULL_MAP, cfg, 30.0)
    assert len([e for e in ev if e.slot == "cash-register"]) == 3


def test_off_mode_structural_only():
    cfg = Config()
    cfg.sfx_semantic_mode = "off"
    clip = {"callouts": [{"local_start": 5.0, "duration": 2.0, "text": "$1M", "style": "bigstat"}]}
    words = _words([("million", 1.0, 1.5), ("crashed", 4.0, 4.5)])
    ev = plan_events(clip, words, FULL_MAP, cfg, 30.0)
    assert all(e.slot in ("swipe-in", "swipe-out", "hook-impact") for e in ev)
    assert not any(e.slot in ("cash-register", "ding", "wrong-answer") for e in ev)


def test_sparing_wrong_answer_first_negative_only():
    cfg = Config()
    cfg.sfx_semantic_mode = "sparing"
    words = _words([
        ("the", 0.0, 0.1), ("market", 0.2, 0.5),
        ("crashed", 1.0, 1.4),                          # first negative — fires
        ("everyone", 5.0, 5.4), ("got", 5.5, 5.7),
        ("rugged", 6.0, 6.4),                           # second — suppressed in sparing
    ])
    ev = plan_events({"callouts": []}, words, FULL_MAP, cfg, 30.0)
    wa = [e for e in ev if e.slot == "wrong-answer"]
    assert len(wa) == 1
    assert abs(wa[0].t - 1.0) < 0.01


def test_every_mode_multiple_wrong_answers():
    cfg = Config()
    cfg.sfx_semantic_mode = "every"
    words = _words([("crashed", 1.0, 1.4), ("scammed", 6.0, 6.4), ("rekt", 12.0, 12.4)])
    ev = plan_events({"callouts": []}, words, FULL_MAP, cfg, 30.0)
    assert len([e for e in ev if e.slot == "wrong-answer"]) == 3


def test_wrong_answer_punctuation_stripped():
    # "crashed," with a trailing comma should still match the keyword list.
    cfg = Config()
    words = _words([("crashed,", 1.0, 1.4)])
    ev = plan_events({"callouts": []}, words, FULL_MAP, cfg, 30.0)
    assert any(e.slot == "wrong-answer" for e in ev)


def test_wrong_answer_skipped_when_slot_missing():
    # If pack.json has no wrong-answer entry, the trigger must silently skip.
    partial = {s: Path(f"{s}.wav") for s in
               ("swipe-in", "hook-impact", "cash-register", "ding", "whoosh")}
    words = _words([("crashed", 1.0, 1.4)])
    ev = plan_events({"callouts": []}, words, partial, Config(), 30.0)
    assert not any(e.slot == "wrong-answer" for e in ev)


def test_missing_slots_are_skipped():
    partial = {"swipe-in": Path("swipe-in.wav")}  # only one slot present
    clip = {"hook": {"text": "x"}, "callouts": [{"local_start": 5.0, "duration": 2.0, "text": "$1M", "style": "bigstat"}]}
    words = _words([("million", 1.0, 1.5)])
    ev = plan_events(clip, words, partial, Config(), 30.0)
    assert {e.slot for e in ev} <= {"swipe-in"}


@pytest.mark.parametrize("mode", ["sparing", "every", "off"])
def test_sound_and_visual_word_cues_agree(mode):
    from shortsmith.vfx import plan_vfx_events

    cfg = Config(sfx_semantic_mode=mode, vfx_enabled=True)
    cfg.vfx_triggers = {"cash-register": ["glare"], "wrong-answer": ["zoom-punch"]}
    words = _words([
        ("$1.30,", -1, -0.5), ("crashed,", -0.5, -0.1),
        ("30k", 1, 1.5), ("million", 2, 2.5),
        ("crashed,", 3, 3.5), ("scammed", 4, 4.5), ("$20", 11, 12),
    ])
    sounds = plan_events({}, words, FULL_MAP, cfg, 10)
    visuals = plan_vfx_events({}, words, cfg, 10)
    effects = {"cash-register": "glare", "wrong-answer": "zoom-punch"}
    assert sorted((e.t, effects[e.slot]) for e in sounds) == [
        (e.t, e.effect) for e in visuals
    ]
    expected = {"sparing": [1, 3], "every": [1, 2, 3, 4], "off": []}
    assert [e.t for e in sounds] == expected[mode]


def test_bad_hook_and_callout_leave_valid_sound_cues(caplog):
    clip = {"hook": "manual hook", "callouts": [None, {
        "local_start": 2, "text": "point", "style": "punch",
    }]}
    events = plan_events(clip, [], FULL_MAP, Config(), 10)
    assert [(e.t, e.slot) for e in events] == [(2, "swipe-in")]
    assert "expected an object" in caplog.text


@pytest.mark.parametrize("time", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_authored_cues_do_not_enter_sound_or_visual_plans(time, caplog):
    from shortsmith.vfx import plan_vfx_events

    clip = {"callouts": [{"local_start": time, "text": "$1M", "style": "bigstat"}]}
    words = [{"text": "million", "start": time, "end": time}]
    cfg = Config(vfx_enabled=True)
    assert plan_events(clip, words, FULL_MAP, cfg, 10) == []
    assert plan_vfx_events(clip, words, cfg, 10) == []
    assert "timing must be finite" in caplog.text


_PIN_MAP = {s: [Path(f"{s}.wav")] for s in
            ("swipe-in", "swipe-out", "hook-impact", "cash-register",
             "wrong-answer", "ding", "whoosh")}
_PIN_CLIP = {"hook": {"text": "Big"}, "callouts": [
    {"local_start": 5.0, "duration": 2.0, "text": "$5M", "style": "bigstat"},
    {"local_start": 8.0, "duration": 1.5, "text": "point"},
    {"local_start": 25.0, "text": "late"},
    {"local_start": -3.0, "duration": 1.0, "text": "early"},
    {"local_start": "bad"}, {"duration": 1},
]}
_PIN_WORDS = [{"text": t, "start": s} for t, s in [
    ("Million,", 1.0), ("million", 1.04), ("crashed", 3.0), ("$20", 9.0),
    ("cash", 12.0), ("rip", 21.0), ("5k", -1.0)]]
_SWIPES_OFF = [
    (0.0, "swipe-in", 0.55), (0.05, "hook-impact", 0.7), (5.0, "swipe-in", 0.55),
    (8.0, "swipe-in", 0.55), (20.0, "swipe-in", 0.55)]
_PINNED_PLANS = {
    ("sparing", False): [
        (0.0, "swipe-in", 0.55), (0.05, "hook-impact", 0.7), (1.0, "cash-register", 0.85),
        (3.0, "wrong-answer", 0.7), (5.0, "ding", 0.7), (8.0, "swipe-in", 0.55),
        (20.0, "swipe-in", 0.55)],
    ("sparing", True): [
        (0.0, "swipe-in", 0.55), (0.05, "hook-impact", 0.7), (1.0, "cash-register", 0.85),
        (1.0, "swipe-out", 0.45), (3.0, "wrong-answer", 0.7), (5.0, "ding", 0.7),
        (7.0, "swipe-out", 0.45), (8.0, "swipe-in", 0.55), (9.5, "swipe-out", 0.45),
        (20.0, "swipe-in", 0.55), (20.0, "swipe-out", 0.45)],
    ("every", False): [
        (0.0, "swipe-in", 0.55), (0.05, "hook-impact", 0.7), (1.0, "cash-register", 0.85),
        (3.0, "wrong-answer", 0.7), (5.0, "ding", 0.7), (8.0, "swipe-in", 0.55),
        (9.0, "cash-register", 0.85), (12.0, "cash-register", 0.85), (20.0, "swipe-in", 0.55)],
    ("every", True): [
        (0.0, "swipe-in", 0.55), (0.05, "hook-impact", 0.7), (1.0, "cash-register", 0.85),
        (1.0, "swipe-out", 0.45), (3.0, "wrong-answer", 0.7),
        (5.0, "ding", 0.7), (7.0, "swipe-out", 0.45), (8.0, "swipe-in", 0.55),
        (9.0, "cash-register", 0.85), (9.5, "swipe-out", 0.45), (12.0, "cash-register", 0.85),
        (20.0, "swipe-in", 0.55), (20.0, "swipe-out", 0.45)],
    ("off", False): _SWIPES_OFF,
    ("off", True): [
        (0.0, "swipe-in", 0.55), (0.05, "hook-impact", 0.7), (1.0, "swipe-out", 0.45),
        (5.0, "swipe-in", 0.55), (7.0, "swipe-out", 0.45), (8.0, "swipe-in", 0.55),
        (9.5, "swipe-out", 0.45), (20.0, "swipe-in", 0.55), (20.0, "swipe-out", 0.45)],
}


@pytest.mark.parametrize(("mode", "swipe_out"), list(_PINNED_PLANS))
def test_plan_events_pinned_event_lists(mode: str, swipe_out: bool) -> None:
    cfg = Config(sfx_semantic_mode=mode, sfx_swipe_out=swipe_out)
    events = plan_events(_PIN_CLIP, _PIN_WORDS, _PIN_MAP, cfg, 20.0)
    assert [(e.t, e.slot, e.gain) for e in events] == _PINNED_PLANS[(mode, swipe_out)]


def test_plan_events_defaults_missing_slot_gain_to_one() -> None:
    cfg = Config(sfx_slot_gain={})
    events = plan_events({"hook": {"text": "x"}}, [], _PIN_MAP, cfg, 10.0)
    assert [(e.t, e.slot, e.gain) for e in events] == [(0.05, "hook-impact", 1.0)]


def test_blank_hook_text_and_missing_slot_add_no_events() -> None:
    clip = {"hook": {"text": "  "}, "callouts": [{"local_start": 1.0, "text": "$5", "style": "bigstat"}]}
    partial = {"swipe-in": [Path("swipe-in.wav")]}
    events = plan_events(clip, [], partial, Config(), 10.0)
    assert [(e.t, e.slot) for e in events] == [(1.0, "swipe-in")]


def test_pack_with_no_existing_files_falls_back_to_slot_files(tmp_path: Path) -> None:
    (tmp_path / "pack").mkdir()
    (tmp_path / "pack" / "pack.json").write_text('{"ding": ["gone.wav"]}', encoding="utf-8")
    (tmp_path / "ding.mp3").write_bytes(b"a")
    (tmp_path / "ding.wav").write_bytes(b"a")
    assert load_sfx_map(tmp_path) == {"ding": [tmp_path / "ding.wav"]}


def test_pack_keeps_valid_slots_and_skips_missing_files(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "pack.json").write_text('{"ding": ["a.wav", "gone.wav", "b.wav"]}', encoding="utf-8")
    (pack / "a.wav").write_bytes(b"a")
    (pack / "b.wav").write_bytes(b"b")
    assert load_sfx_map(tmp_path) == {"ding": [pack / "a.wav", pack / "b.wav"]}


def test_missing_sfx_dir_gives_empty_map(tmp_path: Path) -> None:
    assert load_sfx_map(tmp_path / "nope") == {}


def test_dedupe_drops_same_slot_within_80ms_even_with_other_slot_between() -> None:
    clip = {
        "callouts": [
            {"local_start": 1.00, "duration": 2.0, "text": "FIRST"},
            {"local_start": 1.04, "duration": 2.0, "text": "SECOND"},
        ]
    }
    words = _words([("money", 1.02, 1.20)])
    events = plan_events(clip, words, FULL_MAP, Config(), 10.0)
    assert [(e.t, e.slot) for e in events] == [(1.0, "swipe-in"), (1.02, "cash-register")]


def test_add_sfx_mix_clip_catches_subprocess_error_and_removes_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from shortsmith.rendering import add_sfx

    proj = tmp_path / "short-01-clip"
    final = proj / "renders" / "final.mp4"
    final.parent.mkdir(parents=True)
    final.write_bytes(b"video")

    def boom(src, events, sfx_map, tmp, cfg):
        tmp.write_bytes(b"partial")
        raise subprocess.CalledProcessError(1, ["ffmpeg"])

    monkeypatch.setattr(add_sfx.sfx, "apply_sfx", boom)
    ok, _out = add_sfx._mix_clip(final, proj, [], FULL_MAP, Config(), overwrite=False)
    assert ok is False
    assert not (proj / "renders" / "_sfx_tmp.mp4").exists()


def test_apply_sfx_raises_command_failed_with_the_stderr_tail_when_the_mix_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from shortsmith._process import CommandFailed

    def failing_ffmpeg(command, **_options):
        return subprocess.CompletedProcess(command, 1, "", "x" * 600 + "codec boom")

    monkeypatch.setattr(subprocess, "run", failing_ffmpeg)
    monkeypatch.setattr(sfx, "resolve_executable", lambda name: name)
    event = sfx.SfxEvent(t=1.0, slot="whoosh", gain=1.0)

    with pytest.raises(CommandFailed) as failure:
        sfx.apply_sfx(tmp_path / "f.mp4", [event], {"whoosh": [tmp_path / "w.wav"]},
                      tmp_path / "o.mp4", Config())

    message = str(failure.value)
    assert message.startswith("SFX mix failed for f.mp4: ")
    assert message.endswith("codec boom")
    assert len(message) < 450


def test_add_sfx_mix_clip_logs_a_failed_mix_once_and_removes_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    from shortsmith._process import CommandFailed
    from shortsmith.rendering import add_sfx

    proj = tmp_path / "short-01-clip"
    final = proj / "renders" / "final.mp4"
    final.parent.mkdir(parents=True)
    final.write_bytes(b"video")

    def failed_mix(src, events, sfx_map, tmp, cfg):
        tmp.write_bytes(b"partial")
        raise CommandFailed("SFX mix failed for final.mp4: codec boom")

    monkeypatch.setattr(add_sfx.sfx, "apply_sfx", failed_mix)
    ok, _out = add_sfx._mix_clip(final, proj, [], FULL_MAP, Config(), overwrite=False)

    assert ok is False
    assert not (proj / "renders" / "_sfx_tmp.mp4").exists()
    (line,) = [record.getMessage() for record in caplog.records]
    assert "short-01-clip" in line
    assert "codec boom" in line


def test_add_sfx_mix_clip_moves_a_finished_mix_into_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from shortsmith.rendering import add_sfx

    proj = tmp_path / "short-01-clip"
    final = proj / "renders" / "final.mp4"
    final.parent.mkdir(parents=True)
    final.write_bytes(b"video")
    monkeypatch.setattr(
        add_sfx.sfx, "apply_sfx", lambda src, events, sfx_map, tmp, cfg: tmp.write_bytes(b"mixed")
    )

    ok, out = add_sfx._mix_clip(final, proj, [], FULL_MAP, Config(), overwrite=False)

    assert ok is True
    assert out.read_bytes() == b"mixed"
    assert not (proj / "renders" / "_sfx_tmp.mp4").exists()
