"""Pin CLI behavior of helper scripts (payload fields, verdicts, output)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from scripts import build_metricool_payloads
from shortsmith._process import CLIP_TIMEOUT_S, SOURCE_TIMEOUT_S


def test_metricool_payloads_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    all_dir = tmp_path / "all"
    all_dir.mkdir()
    (all_dir / "a.txt").write_text("\n  First line here  \nsecond\n", encoding="utf-8")
    (all_dir / "a.json").write_text(
        json.dumps({"title": "Meta Title", "keywords": ["k1", 2], "viral_score": 5}),
        encoding="utf-8",
    )
    (all_dir / "b.txt").write_text("Beta caption", encoding="utf-8")
    (all_dir / "b.json").write_text("not json", encoding="utf-8")
    (all_dir / "c.txt").write_text("No url", encoding="utf-8")
    url_map = tmp_path / "u.json"
    url_map.write_text(
        json.dumps({"a.mp4": "https://x.invalid/a", "b": "https://x.invalid/b"}), encoding="utf-8"
    )
    out = tmp_path / "out.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "x",
            "--all-dir",
            str(all_dir),
            "--url-map",
            str(url_map),
            "--blog-id",
            "77",
            "--networks",
            "facebook, youtube,twitter",
            "--per-day",
            "1",
            "--times",
            "09:00,13:00",
            "--tz",
            "UTC",
            "--start",
            "2026-03-01",
            "--out",
            str(out),
        ],
    )
    assert build_metricool_payloads.main() == 0
    payloads = json.loads(out.read_text(encoding="utf-8"))
    assert [p["base"] for p in payloads] == ["a", "b"]  # score order: 5 before 0
    a, b = payloads
    assert a["blogId"] == "77"
    assert a["date"] == "2026-03-01T09:00:00"
    assert b["date"] == "2026-03-02T09:00:00"
    info = a["info"]
    assert info["text"] == "First line here  \nsecond"
    assert info["media"] == ["https://x.invalid/a"]
    assert info["publicationDate"] == {"dateTime": "2026-03-01T09:00:00", "timezone": "UTC"}
    assert info["providers"] == [
        {"network": "facebook"},
        {"network": "youtube"},
        {"network": "twitter"},
    ]
    assert info["facebookData"] == {"type": "REEL", "title": "First line here"}
    assert info["youtubeData"]["tags"] == ["k1", "2"]
    assert info["twitterData"] == {"tags": []}
    assert b["info"]["text"] == "Beta caption"
    assert b["info"]["youtubeData"]["title"] == "Beta caption"
    assert capsys.readouterr().out == (
        f"Wrote 2 payloads -> {out} (1/day from 2026-03-01, networks: facebook,youtube,twitter)\n"
    )


def test_verify_deliverables_fail_line_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    import subprocess

    from scripts import verify_deliverables as vd

    folder = tmp_path / "renders" / "_all"
    folder.mkdir(parents=True)
    monkeypatch.setattr(vd, "ALL_DIR", folder)
    monkeypatch.setattr(vd, "KIT_RENDERS", folder.parent)
    monkeypatch.setattr(vd.shutil, "which", lambda _: "ffprobe")
    monkeypatch.setattr(vd, "resolve_executable", lambda _: "ffprobe")
    (folder / "z.mp4").write_bytes(b"")
    (folder / "z.json").write_text("{", encoding="utf-8")
    (folder / "y.mp4").write_bytes(b"x")
    (folder / "y.txt").write_text("cap", encoding="utf-8")
    (folder / "y.json").write_text('{"title": "t"}', encoding="utf-8")
    (folder / "y.jpg").write_bytes(b"j")
    info = {
        "streams": [{"codec_type": "video", "width": 1080, "height": 1920}],
        "format": {"duration": "9"},
    }
    timeouts = []

    def fake_probe(c, **k):
        timeouts.append(k.get("timeout"))
        return subprocess.CompletedProcess(c, 0, stdout=json.dumps(info))

    monkeypatch.setattr(subprocess, "run", fake_probe)
    assert vd.main() == 1
    assert timeouts and set(timeouts) == {CLIP_TIMEOUT_S}
    out = capsys.readouterr().out
    assert (
        "FAIL  z: zero-byte mp4; missing/empty caption .txt; metadata .json invalid; "
        "missing thumbnail .jpg\n"
    ) in out
    assert "FAIL  y: no audio stream; metadata missing title/description\n" in out


_SMOKE_TIMEOUTS: dict[str, object] = {}


def _run_smoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    probe_info: dict | None,
    probe_rc: int = 0,
    run_rc: int = 0,
    make_output: bool = True,
    words: list | None = None,
) -> int:
    import subprocess

    from scripts import smoke_test

    timeouts = _SMOKE_TIMEOUTS
    timeouts.clear()
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"v")
    work = tmp_path / "work"
    (work / "vertical").mkdir(parents=True, exist_ok=True)
    (work / "vertical" / "short-01.mp4").unlink(missing_ok=True)
    if make_output:
        (work / "vertical" / "short-01.mp4").write_bytes(b"o")
    (work / "transcript.json").write_text(
        json.dumps([{"end": 2.0}] if words is None else words), encoding="utf-8"
    )
    monkeypatch.setattr(smoke_test, "VIDEO", video)
    monkeypatch.setattr(smoke_test.shutil, "which", lambda _: "x")
    monkeypatch.setattr(smoke_test.config, "make_work_dir", lambda _v: work)
    monkeypatch.setattr(smoke_test, "resolve_executable", lambda n: n)

    def fake_run(cmd, **kw):
        timeouts[cmd[0]] = kw.get("timeout")
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(
                cmd, probe_rc, stdout=json.dumps(probe_info), stderr="bad"
            )
        return subprocess.CompletedProcess(cmd, run_rc)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return smoke_test.main()


_GOOD = {
    "streams": [{"codec_type": "video", "width": 1080, "height": 1920}, {"codec_type": "audio"}],
    "format": {"duration": "2"},
}


def test_smoke_pass_and_fail_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    assert _run_smoke(tmp_path, monkeypatch, probe_info=_GOOD) == 0
    assert "[smoke] PASS" in capsys.readouterr().out
    assert _SMOKE_TIMEOUTS == {"ffprobe": CLIP_TIMEOUT_S, "uv": SOURCE_TIMEOUT_S}
    bad = {
        "streams": [{"codec_type": "video", "width": 720, "height": 1280}],
        "format": {"duration": "0.1"},
    }
    assert _run_smoke(tmp_path, monkeypatch, probe_info=bad) == 6
    err = capsys.readouterr().err
    assert "FAIL: video stream is not 1080x1920" in err
    assert "FAIL: no audio stream in output" in err
    assert "FAIL: output too short (0.1s)" in err
    assert _run_smoke(tmp_path, monkeypatch, probe_info=_GOOD, probe_rc=1) == 5
    assert "ERROR: ffprobe failed: bad" in capsys.readouterr().err
    assert _run_smoke(tmp_path, monkeypatch, probe_info=_GOOD, make_output=False) == 4
    assert _run_smoke(tmp_path, monkeypatch, probe_info=_GOOD, run_rc=7) == 7
    assert _run_smoke(tmp_path, monkeypatch, probe_info=_GOOD, run_rc=124) == 124
    assert _run_smoke(tmp_path, monkeypatch, probe_info=_GOOD, words=[]) == 3
    # no video stream at all: sdur falls back to 0, dur 2 passes, dims fail
    assert (
        _run_smoke(
            tmp_path,
            monkeypatch,
            probe_info={"streams": [{"codec_type": "audio"}], "format": {"duration": "2"}},
        )
        == 6
    )


def test_smoke_missing_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from scripts import smoke_test

    monkeypatch.setattr(smoke_test.shutil, "which", lambda t: None if t == "uv" else "x")
    assert smoke_test.main() == 2
    assert "ERROR: not on PATH: uv" in capsys.readouterr().err
    monkeypatch.setattr(smoke_test.shutil, "which", lambda _: "x")
    monkeypatch.setattr(smoke_test, "VIDEO", tmp_path / "none.mp4")
    assert smoke_test.main() == 2
    assert "sample clip not found" in capsys.readouterr().err
