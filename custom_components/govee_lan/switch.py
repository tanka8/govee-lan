"""Zone toggles (gradient, bottom/side/ripple light) through Govee's Platform API.

Only created when an API key is set in the integration's options. State is polled every 10
minutes and shown optimistically after a command.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import GoveeLanConfigEntry
from .core.cloud import TOGGLES, CloudError
from .core.lamp import Lamp
from .entity import device_for


async def async_setup_entry(
    hass: HomeAssistant, entry: GoveeLanConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    data = entry.runtime_data
    if not data.toggles or data.cloud is None or data.toggle_state is None:
        return
    entities = []
    for lamp in data.hub.lamps.values():
        sku, instances = data.toggles.get(lamp.device_id, ("", []))
        entities.extend(GoveeToggle(data, lamp, sku, instance) for instance in instances)
    async_add_entities(entities)


class GoveeToggle(CoordinatorEntity, SwitchEntity):
    _attr_has_entity_name = True

    def __init__(self, data, lamp: Lamp, sku: str, instance: str) -> None:
        super().__init__(data.toggle_state)
        self._cloud = data.cloud
        self._lamp = lamp
        self._sku = sku
        self._instance = instance
        compact, self._attr_device_info = device_for(lamp)
        self._attr_unique_id = f"{compact}-{instance}"
        self._attr_name = TOGGLES[instance]
        self._optimistic: bool | None = None

    @property
    def is_on(self) -> bool | None:
        if self._optimistic is not None:
            return self._optimistic
        state = (self.coordinator.data or {}).get(self._lamp.device_id, {})
        return state.get(self._instance)

    @callback
    def _handle_coordinator_update(self) -> None:
        self._optimistic = None  # a fresh poll wins
        super()._handle_coordinator_update()

    async def _set(self, on: bool) -> None:
        try:
            await self._cloud.set_toggle(self._sku, self._lamp.device_id, self._instance, on)
        except CloudError as err:
            raise HomeAssistantError(f"Govee's API refused the change: {err}") from err
        self._optimistic = on
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
