"""Light entities: one per lamp, plus its segments."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ATTR_TRANSITION,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import GoveeLanConfigEntry
from .core.lamp import Lamp
from .entity import device_for


def to_percent(brightness: int) -> int:
    return max(1, min(100, round(brightness * 100 / 255)))


def to_ha(percent: int) -> int:
    return max(1, min(255, round(percent * 255 / 100)))


async def async_setup_entry(
    hass: HomeAssistant, entry: GoveeLanConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    entities: list[LightEntity] = []
    for lamp in entry.runtime_data.hub.lamps.values():
        entities.append(GoveeLight(lamp))
        entities.extend(GoveeSegment(lamp, i) for i in range(len(lamp.segments)))
    async_add_entities(entities)


class GoveeSegment(LightEntity):
    """One segment of a lamp, painted over the LAN stream. Shows the main look until painted."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_color_mode = ColorMode.RGB

    def __init__(self, lamp: Lamp, index: int) -> None:
        self._lamp = lamp
        self._index = index
        compact, self._attr_device_info = device_for(lamp)
        self._attr_unique_id = f"{compact}-segment-{index + 1:03d}"
        self._attr_name = f"Segment {index + 1:03d}"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._lamp.add_listener(self.async_write_ha_state))

    @property
    def _segment(self):
        return self._lamp.segments[self._index]

    @property
    def available(self) -> bool:
        return self._lamp.available and self._lamp.state is not None

    @property
    def is_on(self) -> bool | None:
        seg = self._segment
        if seg is not None:
            return seg[1] > 0 and any(seg[0])
        return self._lamp.state.on if self._lamp.state else None

    @property
    def brightness(self) -> int | None:
        seg = self._segment
        if seg is not None:
            return seg[1] or None
        s = self._lamp.state
        return to_ha(s.brightness) if s else None

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        seg = self._segment
        return seg[0] if seg is not None else self._lamp.fill_colour()

    async def async_turn_on(self, **kwargs: Any) -> None:
        seg = self._segment or (self._lamp.fill_colour(), 255)
        rgb = tuple(kwargs.get(ATTR_RGB_COLOR) or seg[0])
        level = kwargs.get(ATTR_BRIGHTNESS) or seg[1] or 255
        self._lamp.set_segment(self._index, (rgb, int(level)))  # type: ignore[arg-type]

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._lamp.set_segment(self._index, None)


class GoveeLight(LightEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.RGB}

    def __init__(self, lamp: Lamp) -> None:
        self._lamp = lamp
        compact, self._attr_device_info = device_for(lamp)
        self._attr_unique_id = compact
        self._attr_min_color_temp_kelvin, self._attr_max_color_temp_kelvin = lamp.model.kelvin

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._lamp.add_listener(self._changed))

    def _changed(self) -> None:
        version = self._lamp.info.get("wifiVersionSoft")
        if version and self.device_entry and self.device_entry.sw_version != version:
            dr.async_get(self.hass).async_update_device(self.device_entry.id, sw_version=version)
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return self._lamp.available and self._lamp.state is not None

    @property
    def supported_features(self) -> LightEntityFeature:
        features = LightEntityFeature.TRANSITION
        if self._lamp.scenes:
            features |= LightEntityFeature.EFFECT
        return features

    @property
    def effect_list(self) -> list[str] | None:
        return list(self._lamp.scenes) or None

    @property
    def effect(self) -> str | None:
        return self._lamp.effect

    @property
    def is_on(self) -> bool | None:
        return self._lamp.state.on if self._lamp.state else None

    @property
    def brightness(self) -> int | None:
        s = self._lamp.state
        return to_ha(s.brightness) if s else None

    @property
    def color_mode(self) -> ColorMode:
        s = self._lamp.state
        return ColorMode.COLOR_TEMP if s and s.kelvin else ColorMode.RGB

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        s = self._lamp.state
        return s.rgb if s and not s.kelvin else None

    @property
    def color_temp_kelvin(self) -> int | None:
        s = self._lamp.state
        return s.kelvin if s else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        if kwargs.get(ATTR_EFFECT):
            self._lamp.play_scene(kwargs[ATTR_EFFECT])
            if brightness is not None:
                self._lamp.turn_on(brightness=to_percent(brightness))  # scenes keep playing at a new brightness
            return
        self._lamp.turn_on(
            brightness=to_percent(brightness) if brightness is not None else None,
            rgb=kwargs.get(ATTR_RGB_COLOR),
            kelvin=kwargs.get(ATTR_COLOR_TEMP_KELVIN),
            transition=kwargs.get(ATTR_TRANSITION),
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._lamp.turn_off(transition=kwargs.get(ATTR_TRANSITION))
