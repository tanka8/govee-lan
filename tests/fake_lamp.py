"""A pretend Govee lamp: applies commands it is sent and answers devStatus like a real one."""

from __future__ import annotations

import asyncio
import base64
import json


class FakeLamp:
    def __init__(self, on=False, brightness=50, rgb=(255, 255, 255), kelvin=0, kelvin_floor=0):
        self.on = on
        self.brightness = brightness
        self.rgb = rgb
        self.kelvin = kelvin
        self.kelvin_floor = kelvin_floor  # e.g. 2702: reads back this instead of anything lower
        self.silent = False
        self.drop: list[str] = []  # commands to drop once each, e.g. ["colorwc"]
        self.sent: list[tuple[str, dict]] = []
        self.lamp = None  # the core Lamp, set by the test
        self.streaming = False
        self.frames: list[list[tuple[int, int, int]]] = []

    def status(self) -> dict:
        return {
            "onOff": 1 if self.on else 0,
            "brightness": self.brightness,
            "color": {"r": self.rgb[0], "g": self.rgb[1], "b": self.rgb[2]},
            "colorTemInKelvin": self.kelvin,
        }

    def send(self, ip: str, payload: bytes) -> None:
        msg = json.loads(payload)["msg"]
        cmd, data = msg["cmd"], msg["data"]
        self.sent.append((cmd, data))
        if cmd in self.drop:
            self.drop.remove(cmd)
            return
        if cmd == "devStatus":
            if not self.silent:
                asyncio.get_running_loop().call_soon(self.lamp.handle_status, self.status())
        elif cmd == "razer":
            raw = base64.b64decode(data["pt"])
            if raw[:5] == bytes([0xBB, 0x00, 0x01, 0xB1, 0x01]):
                self.streaming = True
            elif raw[:5] == bytes([0xBB, 0x00, 0x01, 0xB1, 0x00]):
                self.streaming = False
            elif raw[3] == 0xB0 and self.streaming:
                n = raw[5]
                body = raw[6:6 + 3 * n]
                self.frames.append([tuple(body[i:i + 3]) for i in range(0, len(body), 3)])
        elif cmd == "turn":
            self.on = data["value"] == 1
            if not self.on:
                self.streaming = False
        elif cmd == "brightness":
            self.on, self.brightness = True, data["value"]
        elif cmd == "colorwc":
            self.on = True
            self.streaming = False  # a plain colour command leaves stream mode (seen on real lamps)
            k = data.get("colorTemInKelvin", 0)
            if k:
                self.kelvin = max(k, self.kelvin_floor)
            else:
                c = data["color"]
                self.rgb, self.kelvin = (c["r"], c["g"], c["b"]), 0

    def commands(self) -> list[str]:
        """Commands sent, without status queries and without stream frames (the arm packet stays)."""
        out = []
        for c, d in self.sent:
            if c == "devStatus":
                continue
            if c == "razer":
                raw = base64.b64decode(d["pt"])
                if raw[3] == 0xB0:
                    continue
                c = "arm" if raw[4] == 1 else "disarm"
            out.append(c)
        return out
