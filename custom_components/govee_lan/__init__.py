"""Govee lights over the LAN API, with light state that never comes from the cloud."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import CONF_LAMPS
from .core.hub import Hub

PLATFORMS = [Platform.LIGHT]

type GoveeLanConfigEntry = ConfigEntry[Hub]


async def async_setup_entry(hass: HomeAssistant, entry: GoveeLanConfigEntry) -> bool:
    def create_task(coro, name):
        return entry.async_create_background_task(hass, coro, name)

    hub = Hub(entry.data[CONF_LAMPS], create_task=create_task)
    try:
        await hub.start()
    except OSError as err:
        raise ConfigEntryNotReady(f"Cannot listen on UDP port 4002: {err}") from err
    entry.runtime_data = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GoveeLanConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.stop()
    return unloaded
