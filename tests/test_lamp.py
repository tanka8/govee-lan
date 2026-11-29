import asyncio

from core.lamp import Lamp, LampState, Timing, matches
from fake_lamp import FakeLamp

FAST = Timing(
    gap=0.005,
    verify_first=0.03,
    verify_second=0.06,
    poll_interval=0.1,
    quiet_after_command=0.05,
    reply_timeout=0.02,
    stale_window=0.01,
    misses_unavailable=3,
    sync_retry=0.03,
)


def make(fake: FakeLamp, sku: str = "H6022") -> tuple[Lamp, list[LampState | None]]:
    lamp = Lamp("10.0.0.5", "00:11:22:33:44:55:66:77", sku, fake.send, FAST)
    fake.lamp = lamp
    seen: list[LampState | None] = []
    lamp.add_listener(lambda: seen.append(lamp.state))
    return lamp, seen


async def settle(lamp: Lamp, seconds: float = 0.3) -> None:
    await asyncio.sleep(seconds)


def run(coro):
    return asyncio.run(coro)


def test_initial_poll_adopts_the_lamp_state():
    async def go():
        fake = FakeLamp(on=True, brightness=40, kelvin=3000)
        lamp, _ = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        await lamp.stop()
        return lamp

    lamp = run(go())
    assert lamp.available
    assert lamp.state == LampState(True, 40, None, 3000)


def test_a_command_changes_ha_state_once_and_converges():
    async def go():
        fake = FakeLamp(on=False, brightness=50, rgb=(255, 0, 0), kelvin_floor=2702)
        lamp, seen = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        seen.clear()
        lamp.turn_on(brightness=20, kelvin=2700)
        await settle(lamp)
        await lamp.stop()
        return fake, lamp, seen

    fake, lamp, seen = run(go())
    assert seen == [LampState(True, 20, None, 2700)]  # one change, straight to the target
    assert fake.commands() == ["colorwc", "brightness"]  # colour first switches it on in the new look; no resend
    assert fake.on and fake.brightness == 20 and fake.kelvin == 2702


def test_a_lost_packet_is_resent_without_ha_seeing_a_bounce():
    async def go():
        fake = FakeLamp(on=True, brightness=50, rgb=(255, 255, 255))
        lamp, seen = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        seen.clear()
        fake.drop = ["colorwc"]
        lamp.turn_on(rgb=(255, 140, 0))
        await settle(lamp)
        await lamp.stop()
        return fake, seen

    fake, seen = run(go())
    assert seen == [LampState(True, 50, (255, 140, 0), None)]
    assert fake.rgb == (255, 140, 0)
    assert fake.commands() == ["colorwc", "colorwc"]  # only the wrong attribute is resent


def test_repeating_a_command_resends_even_if_we_think_it_is_already_so():
    async def go():
        fake = FakeLamp(on=True, brightness=50, rgb=(255, 140, 0))
        lamp, _ = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        fake.rgb = (255, 0, 0)  # changed elsewhere since the last poll
        lamp.turn_on(rgb=(255, 140, 0))  # what HA already shows
        await asyncio.sleep(0.02)  # well before verification would notice
        early = list(fake.commands())
        await settle(lamp)
        await lamp.stop()
        return fake, early

    fake, early = run(go())
    assert "colorwc" in early
    assert fake.rgb == (255, 140, 0)


def test_no_colour_is_imposed_before_the_first_reply():
    async def go():
        fake = FakeLamp(on=False, brightness=50, rgb=(255, 0, 0))
        fake.silent = True
        lamp, _ = make(fake)
        lamp.start()
        lamp.turn_on(brightness=30)
        await settle(lamp, 0.1)
        await lamp.stop()
        return fake

    fake = run(go())
    assert "colorwc" not in fake.commands()
    assert fake.rgb == (255, 0, 0)


def test_a_lost_first_query_is_retried_quickly():
    async def go():
        fake = FakeLamp(on=True, brightness=30, rgb=(1, 2, 3))
        fake.drop = ["devStatus"]
        lamp, _ = make(fake)
        lamp.timing = Timing(**{**FAST.__dict__, "poll_interval": 10.0})
        lamp.start()
        await settle(lamp, 0.15)
        await lamp.stop()
        return lamp

    lamp = run(go())
    assert lamp.available and lamp.state == LampState(True, 30, (1, 2, 3), None)


def test_status_with_a_malformed_colour_is_ignored():
    assert LampState.from_status({"onOff": 1, "brightness": 5, "color": [1, 2, 3]}) is None
    assert LampState.from_status({"onOff": "x"}) is None
    assert LampState.from_status({"onOff": 1, "brightness": 5, "color": {"r": 1, "g": 2, "b": 3}, "colorTemInKelvin": 0}) == LampState(True, 5, (1, 2, 3), None)


def test_turn_off_sends_one_packet():
    async def go():
        fake = FakeLamp(on=True, brightness=25, rgb=(255, 140, 0))
        lamp, seen = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        seen.clear()
        lamp.turn_off()
        await settle(lamp)
        await lamp.stop()
        return fake, seen

    fake, seen = run(go())
    assert fake.commands() == ["turn"] and not fake.on
    assert [s.on for s in seen] == [False]


def test_bare_turn_on_uses_turn_not_brightness():
    async def go():
        fake = FakeLamp(on=False, brightness=25, rgb=(255, 140, 0))
        lamp, _ = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        lamp.turn_on()
        await settle(lamp)
        await lamp.stop()
        return fake

    fake = run(go())
    assert fake.commands() == ["turn"] and fake.on


def test_rapid_commands_send_only_what_is_still_needed():
    async def go():
        fake = FakeLamp(on=True, brightness=50, rgb=(255, 255, 255))
        lamp, _ = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        for level in (10, 20, 30, 40, 60):
            lamp.turn_on(brightness=level)
        await settle(lamp)
        await lamp.stop()
        return fake

    fake = run(go())
    assert fake.brightness == 60
    assert fake.commands().count("brightness") <= 2


def test_an_outside_change_is_adopted_on_the_next_poll():
    async def go():
        fake = FakeLamp(on=True, brightness=25, rgb=(255, 140, 0))
        lamp, seen = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        seen.clear()
        fake.on = False  # the Govee app, a button or the lamp's own schedule
        await settle(lamp, 0.25)
        await lamp.stop()
        return lamp, seen

    lamp, seen = run(go())
    assert lamp.state.on is False
    assert len(seen) == 1


def test_unavailable_after_missed_polls_and_back_when_it_answers():
    async def go():
        fake = FakeLamp(on=True)
        lamp, _ = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        fake.silent = True
        await settle(lamp, 0.45)
        gone = lamp.available
        fake.silent = False
        await settle(lamp, 0.2)
        back = lamp.available
        await lamp.stop()
        return gone, back

    gone, back = run(go())
    assert gone is False and back is True


def test_tolerances():
    want = LampState(True, 20, None, 2700)
    assert matches(want, LampState(True, 21, None, 2702))
    assert not matches(want, LampState(True, 25, None, 2700))
    assert not matches(want, LampState(True, 20, (255, 167, 88), None))
    assert matches(LampState(False, 20, None, 2700), LampState(False, 80, (1, 2, 3), None))


def test_kelvin_is_clamped_to_the_model_range():
    async def go():
        fake = FakeLamp(on=True)
        lamp, _ = make(fake)
        lamp.start()
        await settle(lamp, 0.05)
        lamp.turn_on(kelvin=2000)
        await settle(lamp)
        await lamp.stop()
        return lamp

    assert run(go()).state.kelvin == 2700
