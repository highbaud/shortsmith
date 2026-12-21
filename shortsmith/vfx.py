"""Visual transitions overlay (Remotion layer).

Plans when each VFX effect (glare / zoom-punch / flash) should fire, in
the same trigger taxonomy as the audio SFX (sfx.py). Pure logic — no I/O.
The Remotion render reads the resulting event list as JSON props and
draws the effects in CSS/React.

Triggers (mirrors sfx.SLOTS, but only the 4 high-impact slots fire VFX
by default; structural swipes don't pile on visual flash):
  * hook-impact   at t≈0     (opening slam)
  * ding          at each bigstat $ callout
  * cash-register on the first money-word in the clip
  * wrong-answer  on the first negative-outcome word in the clip

Each trigger can fire one or more effects, configured per slot via
Config.vfx_triggers. Default mapping:
  hook-impact   -> glare + zoom-punch + flash       (big slam)
  ding          -> glare                            (gold accent)
  cash-register -> glare + flash                    (gold money pop)
  wrong-answer  -> flash + zoom-punch               (red error punch)

Disable wholesale via cfg.vfx_enabled = False (or SHORTSMITH_VFX=off).
"""
from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass

from .config import Config
from .records import ClipSpec, TranscriptWord
from .sfx import is_bigstat_callout, semantic_cues_enabled, semantic_word_cues

log = logging.getLogger(__name__)

# Per-effect default durations (ms). Tuned so flash is shortest (punctuates),
# zoom-punch in the middle (subtle body), glare longest (cinematic sweep).
DEFAULT_DURATIONS_MS: dict[str, int] = {
    "glare":      280,
    "zoom-punch": 220,
    "flash":       90,
}

EFFECTS = tuple(DEFAULT_DURATIONS_MS.keys())


@dataclass
class VFXEvent:
    t: float                  # seconds into the final clip
    effect: str               # 'glare' | 'zoom-punch' | 'flash'
    color: str = "#ffffff"    # hex tint
    intensity: float = 1.0    # Nonnegative multiplier; values above 1 add emphasis.
    duration_ms: int = 280

    def to_props(self) -> dict[str, str | int | float]:
        """Shape matches the JSON the Remotion VFX layer expects."""
        return {
            "t": float(self.t),
            "effect": self.effect,
            "color": self.color,
            "intensity": float(self.intensity),
            "durationMs": int(self.duration_ms),
        }


def _effect_events(cfg: Config, intensity: float, t: float, slot: str,
                   clip_duration: float) -> list[VFXEvent]:
    """One event per effect bound to `slot`; none when `t` is outside the clip."""
    if t < 0.0 or t > clip_duration:
        return []
    effects = (cfg.vfx_triggers or {}).get(slot, []) or []
    color = (cfg.vfx_colors or {}).get(slot, "#ffffff")
    return [
        VFXEvent(t=t, effect=fx, color=color, intensity=intensity,
                 duration_ms=DEFAULT_DURATIONS_MS[fx])
        for fx in effects
        if fx in DEFAULT_DURATIONS_MS  # unknown effect name — skip silently
    ]


def _bigstat_times(clip: ClipSpec, clip_duration: float) -> list[float]:
    """Entrance times of the clip's bigstat callouts, clamped into the clip."""
    times: list[float] = []
    for co in clip.get("callouts") or []:
        try:
            ls = float(co["local_start"])
            if not math.isfinite(ls):
                raise ValueError("callout timing must be finite")
        except (KeyError, ValueError, TypeError) as exc:
            log.warning("Skipping VFX callout with invalid timing: %s", exc)
            continue
        if is_bigstat_callout(co):
            times.append(max(0.0, min(ls, clip_duration)))
    return times


def plan_vfx_events(clip: ClipSpec, words: Sequence[TranscriptWord], cfg: Config,
                    clip_duration: float) -> list[VFXEvent]:
    """Return the ordered visual cues for one clip without file access."""
    if not cfg.vfx_enabled:
        return []

    intensity = float(cfg.vfx_intensity)
    cues: list[tuple[float, str]] = []

    hook = clip.get("hook")
    if isinstance(hook, dict) and str(hook.get("text", "")).strip():
        cues.append((0.05, "hook-impact"))

    if semantic_cues_enabled(cfg):
        cues += [(t, "ding") for t in _bigstat_times(clip, clip_duration)]

    cues += semantic_word_cues(words, cfg, clip_duration)

    events = [e for t, slot in cues
              for e in _effect_events(cfg, intensity, t, slot, clip_duration)]
    # Sort by time. We DO NOT dedup across effects — a hook frame
    # legitimately runs glare + zoom-punch + flash simultaneously.
    events.sort(key=lambda e: (e.t, e.effect))
    return events
