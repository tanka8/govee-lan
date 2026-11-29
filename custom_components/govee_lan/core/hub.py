"""All configured lamps behind one UDP socket. No Home Assistant imports."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable

from . import protocol
from .lamp import Lamp, TaskFactory, Timing

_LOGGER = logging.getLogger(__name__)

RESCAN_INTERVAL = 600.0
RESCAN_FIRST = 5.0  # after start, so the first scan doesn't land next to the first devStatus

_DEVICE_ID = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5,7}$")
_SKU = re.compile(r"^[A-Za-z0-9]{3,10}$")


def valid_scan(data: dict) -> bool:
    """A scan reply we are willing to store: a Govee-style device id and a short model code."""
    device, sku = data.get("device"), data.get("sku")
    return isinstance(device, str) and isinstance(sku, str) and bool(_DEVICE_ID.match(device)) and bool(_SKU.match(sku))


class Hub:
    def __init__(self, lamps: Iterable[dict], timing: Timing | None = None, create_task: TaskFactory | None = None) -> None:
        self._config = [dict(c) for c in lamps]
        self._timing = timing
        self._create_task = create_task
        self.transport: protocol.Transport | None = None
        self.lamps: dict[str, Lamp] = {}  # by ip
        self._rescan: asyncio.Task | None = None

    async def start(self) -> None:
        ips = [c["ip"] for c in self._config]
        self.transport = await protocol.Transport.open(self._on_datagram, allowed=ips)
        for c in self._config:
            lamp = Lamp(c["ip"], c["device"], c["sku"], self.transport.send, self._timing, self._create_task)
            self.lamps[lamp.ip] = lamp
            lamp.start()
        loop = asyncio.get_running_loop()
        factory = self._create_task or (lambda coro, name: loop.create_task(coro, name=name))
        self._rescan = factory(self._rescan_loop(), "govee_lan rescan")

    async def stop(self) -> None:
        if self._rescan is not None:
            self._rescan.cancel()
            await asyncio.gather(self._rescan, return_exceptions=True)
        await asyncio.gather(*(lamp.stop() for lamp in self.lamps.values()))
        if self.transport is not None:
            await self.transport.aclose()

    def _on_datagram(self, ip: str, cmd: str, data: dict) -> None:
        lamp = self.lamps.get(ip)
        if lamp is None:
            return
        if cmd == "devStatus":
            lamp.handle_status(data)
        elif cmd == "scan" and valid_scan(data):
            lamp.handle_scan(data)

    async def _rescan_loop(self) -> None:
        await asyncio.sleep(RESCAN_FIRST)
        while True:
            for ip in list(self.lamps):
                try:
                    self.transport.send(ip, protocol.scan(), protocol.SCAN_PORT)  # type: ignore[union-attr]
                except (OSError, ConnectionError, ValueError) as err:
                    _LOGGER.debug("Scan of %s failed: %s", ip, err)
            await asyncio.sleep(RESCAN_INTERVAL)


async def probe(hosts: Iterable[str], timeout: float = 2.0) -> dict[str, dict]:
    """Scan each host directly and return {ip: scan data} for those that answer.

    Opens its own socket on UDP 4002, so it only works while nothing else holds that port.
    """
    hosts = list(hosts)
    found: dict[str, dict] = {}
    done = asyncio.Event()

    def handler(ip: str, cmd: str, data: dict) -> None:
        if cmd == "scan" and valid_scan(data):
            found[ip] = {"device": data["device"], "sku": data["sku"]}
            if len(found) == len(hosts):
                done.set()

    transport = await protocol.Transport.open(handler, allowed=hosts)
    try:
        for _ in range(2):  # a second round covers a lost packet
            for ip in hosts:
                if ip not in found:
                    transport.send(ip, protocol.scan(), protocol.SCAN_PORT)
            try:
                await asyncio.wait_for(done.wait(), timeout / 2)
            except asyncio.TimeoutError:
                pass
    finally:
        await transport.aclose()  # setup binds the same port straight after the form
    return found
