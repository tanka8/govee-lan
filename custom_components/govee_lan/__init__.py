"""Govee lights over the LAN API, with light state that never comes from the cloud."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import timedelta

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_API_KEY, CONF_LAMPS, DOMAIN
from .core import scenes
from .core.cloud import AuthError, Cloud, CloudError, read_capped
from .core.hub import Hub

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.LIGHT, Platform.SWITCH]
SCENE_REFRESH = 7 * 24 * 3600
CACHE_FORMAT = 2  # entries carry sceneType; older ones are fetched again
TOGGLE_POLL = timedelta(minutes=10)


@dataclass
class RuntimeData:
    hub: Hub
    cloud: Cloud | None = None
    toggles: dict[str, tuple[str, list[str]]] | None = None  # device id -> (sku, toggle instances)
    toggle_state: DataUpdateCoordinator | None = None


type GoveeLanConfigEntry = ConfigEntry[RuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: GoveeLanConfigEntry) -> bool:
    def create_task(coro, name):
        return entry.async_create_background_task(hass, coro, name)

    hub = Hub(entry.data[CONF_LAMPS], create_task=create_task)
    try:
        await hub.start()
    except OSError as err:
        raise ConfigEntryNotReady(f"Cannot listen on UDP port 4002: {err}") from err
    data = RuntimeData(hub)
    entry.runtime_data = data

    key = entry.options.get(CONF_API_KEY)
    if key:
        await _setup_cloud(hass, entry, data, key)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload))

    # Scene libraries load in the background, so setup never waits on Govee's servers.
    entry.async_create_background_task(hass, _load_scenes(hass, hub), "govee_lan scenes")

    async def refresh_scenes(_now) -> None:  # a coroutine, so HA runs it on the event loop
        await _load_scenes(hass, hub)

    entry.async_on_unload(async_track_time_interval(hass, refresh_scenes, timedelta(hours=24)))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GoveeLanConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.hub.stop()
    return unloaded


async def _reload(hass: HomeAssistant, entry: GoveeLanConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def _setup_cloud(hass: HomeAssistant, entry: GoveeLanConfigEntry, data: RuntimeData, key: str) -> None:
    """Zone toggles only. Any failure here leaves the lights working, without the toggles."""
    cloud = Cloud(async_get_clientsession(hass), key)
    lan_ids = {lamp.device_id for lamp in data.hub.lamps.values()}
    try:
        toggles = {d: v for d, v in (await cloud.toggles()).items() if d in lan_ids}
    except AuthError:
        _LOGGER.warning("Govee rejected the API key; zone toggles are off. Check it in the integration's options.")
        return
    except CloudError as err:
        _LOGGER.warning("Govee's API is unavailable (%s); zone toggles are off until the next reload.", err)
        return

    async def update() -> dict[str, dict[str, bool]]:
        out: dict[str, dict[str, bool]] = {}
        for device, (sku, _) in toggles.items():
            try:
                out[device] = await cloud.state(sku, device)
            except CloudError as err:
                raise UpdateFailed(str(err)) from err
        return out

    coordinator = DataUpdateCoordinator(
        hass, _LOGGER, config_entry=entry, name="govee_lan toggles", update_method=update, update_interval=TOGGLE_POLL)
    await coordinator.async_refresh()
    data.cloud, data.toggles, data.toggle_state = cloud, toggles, coordinator


async def _load_scenes(hass: HomeAssistant, hub: Hub) -> None:
    store: Store = Store(hass, 1, f"{DOMAIN}.scenes")
    try:
        cached = await store.async_load() or {}
    except (OSError, ValueError):
        cached = {}
    if not isinstance(cached, dict):
        cached = {}
    session = async_get_clientsession(hass)
    changed = False
    for sku in sorted({lamp.sku for lamp in hub.lamps.values()}):
        entry = cached.get(sku) if isinstance(cached.get(sku), dict) else None
        if entry is None or entry.get("format") != CACHE_FORMAT or time.time() - float(entry.get("fetched", 0)) > SCENE_REFRESH:
            try:
                async with asyncio.timeout(20):
                    async with session.get(scenes.CATALOG_URL, params={"sku": sku}, headers=scenes.CATALOG_HEADERS) as resp:
                        resp.raise_for_status()
                        raw = await read_capped(resp, scenes.MAX_CATALOG_BYTES)
                parsed = scenes.parse_catalog(json.loads(raw), sku)
                entry = {"format": CACHE_FORMAT, "fetched": time.time(), "scenes": {k: [p, c, t] for k, (p, c, t) in parsed.items()}}
                cached[sku] = entry
                changed = True
                _LOGGER.debug("Scene library for %s: %d scenes", sku, len(parsed))
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                log = _LOGGER.warning if entry is None else _LOGGER.debug
                log("Scene library for %s unavailable (%s)%s", sku, err, "" if entry is None else "; keeping the cached one")
        if entry is None:
            continue
        try:
            library = {str(k): (str(v[0]), int(v[1]), int(v[2]) if len(v) > 2 else -1) for k, v in entry["scenes"].items()}
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            continue
        for lamp in hub.lamps.values():
            if lamp.sku == sku:
                lamp.set_scenes(scenes.playable(library, lamp.model.lan_scene_types))
    if changed:
        await store.async_save(cached)
