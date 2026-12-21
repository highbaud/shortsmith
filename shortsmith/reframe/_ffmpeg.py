"""ffmpeg encode calls shared by every reframe mode."""

from __future__ import annotations

from pathlib import Path

from .._process import CLIP_TIMEOUT_S, resolve_executable, run_command

# x264 settings the reframe outputs share. `_ENCODE_ARGS` also pins the GOP,
# which every path sets except the center-crop fallback below, so that one
# composes the parts it needs instead.
_X264_ARGS = ["-c:v", "libx264", "-preset", "medium", "-crf", "18"]
_MUX_ARGS = ["-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart"]
_ENCODE_ARGS = [*_X264_ARGS, "-g", "30", "-keyint_min", "30", *_MUX_ARGS]


def run_ffmpeg_vf(src_video: Path, out_video: Path, vf: str) -> None:
    run_command(
        [
            resolve_executable("ffmpeg"),
            "-y",
            "-i",
            str(src_video),
            "-vf",
            vf,
            *_ENCODE_ARGS,
            str(out_video),
        ],
        timeout=CLIP_TIMEOUT_S,
        check=True,
        capture_output=True,
    )


def run_ffmpeg_filter_complex(src_video: Path, out_video: Path, filtergraph: str) -> None:
    """Encode the filtergraph's [outv] beside the source's own audio.

    Exactly one `-i` and one audio mapping: passing the file twice is what
    doubles the audio on a two-up source, because each input carries its own
    copy of the same track.
    """
    run_command(
        [
            resolve_executable("ffmpeg"),
            "-y",
            "-i",
            str(src_video),
            "-filter_complex",
            filtergraph,
            "-map",
            "[outv]",
            "-map",
            "0:a?",
            *_ENCODE_ARGS,
            str(out_video),
        ],
        timeout=CLIP_TIMEOUT_S,
        check=True,
        capture_output=True,
    )


def ffmpeg_center_crop(src_video: Path, out_video: Path) -> None:
    """Dumb fallback: center-crop 9:16 strip."""
    run_command(
        [
            resolve_executable("ffmpeg"),
            "-y",
            "-i",
            str(src_video),
            "-vf",
            "crop=ih*9/16:ih,scale=1080:1920:flags=lanczos",
            *_X264_ARGS,
            *_MUX_ARGS,
            str(out_video),
        ],
        timeout=CLIP_TIMEOUT_S,
        check=True,
        capture_output=True,
    )
