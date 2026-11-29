"""What is known about each Govee model. Data only; no Home Assistant imports.

`slots` is the per-segment stream count (not the LED count). `tested` records what someone
watched work on real hardware; everything else is taken from other projects and may be wrong.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Model:
    name: str
    slots: int | None = None  # per-segment stream slots; None = unknown, no segments
    kelvin: tuple[int, int] = (2700, 6500)  # white range; outside it some lamps black out (H60B0)
    stream: bool = False  # per-segment stream mode known to work
    # Library sceneType values that play correctly over the LAN; None = offer every type.
    lan_scene_types: frozenset[int] | None = None
    tested: dict[str, str] = field(default_factory=dict)


MODELS: dict[str, Model] = {
    "H6022": Model(
        "Table Lamp 2", slots=15, kelvin=(2700, 6500), stream=True,
        tested={"stream": "2026-11-29: holds a frame, RGB sets output, colour crossfade smooth",
                "slots": "2026-11-29: 15, two clean halves"},
    ),
    "H61E5": Model(
        "COB Strip Light Pro", slots=12, kelvin=(2700, 6500), stream=True,
        tested={"stream": "2026-11-29: holds a frame; fade to black steps near the end",
                "slots": "2026-11-29: 12, two clean halves"},
    ),
    "R1630": Model(
        "Lantern Floor Lamp S", slots=4, kelvin=(2700, 6500), stream=True,
        # Its parameterised scenes are sceneType 5 (`50 <len16> ...`): generic, header dropped (with and
        # without 02) and verbatim all showed a static colour (2026-11-29). Built-ins (type 0) play.
        lan_scene_types=frozenset({0}),
        tested={"stream": "2026-11-29: holds a frame; fade to black smooth, then off with no flash",
                "scenes": "2026-11-29: Rainbow (type 0) plays; Fire (type 5) static in every framing tried"},
    ),
    "H60B0": Model(
        "Uplighter Floor Lamp", slots=8, kelvin=(2700, 6500), stream=True,
        tested={"stream": "2026-11-29: side ring and ripple follow the stream; the bottom downlight does not",
                "slots": "2026-11-29: 8, two clean halves", "scenes": "2026-11-29: Ocean plays (wrapper dropped)"},
    ),
}

UNKNOWN = Model("Govee light")


def model_for(sku: str) -> Model:
    return MODELS.get(sku, UNKNOWN)


def clamp_kelvin(model: Model, value: int) -> int:
    lo, hi = model.kelvin
    return max(lo, min(hi, int(value)))
