import asyncio

from core import fades
from core.lamp import Lamp, LampState, Timing
from core.models import MODELS, Model
from fake_lamp import FakeLamp

STREAMING = MODELS["H6022"]
NO_STREAM = Model("plain light")
AMBER = (255, 140, 0)


def test_choose_defaults_use_the_lamps_own_fades():
    on = LampState(True, 25, AMBER, None)
    white = LampState(True, 70, None, 2700)
    off = LampState(False, 25, AMBER, None)
    red = LampState(True, 25, (255, 30, 0), None)
    assert fades.choose(on, off, None, STREAMING).kind == fades.INSTANT
    assert fades.choose(None, off, 10, STREAMING).kind == fades.INSTANT  # state unknown
    assert fades.choose(on, off, 10, STREAMING).kind == fades.STEPS_OFF
    assert fades.choose(on, off, 2, STREAMING).kind == fades.STEPS_OFF  # 1% then off, as the lounge script did
    assert fades.choose(on, red, 10, STREAMING).kind == fades.INSTANT  # colour change: the lamp crossfades
    assert fades.choose(on, LampState(True, 10, AMBER, None), 10, STREAMING).kind == fades.STEPS
    assert fades.choose(on, LampState(True, 10, AMBER, None), 2, STREAMING).kind == fades.INSTANT
    assert fades.choose(white, LampState(True, 20, None, 2700), 10, STREAMING).kind == fades.STEPS
    assert fades.choose(white, on, 10, STREAMING).kind == fades.STEPS  # white -> colour: crossfade, then steps
    assert fades.choose(off, on, 2, STREAMING).kind == fades.INSTANT  # short fade-in: the lamp's own
    assert fades.choose(off, on, 30, STREAMING).kind == fades.STEPS_ON
    assert fades.choose(on, off, 10, NO_STREAM).kind == fades.STEPS_OFF


def test_choose_with_streaming_allowed():
    on = LampState(True, 25, AMBER, None)
    assert fades.choose(on, LampState(False, 25, AMBER, None), 10, STREAMING, allow_stream=True).kind == fades.STREAM_OFF
    assert fades.choose(on, LampState(True, 25, (255, 30, 0), None), 10, STREAMING, allow_stream=True).kind == fades.STREAM_COLOUR
    assert fades.choose(on, LampState(True, 25, (255, 30, 0), None), 10, NO_STREAM, allow_stream=True).kind == fades.INSTANT


def test_stream_plan_holds_the_higher_brightness():
    on = LampState(True, 70, AMBER, None)
    plan = fades.choose(on, LampState(True, 25, AMBER, None), 10, STREAMING, allow_stream=True)
    assert plan.hold == 70
    plan = fades.choose(LampState(True, 25, AMBER, None), on, 10, STREAMING, allow_stream=True)
    assert plan.hold == 70


def test_frame_colour_endpoints():
    start, end = LampState(True, 70, AMBER, None), LampState(True, 35, (255, 30, 0), None)
    plan = fades.choose(start, end, 10, STREAMING, allow_stream=True)
    assert [round(v) for v in fades.frame_colour(plan, 0)] == list(AMBER)
    assert [round(v) for v in fades.frame_colour(plan, 1)] == [round(v * 35 / 70) for v in (255, 30, 0)]
    off = fades.choose(start, LampState(False, 70, AMBER, None), 10, STREAMING, allow_stream=True)
    assert fades.frame_colour(off, 1) == (0.0, 0.0, 0.0)


def test_dimming_spends_more_time_at_the_dim_end():
    # Halfway through a fade from 100 to 0, a gamma-shaped fade is below the linear midpoint.
    assert fades.brightness_at(100, 0, 0.5) < 50
    assert fades.brightness_at(100, 0, 0) == 100 and fades.brightness_at(100, 0, 1) == 0
    values = [fades.brightness_at(100, 10, i / 20) for i in range(21)]
    assert all(a >= b for a, b in zip(values, values[1:]))


def test_white_steps():
    plan = fades.choose(LampState(True, 70, None, 2700), LampState(True, 20, None, 2700), 30, STREAMING)
    steps = fades.white_steps(plan)
    assert steps[-1] == (30, 20)
    assert all(b - a >= fades.MIN_STEP - 1e-9 for (a, _), (b, _) in zip(steps, steps[1:]))
    assert all(x[1] > y[1] for x, y in zip(steps, steps[1:]))
    off = fades.choose(LampState(True, 20, None, 2700), LampState(False, 20, None, 2700), 10, STREAMING)
    assert fades.white_steps(off)[-1][1] == 1


FAST = Timing(gap=0.005, verify_first=0.03, verify_second=0.06, poll_interval=0.1, quiet_after_command=0.05,
              reply_timeout=0.02, stale_window=0.01, misses_unavailable=3, sync_retry=0.03, fps=50)


def make(fake: FakeLamp, stream: bool = True) -> tuple[Lamp, list]:
    lamp = Lamp("10.0.0.5", "00:11:22:33:44:55:66:77", "H6022", fake.send, FAST)
    lamp.stream_fades = stream
    fake.lamp = lamp
    seen: list = []
    lamp.add_listener(lambda: seen.append(lamp.state))
    return lamp, seen


