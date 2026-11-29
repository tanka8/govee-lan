"""Shared device info for a lamp's entities."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .core.lamp import Lamp


def device_for(lamp: Lamp) -> tuple[str, DeviceInfo]:
    compact = lamp.device_id.replace(":", "").lower()
    return compact, DeviceInfo(
        identifiers={(DOMAIN, compact)},
        manufacturer="Govee",
        model=lamp.model.name,
        model_id=lamp.sku,
        name=f"{lamp.model.name} {compact[-4:].upper()}",
    )
