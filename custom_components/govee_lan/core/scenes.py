"""Encoding Govee scenes for the LAN `ptReal` command. Pure functions; no I/O.

A scene from Govee's light-effect library is a base64 `scenceParam` plus a `sceneCode`. It is
sent as 20-byte lines: `a3 00 01 <line count> <params...>`, then `a3 <n> ...`, the last line
numbered `ff`, each padded to 19 bytes plus an XOR checksum, and finally `33 05 04 <code lo>
<code hi>`. Some models want the parameters' leading bytes changed first.

Ported from govee2mqtt (MIT) and its community fork govee2mqtt-revived (MIT), `src/ble.rs`
(`SetSceneCode::encode`, `SCENE_PREFIX_RULES`), including their test vectors.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass

MAX_PARAM_BYTES = 4096  # a library entry larger than this is not a scene we will send
MAX_LINES = 254


@dataclass(frozen=True)
class Rules:
    line_prefix: int = 0xA3
    header: tuple[int, int] | None = None  # (marker, length) of a wrapper to drop first
    prefixes: tuple[tuple[bytes, bytes], ...] = ((b"", b"\x02"),)  # first (remove, add) that matches wins


GENERIC = Rules()
RULES: dict[str, Rules] = {
    # Type-6 parameters start with 0x0a and are wanted as they are (fork tests on real lamps).
    "H607C": Rules(prefixes=((b"\x0a", b"\x0a"), (b"", b"\x02"))),
    # Same data wrapped as `51 <len16>`; the lamp ignores the upload with the wrapper on it.
    "H60B0": Rules(header=(0x51, 3), prefixes=((b"\x0a", b"\x0a"), (b"", b"\x02"))),
    # Verified on an H6022: the generic form switches it off; this one plays the scene.
    "H6022": Rules(prefixes=((b"\x41", b"\x58\x5a"), (b"\x00", b"\x04"))),
}


def rules_for(sku: str) -> Rules:
    return RULES.get(sku, GENERIC)


def apply_rules(rules: Rules, params: bytes) -> bytes:
    if rules.header is not None:
        marker, length = rules.header
        if params[:1] == bytes([marker]) and len(params) > length:
            params = params[length:]
    for remove, add in rules.prefixes:
        if params.startswith(remove):
            return add + params[len(remove):]
    return params


def _finish(line: list[int]) -> bytes:
    x = 0
    for b in line:
        x ^= b
    return bytes(line + [0] * (19 - len(line)) + [x])


def encode(sku: str, scence_param: str, code: int) -> list[bytes]:
    """The 20-byte lines that play a scene, last one the `33 05 04` activation."""
    if not isinstance(code, int) or not 0 < code <= 0xFFFF:
        raise ValueError("scene code out of range")
    try:
        raw = base64.b64decode(scence_param or "", validate=True)
    except (binascii.Error, ValueError, TypeError) as err:
        raise ValueError("scene parameters are not base64") from err
    if len(raw) > MAX_PARAM_BYTES:
        raise ValueError("scene parameters too large")
    # Built-in scenes have no parameters, only a code; govee2mqtt sends them framed the same way.
    rules = rules_for(sku)
    params = apply_rules(rules, raw)

    data = [rules.line_prefix, 0x00, 0x01, 0x00]
    lines = 0
    last_marker = 1
    for b in params:
        if len(data) % 19 == 0:
            lines += 1
            data.append(rules.line_prefix)
            last_marker = len(data)
            data.append(lines)
        data.append(b)
    if lines + 1 > MAX_LINES:
        raise ValueError("scene too long")
    data[last_marker] = 0xFF
    data[3] = lines + 1
    out = [_finish(data[i:i + 19]) for i in range(0, len(data), 19)]
    out.append(_finish([0x33, 0x05, 0x04, code & 0xFF, code >> 8]))
    return out


def pt_real_payload(lines: list[bytes]) -> list[str]:
    return [base64.b64encode(line).decode() for line in lines]


# Govee's public scene library, the one the Govee Home app reads. Unofficial: it wants the app's
# headers and may change; scenes simply disappear if it does.
CATALOG_URL = "https://app2.govee.com/appsku/v1/light-effect-libraries"
CATALOG_HEADERS = {
    "AppVersion": "6.5.02",
    "User-Agent": "GoveeHome/6.5.02 (com.ihoment.GoVeeSensor; build:2; iOS 16.5.0) Alamofire/5.6.4",
}
MAX_CATALOG_BYTES = 2_000_000
MAX_NAME = 64


def parse_catalog(obj: object, sku: str) -> dict[str, tuple[str, int, int]]:
    """{scene name: (scenceParam, sceneCode, sceneType)} for every scene that encodes cleanly; first name wins."""
    if not isinstance(obj, dict) or obj.get("status") != 200:
        raise ValueError("catalogue unavailable")
    data = obj.get("data")
    categories = data.get("categories") if isinstance(data, dict) else None
    if not isinstance(categories, list):
        raise ValueError("catalogue has no categories")
    out: dict[str, tuple[str, int, int]] = {}
    for category in categories:
        if not isinstance(category, dict) or not isinstance(category.get("scenes"), list):
            continue
        for scene in category["scenes"]:
            if not isinstance(scene, dict):
                continue
            name = scene.get("sceneName")
            if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
                continue
            name = " ".join(name.split())
            if name in out:
                continue
            for effect in scene.get("lightEffects") or []:
                if not isinstance(effect, dict):
                    continue
                param, code = effect.get("scenceParam") or "", effect.get("sceneCode")
                if not isinstance(param, str) or type(code) is not int:
                    continue
                try:
                    encode(sku, param, code)
                except ValueError:
                    continue
                kind = effect.get("sceneType")
                out[name] = (param, code, kind if type(kind) is int else -1)
                break
    return out


def playable(library: dict[str, tuple[str, int, int]], allowed: frozenset[int] | None) -> dict[str, tuple[str, int]]:
    """The scenes a model can play over the LAN: (scenceParam, sceneCode) by name."""
    return {name: (p, c) for name, (p, c, kind) in library.items() if allowed is None or kind in allowed}