def test_colour_fade_to_off_streams_to_black_then_switches_off():
    async def go():
        fake = FakeLamp(on=True, brightness=25, rgb=AMBER)
        lamp, seen = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        seen.clear()
        lamp.turn_off(transition=0.3)
        await asyncio.sleep(0.6)
        await lamp.stop()
        return fake, lamp, seen

    fake, lamp, seen = run(go())
    assert [s.on for s in seen] == [False]  # HA shows the target once, at the start
    assert fake.commands() == ["arm", "turn"]
    assert fake.frames[0][0] == AMBER and fake.frames[-1][0] == (0, 0, 0)
    assert len(fake.frames[0]) == 15  # every slot of the model
    assert not fake.on and not lamp.streaming


def test_same_brightness_crossfade_hands_over_with_a_colour_command():
    async def go():
        fake = FakeLamp(on=True, brightness=25, rgb=AMBER)
        lamp, _ = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        lamp.turn_on(rgb=(255, 30, 0), transition=0.2)
        await asyncio.sleep(0.5)
        await lamp.stop()
        return fake, lamp

    fake, lamp = run(go())
    assert fake.commands() == ["arm", "colorwc"]
    assert fake.frames[-1][0] == (255, 30, 0)
    assert fake.rgb == (255, 30, 0) and not fake.streaming and not lamp.streaming


def test_a_dim_ends_back_in_normal_mode_at_the_target_brightness():
    async def go():
        fake = FakeLamp(on=True, brightness=70, rgb=AMBER)
        lamp, _ = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        lamp.turn_on(brightness=35, transition=0.2)
        await asyncio.sleep(0.8)
        await lamp.stop()
        return fake, lamp

    fake, lamp = run(go())
    assert fake.commands() == ["arm", "brightness", "colorwc"]
    dimmed = tuple(round(v * 35 / 70) for v in AMBER)
    assert dimmed in [f[0] for f in fake.frames]  # the fade reached half strength at the held setting
    assert fake.frames[-1][0] == AMBER  # then full strength once the setting moved to 35
    assert not fake.streaming and not lamp.streaming
    assert fake.brightness == 35 and fake.rgb == AMBER


def test_a_brighter_fade_starts_without_changing_the_look():
    async def go():
        fake = FakeLamp(on=True, brightness=20, rgb=AMBER)
        lamp, _ = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        lamp.turn_on(brightness=40, transition=0.2)
        await asyncio.sleep(0.8)
        await lamp.stop()
        return fake

    fake = run(go())
    assert fake.frames[0][0] == AMBER  # first frame at the current setting matches the current look
    assert fake.frames[1][0] == tuple(round(v * 20 / 40) for v in AMBER)  # then rebased to 40
    assert fake.commands() == ["arm", "brightness", "colorwc"]
    assert fake.brightness == 40 and fake.rgb == AMBER and not fake.streaming


def test_a_new_command_stops_a_fade():
    async def go():
        fake = FakeLamp(on=True, brightness=25, rgb=AMBER)
        lamp, _ = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        lamp.turn_off(transition=2.0)
        await asyncio.sleep(0.1)
        lamp.turn_on(rgb=(0, 0, 255))
        frames_then = len(fake.frames)
        await asyncio.sleep(0.4)
        await lamp.stop()
        return fake, frames_then

    fake, frames_then = run(go())
    assert len(fake.frames) == frames_then  # no frames after the new command
    assert fake.on and fake.rgb == (0, 0, 255) and not fake.streaming


def test_white_fade_steps_brightness_on_the_white_leds():
    async def go():
        fake = FakeLamp(on=True, brightness=10, kelvin=2700)
        lamp, _ = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        old = fades.MIN_STEP, fades.LONG
        fades.MIN_STEP, fades.LONG = 0.01, 0.05  # so a 0.15 s fade counts as long and still steps
        try:
            lamp.turn_on(brightness=4, transition=0.15)
            await asyncio.sleep(0.4)
        finally:
            fades.MIN_STEP, fades.LONG = old
        await lamp.stop()
        return fake

    fake = run(go())
    assert "arm" not in fake.commands()
    assert fake.commands().count("brightness") >= 2
    assert fake.brightness == 4 and fake.kelvin == 2700


def test_an_outside_change_after_a_fade_is_adopted():
    async def go():
        fake = FakeLamp(on=True, brightness=70, rgb=AMBER)
        lamp, seen = make(fake)
        lamp.start()
        await asyncio.sleep(0.05)
        lamp.turn_on(brightness=35, transition=0.1)
        await asyncio.sleep(0.8)  # the fade and its verification are done
        fake.on = False  # someone switched it off at the lamp
        await asyncio.sleep(0.3)
        await lamp.stop()
        return lamp

    lamp = run(go())
    assert lamp.state.on is False and not lamp.streaming


def run(coro):
    return asyncio.run(coro)


def test_default_fade_to_off_steps_down_then_switches_off_without_streaming():
    async def go():
        fake = FakeLamp(on=True, brightness=25, rgb=AMBER)
        lamp, seen = make(fake, stream=False)
        lamp.start()
        await asyncio.sleep(0.05)
        seen.clear()
        old = fades.MIN_STEP
        fades.MIN_STEP = 0.02
        try:
            lamp.turn_off(transition=0.2)
            await asyncio.sleep(1.6)
        finally:
            fades.MIN_STEP = old
        await lamp.stop()
        return fake, seen

    fake, seen = run(go())
    cmds = fake.commands()
    assert "arm" not in cmds and cmds[-1] == "turn" and cmds.count("brightness") >= 3
    assert [s.on for s in seen] == [False]
    assert not fake.on and fake.brightness == 1
