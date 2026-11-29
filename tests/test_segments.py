import asyncio

from core.lamp import Lamp, LampState, Timing, kelvin_to_rgb
from fake_lamp import FakeLamp

FAST = Timing(gap=0.005, verify_first=0.03, verify_second=0.06, poll_interval=0.1, quiet_after_command=0.05,
              reply_timeout=0.02, stale_window=0.01, misses_unavailable=3, sync_retry=0.03, fps=50)
AMBER = (255, 140, 0)


def make(fake: FakeLamp, sku: str = "H6022") -> Lamp:
    lamp = Lamp("10.0.0.5", "00:11:22:33:44:55:66:77", sku, fake.send, FAST)
    fake.lamp = lamp
    return lamp


def run(coro):
    return asyncio.run(coro)


def test_only_streaming_models_get_segments():
    assert len(make(FakeLamp(), "H6022").segments) == 15
    assert len(make(FakeLamp(), "H61E5").segments) == 12
    assert len(make(FakeLamp(), "H60B0").segments) == 8  # side ring and ripple; the downlight is separate
    assert make(FakeLamp(), "H9999").segments == []


def test_painting_one_segment_streams_a_full_frame_and_keeps_the_rest():
    async def go():
        fake = FakeLamp(on=True, brightness=40, rgb=AMBER)
        lamp = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        lamp.set_segment(0, ((0, 0, 255), 255))
        await asyncio.sleep(0.2)
        lamp.set_segment(14, None)
        await asyncio.sleep(0.2)
        await lamp.stop()
        return fake, lamp

    fake, lamp = run(go())
    assert fake.commands().count("arm") == 1  # armed once; re-arming while streaming blacks strips out
    last = fake.frames[-1]
    assert len(last) == 15
    assert last[0] == (0, 0, 255) and last[14] == (0, 0, 0) and last[7] == AMBER
    assert lamp.streaming and lamp.state.on


def test_painting_an_off_lamp_switches_it_on_first():
    async def go():
        fake = FakeLamp(on=False, brightness=30, rgb=AMBER)
        lamp = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        lamp.set_segment(3, ((255, 0, 0), 128))
        await asyncio.sleep(0.2)
        await lamp.stop()
        return fake

    fake = run(go())
    assert fake.commands()[:2] == ["brightness", "arm"]
    assert fake.on and fake.frames[-1][3] == (128, 0, 0)


def test_a_main_light_command_repaints_the_whole_lamp():
    async def go():
        fake = FakeLamp(on=True, brightness=40, rgb=AMBER)
        lamp = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        lamp.set_segment(0, ((0, 0, 255), 255))
        await asyncio.sleep(0.2)
        lamp.turn_on(rgb=(255, 0, 0))
        await asyncio.sleep(0.2)
        await lamp.stop()
        return fake, lamp

    fake, lamp = run(go())
    assert not any(lamp.segments) and not lamp.streaming
    assert not fake.streaming and fake.rgb == (255, 0, 0)


def test_unpainted_segments_show_a_white_as_rgb():
    lamp = make(FakeLamp())
    lamp.state = LampState(True, 50, None, 2700)
    r, g, b = lamp.fill_colour()
    assert r == 255 and 150 < g < 190 and 60 < b < 110
    assert kelvin_to_rgb(6500)[2] > 240
