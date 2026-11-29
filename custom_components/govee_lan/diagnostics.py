"""Diagnostics download: per-lamp state as the integration sees it. Secrets are redacted."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import GoveeLanConfigEntry
from .const import REDACT


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: GoveeLanConfigEntry) -> dict[str, Any]:
    hub = entry.runtime_data.hub
    return {
        "entry": async_redact_data(dict(entry.data), REDACT),
        "options": async_redact_data(dict(entry.options), REDACT),
        "lamps": {ip: lamp.diagnostics() for ip, lamp in hub.lamps.items()},
        "toggles": {d: v[1] for d, v in (entry.runtime_data.toggles or {}).items()},
    }
