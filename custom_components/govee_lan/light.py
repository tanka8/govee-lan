"""Light entities: one per lamp."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    ATTR_TRANSITION,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import GoveeLanConfigEntry
from .const import DOMAIN
from .core.lamp import Lamp


def to_percent(brightness: int) -> int:
    return max(1, min(100, round(brightness * 100 / 255)))


def to_ha(percent: int) -> int:
    return max(1, min(255, round(percent * 255 / 100)))


async def async_setup_entry(
    hass: HomeAssistant, entry: GoveeLanConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(GoveeLight(lamp) for lamp in entry.runtime_data.lamps.values())


class GoveeLight(LightEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.RGB}
    _attr_supported_features = LightEntityFeature.TRANSITION

    def __init__(self, lamp: Lamp) -> None:
        self._lamp = lamp
        compact = lamp.device_id.replace(":", "").lower()
        self._attr_unique_id = compact
        self._attr_min_color_temp_kelvin, self._attr_max_color_temp_kelvin = lamp.model.kelvin
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, compact)},
            manufacturer="Govee",
            model=lamp.model.name,
            model_id=lamp.sku,
            name=f"{lamp.model.name} {compact[-4:].upper()}",
        )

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
        self._lamp.turn_on(
            brightness=to_percent(brightness) if brightness is not None else None,
            rgb=kwargs.get(ATTR_RGB_COLOR),
            kelvin=kwargs.get(ATTR_COLOR_TEMP_KELVIN),
            transition=kwargs.get(ATTR_TRANSITION),
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._lamp.turn_off(transition=kwargs.get(ATTR_TRANSITION))
