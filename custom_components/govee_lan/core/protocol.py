"""Govee LAN API messages and the UDP transport. No Home Assistant imports.

Lamps listen for commands on UDP 4003, answer scans sent to 4001, and send every reply
(scan and devStatus) to UDP port 4002 of the sender. Replies carry no request id and a
devStatus reply carries no device id, so replies are matched to lamps by source address.
"""

from __future__ import annotations

import asyncio
import base64
import errno
import ipaddress
import json
import logging
from collections.abc import Callable, Iterable, Sequence

_LOGGER = logging.getLogger(__name__)

SCAN_PORT = 4001
LISTEN_PORT = 4002
COMMAND_PORT = 4003
MAX_DATAGRAM = 4096

RGB = tuple[int, int, int]


def _message(cmd: str, data: dict) -> bytes:
    return json.dumps({"msg": {"cmd": cmd, "data": data}}, separators=(",", ":")).encode()


def scan() -> bytes:
    return _message("scan", {"account_topic": "reserve"})


def dev_status() -> bytes:
    return _message("devStatus", {})


def turn(on: bool) -> bytes:
    return _message("turn", {"value": 1 if on else 0})


def brightness(percent: int) -> bytes:
    return _message("brightness", {"value": max(1, min(100, int(percent)))})


def color(rgb: Sequence[int]) -> bytes:
    r, g, b = (_channel(v) for v in rgb)
    return _message("colorwc", {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0})


def kelvin(value: int) -> bytes:
    return _message("colorwc", {"color": {"r": 0, "g": 0, "b": 0}, "colorTemInKelvin": int(value)})


def pt_real(packets: Iterable[str]) -> bytes:
    return _message("ptReal", {"command": list(packets)})


def _channel(v: float) -> int:
    return max(0, min(255, round(v)))


def with_checksum(raw: Sequence[int]) -> bytes:
    x = 0
    for b in raw:
        x ^= b
    return bytes(list(raw) + [x])


# Per-segment ("razer") stream. Arm turns per-segment mode on; re-sending it while frames
# stream blacks some strips out, so it is sent once per stream session.
ARM = with_checksum([0xBB, 0x00, 0x01, 0xB1, 0x01])
DISARM = with_checksum([0xBB, 0x00, 0x01, 0xB1, 0x00])


def razer_frame(colors: Sequence[Sequence[float]], blend: int = 0) -> bytes:
    """`BB <len hi> <len lo> B0 <blend> <n> R G B ...` plus XOR of everything before it."""
    body = [0xB0, blend & 0xFF, len(colors)] + [_channel(v) for c in colors for v in c]
    n = len(body) - 1
    return with_checksum([0xBB, n >> 8, n & 0xFF] + body)


def razer(raw: bytes) -> bytes:
    return _message("razer", {"pt": base64.b64encode(raw).decode()})


def parse(datagram: bytes) -> tuple[str, dict] | None:
    """(cmd, data) from a lamp reply, or None if it is not a well-formed Govee message."""
    if len(datagram) > MAX_DATAGRAM:
        return None
    try:
        msg = json.loads(datagram)["msg"]
        cmd, data = msg["cmd"], msg["data"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(cmd, str) or not isinstance(data, dict):
        return None
    return cmd, data


_LAN_RANGES = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def is_private_ipv4(host: str) -> bool:
    """True only for a host address in an RFC 1918 range.

    `ipaddress.is_private` also accepts 0.0.0.0, 255.255.255.255 and documentation ranges,
    none of which can be a lamp.
    """
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.version != 4 or not any(ip in net for net in _LAN_RANGES):
        return False
    last = int(ip) & 0xFF
    return last not in (0, 255)  # network or broadcast address on the usual /24


Handler = Callable[[str, str, dict], None]  # (source ip, cmd, data)


class Transport(asyncio.DatagramProtocol):
    """One socket on 0.0.0.0:4002 that sends commands and receives every reply.

    Only datagrams from addresses in `allowed` reach the handler; anything else is dropped.
    """

    def __init__(self, handler: Handler, allowed: Iterable[str] = ()) -> None:
        self._handler = handler
        self.allowed: set[str] = set(allowed)
        self._transport: asyncio.DatagramTransport | None = None
        self._closed = asyncio.Event()

    @classmethod
    async def open(
        cls, handler: Handler, allowed: Iterable[str] = (), port: int = LISTEN_PORT, wait_for_port: float = 3.0
    ) -> Transport:
        """Bind the socket. If the port is still held (a previous socket closing during a reload),
        retry for up to `wait_for_port` seconds before giving up."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_for_port
        while True:
            proto = cls(handler, allowed)
            try:
                await loop.create_datagram_endpoint(lambda: proto, local_addr=("0.0.0.0", port))
                return proto
            except OSError as err:
                if err.errno != errno.EADDRINUSE or loop.time() >= deadline:
                    raise
            await asyncio.sleep(0.2)

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def connection_lost(self, exc: Exception | None) -> None:
        self._closed.set()

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        ip = addr[0]
        if ip not in self.allowed:
            return
        parsed = parse(data)
        if parsed is None:
            _LOGGER.debug("Ignoring malformed datagram from %s", ip)
            return
        try:
            self._handler(ip, *parsed)
        except Exception:  # a bad reply must never break the socket
            _LOGGER.exception("Error handling a reply from %s", ip)

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("UDP error: %s", exc)

    def send(self, ip: str, payload: bytes, port: int = COMMAND_PORT) -> None:
        if self._transport is None or self._transport.is_closing():
            raise ConnectionError("transport closed")
        if ip not in self.allowed:
            raise ValueError("not a configured lamp")
        self._transport.sendto(payload, (ip, port))

    def close(self) -> None:
        """Start closing. The port is free only once connection_lost has run; use aclose() to wait."""
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        else:
            self._closed.set()

    async def aclose(self) -> None:
        """Close and wait until the port is released, so the next bind (a reload) can't collide."""
        self.close()
        try:
            await asyncio.wait_for(self._closed.wait(), 2.0)
        except asyncio.TimeoutError:
            pass
