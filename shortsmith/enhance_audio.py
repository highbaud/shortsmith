"""Step 5: Speech enhancement.

Default engine: ClearerVoice-Studio MossFormer2_SE_48K (48 kHz full-band speech
enhancement, SOTA on the DNS Challenge). Runs in a sibling uv project located
at `AUDIO_ENHANCE_PROJECT` (default: `<repo>/audio-enhance`) so its torch/numpy
don't collide with shortsmith's.

For each cleaned clip we:
1. Extract audio to 48 kHz mono WAV.
2. Batch-call ClearerVoice over every clip in one subprocess (single model load).
3. Mux the enhanced WAV back over each cleaned video.

Fallback engines (voicefixer, resemble, deepfilter) are kept for any clip the
primary engine fails on.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from . import normalize
from ._process import resolve_executable
from .config import AUDIO_ENHANCE_PROJECT, Config
from .records import ClipManifest

log = logging.getLogger(__name__)

_FALLBACK_ENGINES = ("voicefixer", "resemble", "deepfilter")


@dataclass(frozen=True)
class _EnhancementJob:
    manifest: ClipManifest
    cleaned: Path
    src_wav: Path
    enh_wav: Path
    out_video: Path


def enhance_all(
    clip_manifests: list[ClipManifest],
    work_dir: Path,
    cfg: Config,
) -> list[ClipManifest]:
    """Enhance audio for every cleaned clip. Updates manifests with enhanced_path."""
    enhanced_dir = work_dir / "enhanced"
    enhanced_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = enhanced_dir / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    jobs = _plan_jobs(clip_manifests, enhanced_dir, tmp_dir)

    # 1. Extract all source WAVs at 48 kHz mono
    for job in jobs:
        _extract_source(job)

    # 2. Run primary engine in batch
    for job in jobs:
        job.enh_wav.unlink(missing_ok=True)
    engine = cfg.enhance_engine.lower()
    successful_indices = _enhance_primary(jobs) if engine == "clearvoice" else set()

    # 3. Fall back per-clip for any not yet enhanced
    fallback_engines = [e for e in _FALLBACK_ENGINES if e != engine]
    for index, job in enumerate(jobs):
        if index in successful_indices and job.enh_wav.is_file():
            continue
        _enhance_with_fallbacks(job, [engine, *fallback_engines])

    # 3.5 Loudness normalization (two-pass loudnorm) to a consistent LUFS.
    if cfg.loudness_enabled:
        for job in jobs:
            _normalize_enhanced(job, cfg)

    # 4. Mux enhanced audio back over each cleaned video
    for job in jobs:
        _mux_enhanced(job)

    _cleanup_tmp(jobs, tmp_dir)

    return clip_manifests


def _plan_jobs(
    clip_manifests: list[ClipManifest], enhanced_dir: Path, tmp_dir: Path,
) -> list[_EnhancementJob]:
    jobs: list[_EnhancementJob] = []
    for m in clip_manifests:
        rank = m["rank"]
        cleaned = Path(m.get("cleaned_path") or m["raw_path"])
        out_video = enhanced_dir / f"short-{rank:02d}.mp4"
        src_wav = tmp_dir / f"short-{rank:02d}_src.wav"
        enh_wav = tmp_dir / f"short-{rank:02d}_enh.wav"
        jobs.append(_EnhancementJob(m, cleaned, src_wav, enh_wav, out_video))
    return jobs


def _extract_source(job: _EnhancementJob) -> None:
    log.debug("Extract audio: short-%02d", job.manifest["rank"])
    subprocess.run([
        resolve_executable("ffmpeg"), "-y",
        "-i", str(job.cleaned),
        "-vn", "-ac", "1", "-ar", "48000",
        str(job.src_wav),
    ], check=True, capture_output=True)


def _cleanup_tmp(jobs: list[_EnhancementJob], tmp_dir: Path) -> None:
    """Remove tmp wavs (keep the dir for inspection if anything failed)."""
    try:
        for job in jobs:
            job.src_wav.unlink(missing_ok=True)
            job.enh_wav.unlink(missing_ok=True)
        tmp_dir.rmdir()
    except OSError:
        pass


def _enhance_primary(jobs: list[_EnhancementJob]) -> set[int]:
    try:
        done = _run_clearvoice_batch(
            [(job.src_wav, job.enh_wav) for job in jobs], log_prefix="clearvoice"
        )
    except Exception as e:
        log.warning("ClearerVoice batch failed: %s. Falling back per-clip.", e)
        return set()
    log.info("ClearerVoice enhanced %d/%d clips", len(done), len(jobs))
    return done


def _enhance_with_fallbacks(job: _EnhancementJob, engines: list[str]) -> None:
    rank = job.manifest["rank"]
    for eng in engines:
        if eng not in _FALLBACK_ENGINES:
            continue
        job.enh_wav.unlink(missing_ok=True)
        try:
            if eng == "voicefixer":
                _run_voicefixer(job.src_wav, job.enh_wav)
            elif eng == "resemble":
                _run_resemble(job.src_wav, job.enh_wav)
            elif eng == "deepfilter":
                _run_deepfilter(job.src_wav, job.enh_wav)
            if not job.enh_wav.is_file():
                raise RuntimeError(f"{eng} produced no output")
            log.info("Fallback %s enhanced short-%02d", eng, rank)
            break
        except Exception as e:
            job.enh_wav.unlink(missing_ok=True)
            log.warning("short-%02d fallback %s failed: %s", rank, eng, e)
    if not job.enh_wav.is_file():
        log.warning("short-%02d: all engines failed; using original audio", rank)
        shutil.copy(job.src_wav, job.enh_wav)


def _normalize_enhanced(job: _EnhancementJob, cfg: Config) -> None:
    norm_wav = job.enh_wav.with_name(job.enh_wav.stem + "_norm.wav")
    norm_wav.unlink(missing_ok=True)
    ok = normalize.loudnorm_two_pass(job.enh_wav, norm_wav, cfg)
    if ok and norm_wav.exists():
        # Replace enh_wav with the normalized version for muxing.
        norm_wav.replace(job.enh_wav)
        log.info("Normalized short-%02d to %.1f LUFS",
                 job.manifest["rank"], cfg.loudness_target_lufs)
    else:
        norm_wav.unlink(missing_ok=True)


def _mux_enhanced(job: _EnhancementJob) -> None:
    log.debug("Mux audio: short-%02d", job.manifest["rank"])
    subprocess.run([
        resolve_executable("ffmpeg"), "-y",
        "-i", str(job.cleaned),
        "-i", str(job.enh_wav),
        "-map", "0:v", "-map", "1:a",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        "-movflags", "+faststart",
        str(job.out_video),
    ], check=True, capture_output=True)
    # Update manifest
    job.manifest["enhanced_path"] = str(job.out_video)


def _run_clearvoice_batch(jobs: list[tuple[Path, Path]], log_prefix: str = "cv") -> set[int]:
    """Invoke audio-enhance/enhance_batch.py with all jobs in one subprocess.

    Returns the successful job indices (0-based, matching jobs order). Callers
    require both a reported success and a current output file.
    """
    if not AUDIO_ENHANCE_PROJECT.exists():
        raise FileNotFoundError(f"audio-enhance project not found at {AUDIO_ENHANCE_PROJECT}")
    enhance_batch_py = AUDIO_ENHANCE_PROJECT / "enhance_batch.py"
    if not enhance_batch_py.exists():
        raise FileNotFoundError(f"enhance_batch.py not found at {enhance_batch_py}")

    manifest = [{"in": str(src), "out": str(dst)} for src, dst in jobs]
    payload = json.dumps(manifest)

    proc = subprocess.Popen(
        [
            resolve_executable("uv"), "run",
            "--project", str(AUDIO_ENHANCE_PROJECT),
            "python", str(enhance_batch_py),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        stdout, stderr = proc.communicate(input=payload, timeout=3600)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise

    ok_indices: set[int] = set()
    by_path = {str(src): i for i, (src, _) in enumerate(jobs)}
    for evt in _json_events(stdout):
        _handle_clearvoice_event(evt, by_path, ok_indices, log_prefix)

    if proc.returncode != 0:
        log.warning("clearvoice subprocess exit=%d stderr=%s", proc.returncode, stderr[-400:])
        if not ok_indices:
            raise RuntimeError(f"clearvoice subprocess failed: {stderr[-200:]}")

    return ok_indices


def _json_events(stdout: str) -> Iterator[dict]:
    """Yield each stdout line that parses as a JSON object; skip the rest."""
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def _handle_clearvoice_event(
    evt: dict, by_path: dict[str, int], ok_indices: set[int], log_prefix: str,
) -> None:
    if evt.get("event") == "ok":
        idx = by_path.get(evt.get("in", ""))
        if idx is not None:
            ok_indices.add(idx)
        log.info("%s: short %s -> %s (%.1fs)", log_prefix,
                 Path(evt.get("in", "?")).stem, Path(evt.get("out", "?")).stem,
                 evt.get("seconds", 0))
    elif evt.get("event") == "fail":
        log.warning("%s: %s failed: %s", log_prefix, evt.get("in", "?"),
                    evt.get("error") or evt.get("reason"))
    elif evt.get("event") == "model_loaded":
        log.info("%s: model loaded in %.1fs", log_prefix, evt.get("seconds", 0))


def _run_voicefixer(src_wav: Path, out_wav: Path) -> None:
    import torch
    from voicefixer import VoiceFixer

    vf = VoiceFixer()
    cuda = torch.cuda.is_available()
    vf.restore(input=str(src_wav), output=str(out_wav), cuda=cuda, mode=0)
    if not out_wav.exists():
        raise RuntimeError("voicefixer produced no output")


def _run_resemble(src_wav: Path, out_wav: Path) -> None:
    tmp_in = src_wav.parent / "_re_in"
    tmp_out = src_wav.parent / "_re_out"
    tmp_in.mkdir(exist_ok=True)
    tmp_out.mkdir(exist_ok=True)
    staged = tmp_in / src_wav.name
    shutil.copy(src_wav, staged)
    for previous in tmp_out.glob(f"{src_wav.stem}*.wav"):
        previous.unlink()
    subprocess.run([
        resolve_executable("resemble-enhance"), str(tmp_in), str(tmp_out),
    ], check=True, capture_output=True)
    produced = list(tmp_out.glob(f"{src_wav.stem}*.wav"))
    if not produced:
        raise RuntimeError("Resemble Enhance produced no output")
    shutil.copy(produced[0], out_wav)
    shutil.rmtree(tmp_in, ignore_errors=True)
    shutil.rmtree(tmp_out, ignore_errors=True)


def _run_deepfilter(src_wav: Path, out_wav: Path) -> None:
    tmp_out = src_wav.parent / "_df_out"
    tmp_out.mkdir(exist_ok=True)
    for previous in tmp_out.glob(f"{src_wav.stem}*.wav"):
        previous.unlink()
    subprocess.run([
        resolve_executable("deepFilter"), str(src_wav), "-o", str(tmp_out),
    ], check=True, capture_output=True)
    produced = list(tmp_out.glob(f"{src_wav.stem}*.wav"))
    if not produced:
        raise RuntimeError("DeepFilterNet produced no output")
    shutil.copy(produced[0], out_wav)
    shutil.rmtree(tmp_out, ignore_errors=True)
