"""Govee's Platform API, used only for switches the LAN API has no command for (zone toggles).

Light state never comes from here. Only three endpoints are ever called, over HTTPS, with the
key in a header; the key is never logged. No Home Assistant imports: the caller passes an
aiohttp-style session.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

BASE = "https://openapi.api.govee.com/router/api/v1/"
ALLOWED = {("GET", "user/devices"), ("POST", "device/state"), ("POST", "device/control")}
TOGGLES = {
    "gradientToggle": "Gradient",
    "bottomLightToggle": "Bottom light",
    "sideLightToggle": "Side light",
    "rippleLightToggle": "Ripple light",
}
MAX_RESPONSE = 1_000_000
TIMEOUT = 15


class CloudError(Exception):
    pass


async def read_capped(resp: Any, limit: int) -> bytes:
    """The whole body, or ValueError past `limit` bytes. (`content.read(n)` may return one chunk.)"""
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.content.iter_chunked(65536):
        total += len(chunk)
        if total > limit:
            raise ValueError("response too large")
        chunks.append(chunk)
    return b"".join(chunks)


class AuthError(CloudError):
    pass


class Cloud:
    def __init__(self, session: Any, api_key: str) -> None:
        self._session = session
        self._key = api_key

    async def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        if (method, path) not in ALLOWED:
            raise ValueError("endpoint not allowed")
        headers = {"Govee-API-Key": self._key, "Content-Type": "application/json"}
        body = None if payload is None else {"requestId": str(uuid.uuid4()), "payload": payload}
        try:
            async with asyncio.timeout(TIMEOUT):
                async with self._session.request(method, BASE + path, json=body, headers=headers) as resp:
                    status = resp.status
                    raw = await read_capped(resp, MAX_RESPONSE)
        except ValueError as err:
            raise CloudError(f"{path}: response too large") from err
        except (OSError, TimeoutError) as err:  # aiohttp's ClientError is an OSError
            raise CloudError(f"{path}: {type(err).__name__}") from err
        if status in (401, 403):
            raise AuthError("Govee rejected the API key")
        try:
            data = json.loads(raw)
        except ValueError as err:
            raise CloudError(f"{path}: not JSON") from err
        if not isinstance(data, dict) or status != 200 or data.get("code", 200) != 200:
            msg = (data.get("msg") or data.get("message")) if isinstance(data, dict) else None
            raise CloudError(f"{path}: HTTP {status} {str(msg)[:80] if msg else ''}".strip())
        return data

    async def toggles(self) -> dict[str, tuple[str, list[str]]]:
        """{device id: (sku, [toggle instances we expose])} for the account's devices."""
        data = await self._request("GET", "user/devices")
        out: dict[str, tuple[str, list[str]]] = {}
        for dev in data.get("data") or []:
            if not isinstance(dev, dict) or not isinstance(dev.get("device"), str) or not isinstance(dev.get("sku"), str):
                continue
            caps = [
                c.get("instance") for c in dev.get("capabilities") or []
                if isinstance(c, dict) and c.get("type") == "devices.capabilities.toggle" and c.get("instance") in TOGGLES
            ]
            if caps:
                out[dev["device"]] = (dev["sku"], caps)
        return out

    async def state(self, sku: str, device: str) -> dict[str, bool]:
        data = await self._request("POST", "device/state", {"sku": sku, "device": device})
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        out: dict[str, bool] = {}
        for c in payload.get("capabilities") or []:
            if isinstance(c, dict) and c.get("instance") in TOGGLES and isinstance(c.get("state"), dict):
                value = c["state"].get("value")
                if isinstance(value, (int, bool)):
                    out[c["instance"]] = bool(value)
        return out

    async def set_toggle(self, sku: str, device: str, instance: str, on: bool) -> None:
        if instance not in TOGGLES:
            raise ValueError("unknown toggle")
        await self._request("POST", "device/control", {
            "sku": sku, "device": device,
            "capability": {"type": "devices.capabilities.toggle", "instance": instance, "value": 1 if on else 0},
        })
