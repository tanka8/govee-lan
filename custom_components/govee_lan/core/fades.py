"""Choosing and computing transitions. Pure functions; no I/O and no Home Assistant imports.

Methods, from what was tested by eye on real lamps (see docs/protocol.md):
- colour -> colour, including dimming: stream per-segment frames; the lamp's own brightness is
  held at the higher end and the RGB values carry the change.
- colour -> off: stream to black, then switch off (no flash on the lamps tested).
- anything with a white end: the white LEDs only (RGB-made whites look wrong). Short: one
  command and the lamp's own fade. Long: step the lamp's brightness 1% at a time.
- off -> on: the lamp's own fade-in, one command.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .models import Model

INSTANT = "instant"
STREAM_COLOUR = "stream_colour"
STREAM_OFF = "stream_off"
WHITE_STEPS = "white_steps"
WHITE_OFF = "white_off"

LONG_WHITE = 5.0  # seconds; shorter white transitions use the lamp's own fade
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


def choose(current: Look | None, target: Look, duration: float | None, model: Model) -> Plan:
    if not duration or duration <= 0 or current is None:
        return Plan(INSTANT)
    duration = min(float(duration), MAX_DURATION)
    if not target.on:
        if not current.on:
            return Plan(INSTANT)
        if current.rgb is not None and not current.kelvin and model.stream:
            return Plan(STREAM_OFF, duration, current, target, hold=current.brightness)
        if duration >= LONG_WHITE or current.kelvin:
            return Plan(WHITE_OFF, duration, current, target)
        return Plan(INSTANT)
    if not current.on:
        return Plan(INSTANT)  # the lamp's own fade-in, already in the new look
    colour_both = current.rgb is not None and not current.kelvin and target.rgb is not None and not target.kelvin
    if colour_both and model.stream:
        return Plan(STREAM_COLOUR, duration, current, target, hold=max(current.brightness, target.brightness))
    white_both = bool(current.kelvin) and bool(target.kelvin)
    if white_both and duration >= LONG_WHITE and current.brightness != target.brightness:
        return Plan(WHITE_STEPS, duration, current, target)
    return Plan(INSTANT)  # white <-> colour: the lamp's own crossfade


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
    """(seconds from start, brightness) for a stepped white fade, at least MIN_STEP apart, ending on target."""
    b0 = plan.start.brightness
    b1 = 1 if plan.kind == WHITE_OFF else plan.end.brightness
    span = abs(b1 - b0)
    if span == 0:
        return []
    count = max(1, min(span, int(plan.duration // MIN_STEP)))
    out = []
    for i in range(1, count + 1):
        f = i / count
        b = round(brightness_at(float(b0), float(b1), f)) if b1 else b0 + (b1 - b0) * f
        b = max(1, min(100, int(round(b))))
        t = plan.duration * f
        if not out or out[-1][1] != b:
            out.append((t, b))
    if out[-1][1] != b1:
        out.append((plan.duration, b1))
    return out
