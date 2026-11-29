import asyncio
import json

import pytest

from core.cloud import AuthError, Cloud, CloudError
from core.lamp import Lamp, Timing
from fake_lamp import FakeLamp

FAST = Timing(gap=0.005, verify_first=0.03, verify_second=0.06, poll_interval=0.1, quiet_after_command=0.05,
              reply_timeout=0.02, stale_window=0.01, misses_unavailable=3, sync_retry=0.03, fps=50)


def run(coro):
    return asyncio.run(coro)


def make(fake):
    lamp = Lamp("10.0.0.5", "00:11:22:33:44:55:66:77", "H61E5", fake.send, FAST)
    fake.lamp = lamp
    lamp.set_scenes({"Forest": ("AQI=", 212)})
    return lamp


def test_a_scene_plays_over_ptreal_and_survives_a_brightness_change():
    async def go():
        fake = FakeLamp(on=True, brightness=40, rgb=(255, 140, 0))
        lamp = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        lamp.play_scene("Forest")
        await asyncio.sleep(0.05)
        fake.rgb = (10, 200, 30)  # the scene changes what devStatus reports
        await asyncio.sleep(0.25)  # verification must not "correct" the colour
        during = list(fake.commands())
        lamp.turn_on(brightness=20)
        await asyncio.sleep(0.25)
        after_brightness = list(fake.commands())
        effect_after_brightness = lamp.effect
        lamp.turn_on(rgb=(255, 0, 0))
        await asyncio.sleep(0.25)
        await lamp.stop()
        return fake, lamp, during, after_brightness, effect_after_brightness

    fake, lamp, during, after_brightness, effect_after_brightness = run(go())
    assert during == ["ptReal"]
    assert after_brightness == ["ptReal", "brightness"] and effect_after_brightness == "Forest"
    assert lamp.effect is None and fake.rgb == (255, 0, 0)
    pt = next(d for c, d in fake.sent if c == "ptReal")
    assert len(pt["command"]) == 2  # one a3 line plus the 33 05 04 activation


def test_unknown_scene_is_refused():
    lamp = make(FakeLamp())
    with pytest.raises(ValueError):
        lamp.play_scene("Nope")


class FakeResp:
    def __init__(self, status, body):
        self.status = status
        self._body = json.dumps(body).encode() if not isinstance(body, bytes) else body
        self.content = self

    async def iter_chunked(self, n):
        for i in range(0, len(self._body), 7):  # small chunks: the reader must join them
            yield self._body[i:i + 7]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeSession:
    def __init__(self, replies):
        self.replies = replies
        self.calls = []

    def request(self, method, url, json=None, headers=None):
        self.calls.append((method, url, json, headers))
        return FakeResp(*self.replies.pop(0))


def test_cloud_toggles_state_and_control():
    devices = {"code": 200, "data": [
        {"sku": "H60B0", "device": "00:11:22:33:44:55:66:77", "capabilities": [
            {"type": "devices.capabilities.toggle", "instance": "sideLightToggle"},
            {"type": "devices.capabilities.toggle", "instance": "dreamViewToggle"},  # not exposed
            {"type": "devices.capabilities.on_off", "instance": "powerSwitch"},
        ]},
        {"sku": "H6022", "device": "00:11:22:33:44:55:66:88", "capabilities": []},
    ]}
    state = {"code": 200, "payload": {"capabilities": [
        {"type": "devices.capabilities.toggle", "instance": "sideLightToggle", "state": {"value": 1}},
        {"type": "devices.capabilities.toggle", "instance": "dreamViewToggle", "state": {"value": 0}},
    ]}}
    session = FakeSession([(200, devices), (200, state), (200, {"code": 200})])
    cloud = Cloud(session, "k" * 32)

    async def go():
        t = await cloud.toggles()
        s = await cloud.state("H60B0", "00:11:22:33:44:55:66:77")
        await cloud.set_toggle("H60B0", "00:11:22:33:44:55:66:77", "sideLightToggle", False)
        return t, s

    t, s = run(go())
    assert t == {"00:11:22:33:44:55:66:77": ("H60B0", ["sideLightToggle"])}
    assert s == {"sideLightToggle": True}
    method, url, body, headers = session.calls[-1]
    assert method == "POST" and url.endswith("/device/control")
    assert body["payload"]["capability"] == {"type": "devices.capabilities.toggle", "instance": "sideLightToggle", "value": 0}
    assert headers["Govee-API-Key"] == "k" * 32
    assert all(c[1].startswith("https://openapi.api.govee.com/") for c in session.calls)


def test_cloud_errors():
    async def go(replies, coro_factory):
        cloud = Cloud(FakeSession(replies), "k" * 32)
        return await coro_factory(cloud)

    with pytest.raises(AuthError):
        run(go([(401, {"code": 401})], lambda c: c.toggles()))
    with pytest.raises(CloudError):
        run(go([(200, {"code": 429, "msg": "too many"})], lambda c: c.toggles()))
    with pytest.raises(CloudError):
        run(go([(200, b"not json")], lambda c: c.toggles()))
    with pytest.raises(ValueError):
        run(go([], lambda c: c._request("POST", "device/delete", {})))
    with pytest.raises(ValueError):
        run(go([], lambda c: c.set_toggle("H60B0", "x", "powerSwitch", True)))


def test_read_capped_joins_chunks_and_enforces_the_limit():
    from core.cloud import read_capped

    assert run(read_capped(FakeResp(200, b"x" * 50), 100)) == b"x" * 50
    with pytest.raises(ValueError):
        run(read_capped(FakeResp(200, b"x" * 101), 100))
