"""Choosing and computing transitions. Pure functions; no I/O and no Home Assistant imports.

Default methods (tanka's choice after the 2026-11-29 tests, because entering stream mode
shows a short black blink on every lamp tested):
- a change in colour or white: one command; the lamp crossfades by itself.
- a brightness change: short (under 5 s) one command and the lamp's own fade; longer, the
  lamp's brightness stepped 1% at a time, at least 1 s apart.
- to off: brightness stepped down to 1%, then off (the lamp's own off is instant).
- from off: short, the lamp's own fade-in (colour sent first); longer, on at 1% and stepped up.

Streamed fades (per-segment frames; smooth, clean end, but a blink at the start) are kept
behind `allow_stream` for later use.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .models import Model

INSTANT = "instant"
STREAM_COLOUR = "stream_colour"
STREAM_OFF = "stream_off"
STEPS = "steps"
STEPS_OFF = "steps_off"
STEPS_ON = "steps_on"

LONG = 5.0  # seconds; shorter brightness changes use the lamp's own fade
MIN_STEP = 1.0  # seconds between stepped brightness commands
GAMMA = 2.2  # dimming is interpolated in perceived lightness, so the dim end gets more time


@dataclass(frozen=True)
class Look:
    on: bool
    brightness: int  # 1-100
    rgb: tuple[int, int, int] | None = None
    kelvin: int | None = None


@dataclass(frozen=True)
class Plan:
    kind: str
    duration: float = 0.0
    start: Look | None = None
    end: Look | None = None
    hold: int = 0  # lamp brightness held during a stream


MAX_DURATION = 3600.0


def _colour(look: Look) -> bool:
    return look.rgb is not None and not look.kelvin


def choose(current: Look | None, target: Look, duration: float | None, model: Model, allow_stream: bool = False) -> Plan:
    if not duration or duration <= 0 or current is None:
        return Plan(INSTANT)
    duration = min(float(duration), MAX_DURATION)
    stream = allow_stream and model.stream
    if not target.on:
        if not current.on:
            return Plan(INSTANT)
        if stream and _colour(current):
            return Plan(STREAM_OFF, duration, current, target, hold=current.brightness)
        return Plan(STEPS_OFF, duration, current, target)  # down to 1%, then off
    if not current.on:
        if duration >= LONG and target.brightness > 1:
            return Plan(STEPS_ON, duration, current, target)
        return Plan(INSTANT)  # the lamp's own fade-in, colour sent first
    if stream and _colour(current) and _colour(target):
        return Plan(STREAM_COLOUR, duration, current, target, hold=max(current.brightness, target.brightness))
    if duration >= LONG and current.brightness != target.brightness:
        return Plan(STEPS, duration, current, target)  # colour by the lamp's crossfade, brightness stepped
    return Plan(INSTANT)


def lightness(level: float) -> float:
    """Brightness 0-1 -> perceived lightness 0-1."""
    return max(0.0, level) ** (1 / GAMMA)


def level(lightness_: float) -> float:
    return max(0.0, lightness_) ** GAMMA


def brightness_at(b0: float, b1: float, f: float) -> float:
    """Brightness (same units as b0, b1) at fraction f, linear in perceived lightness."""
    if f <= 0:
        return b0
    if f >= 1:
        return b1  # exact: the last frame is what the lamp holds, and what a handover must match
    top = max(b0, b1, 1e-9)
    return level(lightness(b0 / top) + (lightness(b1 / top) - lightness(b0 / top)) * f) * top


def frame_colour(plan: Plan, f: float) -> tuple[float, float, float]:
    """RGB to stream at fraction f of a stream plan, with the lamp's brightness held at plan.hold."""
    start, end = plan.start, plan.end
    c0 = start.rgb or (0, 0, 0)
    if plan.kind == STREAM_OFF:
        c1, b1 = c0, 0.0
    else:
        c1, b1 = end.rgb or c0, float(end.brightness)
    f = min(1.0, max(0.0, f))
    hue = [a + (b - a) * f for a, b in zip(c0, c1)]
    scale = brightness_at(float(start.brightness), b1, f) / plan.hold
    return (hue[0] * scale, hue[1] * scale, hue[2] * scale)


def frame_count(duration: float, fps: float) -> int:
    return max(1, math.ceil(duration * fps))


def white_steps(plan: Plan) -> list[tuple[float, int]]:
    """(seconds from start, brightness) for a stepped fade, at least MIN_STEP apart, ending on target.

    STEPS_OFF ends at 1% (the switch-off follows); STEPS_ON starts from 1%.
    """
    b0 = 1 if plan.kind == STEPS_ON else plan.start.brightness
    b1 = 1 if plan.kind == STEPS_OFF else plan.end.brightness
    span = abs(b1 - b0)
    if span == 0:
        return []
    count = max(1, min(span, int(plan.duration // MIN_STEP)))
    out: list[tuple[float, int]] = []
    for i in range(1, count + 1):
        f = i / count
        b = max(1, min(100, int(round(brightness_at(float(b0), float(b1), f)))))
        if not out or out[-1][1] != b:
            out.append((plan.duration * f, b))
    if out[-1][1] != b1:
        out.append((plan.duration, b1))
    return out


steps = white_steps
