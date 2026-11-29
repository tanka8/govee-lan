"""One Govee lamp: the state Home Assistant shows, and the work of making the lamp match it.

The lamp object owns the *intended* state. A command changes it at once and notifies
listeners once; a sender task then converges the lamp to it, one paced packet at a time,
and a private verification reads devStatus back. HA never sees intermediate or stale reads.
Idle polling adopts changes made elsewhere (the Govee app, a button, the lamp's own
schedule). No Home Assistant imports.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, replace
from typing import Any

from . import fades, protocol
from . import scenes as scene_codec
from .models import Model, clamp_kelvin, model_for

_LOGGER = logging.getLogger(__name__)

RGB = tuple[int, int, int]
Colour = tuple[str, Any]  # ("rgb", (r, g, b)) or ("kelvin", k)
TaskFactory = Callable[[Coroutine[Any, Any, None], str], asyncio.Task]


@dataclass(frozen=True)
class LampState:
    on: bool
    brightness: int  # 1-100
    rgb: RGB | None = None  # set in colour mode
    kelvin: int | None = None  # set in white mode

    @property
    def colour(self) -> Colour | None:
        if self.kelvin:
            return ("kelvin", self.kelvin)
        if self.rgb is not None:
            return ("rgb", self.rgb)
        return None

    @classmethod
    def from_status(cls, data: dict) -> LampState | None:
        """Parse a devStatus reply; None if it is not one."""
        c = data.get("color") or {}
        if not isinstance(c, dict):
            return None
        try:
            on = int(data["onOff"]) == 1
            level = max(1, min(100, int(data.get("brightness", 1))))
            k = int(data.get("colorTemInKelvin") or 0)
            rgb = tuple(max(0, min(255, int(c.get(ch, 0)))) for ch in ("r", "g", "b"))
        except (KeyError, TypeError, ValueError):
            return None
        if k > 0:
            return cls(on, level, None, k)
        return cls(on, level, rgb, None)  # type: ignore[arg-type]


def _scaled(rgb: tuple[float, float, float], k: float) -> tuple[float, float, float]:
    return (min(255.0, rgb[0] * k), min(255.0, rgb[1] * k), min(255.0, rgb[2] * k))


def kelvin_to_rgb(kelvin: int) -> RGB:
    """Approximate RGB for a colour temperature (Tanner Helland's fit), for unpainted segments."""
    t = max(1000, min(40000, kelvin)) / 100
    if t <= 66:
        r = 255.0
        g = 99.4708025861 * math.log(t) - 161.1195681661
        b = 0.0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307
    else:
        r = 329.698727446 * (t - 60) ** -0.1332047592
        g = 288.1221695283 * (t - 60) ** -0.0755148492
        b = 255.0
    return tuple(max(0, min(255, round(v))) for v in (r, g, b))  # type: ignore[return-value]


KELVIN_TOLERANCE = 60  # lamps read back e.g. 2702 for 2700
RGB_TOLERANCE = 2
BRIGHTNESS_TOLERANCE = 1


def matches(want: LampState, got: LampState, colour: bool = True) -> bool:
    """Does the lamp's report match what we want? `colour=False` while a scene plays."""
    if want.on != got.on:
        return False
    if not want.on:
        return True  # an off lamp reports its stored look; nothing else to compare
    if abs(want.brightness - got.brightness) > BRIGHTNESS_TOLERANCE:
        return False
    if not colour:
        return True
    if want.kelvin:
        return got.kelvin is not None and abs(want.kelvin - got.kelvin) <= KELVIN_TOLERANCE
    if want.rgb is not None:
        return got.kelvin is None and got.rgb is not None and all(
            abs(a - b) <= RGB_TOLERANCE for a, b in zip(want.rgb, got.rgb)
        )
    return True


@dataclass
class Timing:
    gap: float = 0.25  # between packets to one lamp (back-to-back packets get dropped)
    verify_first: float = 1.5
    verify_second: float = 4.0
    poll_interval: float = 30.0
    quiet_after_command: float = 3.0  # no idle poll this soon after a command
    reply_timeout: float = 2.0
    stale_window: float = 1.0  # after a timeout, a late reply in this window is discarded
    misses_unavailable: int = 3
    sync_retry: float = 2.0  # poll this often until the first reply, not every poll_interval
    fps: float = 12.0  # per-segment stream frames per second during a fade


@dataclass
class _Sent:
    """What the lamp was last told. None = unknown."""

    on: bool | None = None
    brightness: int | None = None
    colour: Colour | None = None


class Lamp:
    def __init__(
        self,
        ip: str,
        device_id: str,
        sku: str,
        send: Callable[[str, bytes], None],
        timing: Timing | None = None,
        create_task: TaskFactory | None = None,
    ) -> None:
        self.ip = ip
        self.device_id = device_id
        self.sku = sku
        self.model: Model = model_for(sku)
        self.timing = timing or Timing()
        self.info: dict = {}  # last scan reply (firmware versions)
        self.state: LampState | None = None  # intended; what HA shows
        self.reported: LampState | None = None  # last devStatus
        self.available = False
        self._send_raw = send
        self._create_task = create_task or (lambda coro, name: asyncio.get_running_loop().create_task(coro, name=name))
        self._listeners: list[Callable[[], None]] = []
        self._sent = _Sent()
        self._power_via_turn = False  # a bare turn_on: send `turn 1`, not brightness
        self._gen = 0
        self._resent = False
        self._wake = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._query_lock = asyncio.Lock()
        self._waiter: asyncio.Future | None = None
        self._stale_until = 0.0
        self._last_packet = 0.0
        self._last_command = float("-inf")
        self._misses = 0
        self._tasks: list[asyncio.Task] = []
        self._verify_task: asyncio.Task | None = None
        self._fade_task: asyncio.Task | None = None
        # In stream mode devStatus keeps reporting the look from before the stream. `_snapshot`
        # is that report (with our own brightness commands applied); a poll that differs from it
        # means someone else changed the lamp, which also ends stream mode.
        self.streaming = False
        # Streamed fades are off by default: entering stream mode blinks black (tested 2026-11-29).
        self.stream_fades = False
        self.scenes: dict[str, tuple[str, int]] = {}  # name -> (scenceParam, sceneCode), from the library
        self.effect: str | None = None  # the scene playing; devStatus can't see it
        self._snapshot: LampState | None = None
        self._shown: LampState | None = None  # the look a stream is showing now, as rgb at its held brightness
        # Per-segment colours painted over the stream: (rgb, brightness 0-255) or None (shows the main look).
        self.segments: list[tuple[RGB, int] | None] = [None] * (self.model.slots or 0) if self.model.stream else []

    # ---- lifecycle ----

    def start(self) -> None:
        self._tasks = [
            self._create_task(self._sender(), f"govee_lan sender {self.ip}"),
            self._create_task(self._poller(), f"govee_lan poller {self.ip}"),
        ]

    async def stop(self) -> None:
        tasks = self._tasks + [t for t in (self._verify_task, self._fade_task) if t]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks = []
        self._verify_task = None

    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    # ---- commands ----

    def turn_on(
        self, brightness: int | None = None, rgb: RGB | None = None, kelvin: int | None = None, transition: float | None = None
    ) -> None:
        base = self.state or LampState(False, 100, None, None)  # before the first reply: no colour to impose
        new = replace(base, on=True)
        if brightness is not None:
            new = replace(new, brightness=max(1, min(100, int(brightness))))
        if kelvin is not None:
            new = replace(new, kelvin=clamp_kelvin(self.model, kelvin), rgb=None)
        elif rgb is not None:
            new = replace(new, rgb=tuple(max(0, min(255, int(v))) for v in rgb), kelvin=None)  # type: ignore[arg-type]
        self._power_via_turn = brightness is None and rgb is None and kelvin is None
        # Brightness (or just "on") while a scene plays keeps the scene: Govee scenes take brightness.
        keep_effect = self.effect is not None and rgb is None and kelvin is None
        self._apply(new, transition, keep_effect=keep_effect)

    def turn_off(self, transition: float | None = None) -> None:
        base = self.state or LampState(False, 100, None, None)
        self._apply(replace(base, on=False), transition)

    def _apply(self, new: LampState, transition: float | None, keep_effect: bool = False) -> None:
        current = (self._shown or self.state) if self.available else None
        plan = fades.choose(current, new, transition, self.model, allow_stream=self.stream_fades and not keep_effect)
        if plan.kind == fades.INSTANT:
            self._command(new, keep_effect=keep_effect)
            return
        keep_streaming = self.streaming and plan.kind in (fades.STREAM_COLOUR, fades.STREAM_OFF)
        self._begin(new, keep_streaming=keep_streaming, keep_effect=keep_effect)
        self._fade_task = self._create_task(self._run_fade(plan, self._gen), f"govee_lan fade {self.ip}")

    def set_scenes(self, library: dict[str, tuple[str, int]]) -> None:
        if library != self.scenes:
            self.scenes = library
            self._notify()

    def play_scene(self, name: str) -> None:
        """Play a scene from Govee's library over the LAN (`ptReal`)."""
        entry = self.scenes.get(name)
        if entry is None:
            raise ValueError(f"unknown scene {name!r}")
        lines = scene_codec.encode(self.sku, *entry)
        main = self.state or LampState(False, 100, None, None)
        self._begin(replace(main, on=True))
        self.effect = name
        self._notify()
        self._fade_task = self._create_task(self._play(lines, self._gen), f"govee_lan scene {self.ip}")

    async def _play(self, lines: list[bytes], gen: int) -> None:
        if self._sent.on is not True:
            await self._paced_send(protocol.turn(True))
            self._sent.on = True
        if gen != self._gen:
            return
        await self._paced_send(protocol.pt_real(scene_codec.pt_real_payload(lines)))
        self._sent.colour = None  # the scene sets the look; a later colour command must be sent
        self._start_verify()

    def _begin(self, new: LampState, keep_streaming: bool = False, keep_effect: bool = False) -> bool:
        """Start a new generation: stop what the last one was doing and show `new` in HA."""
        if not keep_effect:
            self.effect = None
        self._gen += 1
        self._resent = False
        self._last_command = time.monotonic()
        self._cancel_verify()
        if self._fade_task is not None and not self._fade_task.done():
            self._fade_task.cancel()
        self._fade_task = None
        if self.streaming and not keep_streaming:
            # The next normal command leaves stream mode. The lamp's stored colour is the one
            # from before the stream, so colour must be sent again.
            self._sent.colour = None
            self.streaming = False
            self._shown = None
        if any(self.segments):
            self.segments = [None] * len(self.segments)  # a main-light command repaints the whole lamp
        changed = new != self.state
        self.state = new
        if changed:
            self._notify()
        return changed

    def _command(self, new: LampState, keep_effect: bool = False) -> None:
        if not self._begin(new, keep_effect=keep_effect) and not keep_effect:
            # Asked again for what we think it already is: the lamp may have been changed since
            # the last poll, so send every attribute rather than the (empty) difference.
            self._sent = _Sent()
        self._wake.set()

    # ---- segments ----

    def fill_colour(self) -> RGB:
        """What an unpainted segment shows: the main colour, or the nearest RGB to its white."""
        s = self.state
        if s is not None and s.rgb is not None and not s.kelvin:
            return s.rgb
        return kelvin_to_rgb(s.kelvin if s is not None and s.kelvin else 2700)

    def set_segment(self, index: int, value: tuple[RGB, int] | None) -> None:
        """Paint one segment: (rgb, brightness 0-255), or None for dark. Uses stream mode."""
        if not self.segments or not 0 <= index < len(self.segments):
            return
        main = self.state or LampState(False, 100, None, None)
        segments = list(self.segments)
        segments[index] = value if value is not None else ((0, 0, 0), 0)
        self._begin(replace(main, on=True), keep_streaming=True)
        self.segments = segments
        self._notify()
        self._fade_task = self._create_task(self._paint(self._gen), f"govee_lan paint {self.ip}")

    def segment_frame(self) -> list[tuple[float, float, float]]:
        fill = self.fill_colour()
        out = []
        for seg in self.segments:
            if seg is None:
                out.append(tuple(float(v) for v in fill))
            else:
                rgb, level = seg
                out.append(tuple(v * level / 255 for v in rgb))
        return out  # type: ignore[return-value]

    async def _paint(self, gen: int) -> None:
        if self._sent.on is not True or self._sent.brightness != self.state.brightness:  # type: ignore[union-attr]
            await self._paced_send(protocol.brightness(self.state.brightness))  # type: ignore[union-attr]
            self._sent.on, self._sent.brightness = True, self.state.brightness  # type: ignore[union-attr]
        if not self.streaming:
            await self._paced_send(protocol.razer(protocol.ARM))
            self.streaming = True
            self._snapshot = replace(self.reported, on=True, brightness=self.state.brightness) if self.reported else None  # type: ignore[union-attr]
            await asyncio.sleep(self.timing.gap)
        frame = self.segment_frame()
        for i in range(2):
            if gen != self._gen:
                return
            self._send_frame(frame)
            await asyncio.sleep(0.05)

    # ---- fades ----

    def _send_frame(self, colours: list[tuple[float, float, float]]) -> None:
        try:
            self._send_raw(self.ip, protocol.razer(protocol.razer_frame(colours)))
        except (OSError, ConnectionError, ValueError) as err:
            _LOGGER.debug("Frame to %s failed: %s", self.ip, err)

    def _frame(self, rgb: tuple[float, float, float]) -> None:
        self._send_frame([rgb] * (self.model.slots or 1))

    async def _run_fade(self, plan: fades.Plan, gen: int) -> None:
        if plan.kind in (fades.STREAM_COLOUR, fades.STREAM_OFF):
            await self._stream(plan, gen)
        else:
            await self._steps(plan, gen)

    async def _stream(self, plan: fades.Plan, gen: int) -> None:
        loop = asyncio.get_running_loop()
        fps = self.timing.fps
        first = fades.frame_colour(plan, 0.0)  # relative to plan.hold
        lan = self._sent.brightness or plan.start.brightness  # the lamp's brightness setting now
        if not self.streaming:
            await self._paced_send(protocol.razer(protocol.ARM))  # once per stream session
            self.streaming = True
            self._snapshot = self.reported
        # The first frame goes straight after the arm packet: a gap showed as a moment of black.
        # It is scaled to the lamp's current brightness setting, so the look doesn't change.
        self._frame(_scaled(first, plan.hold / lan))
        if lan != plan.hold:
            await self._rebase(plan.hold, first, gen)
            if gen != self._gen:
                return
        await asyncio.sleep(0.04)
        self._frame(first)
        n = fades.frame_count(plan.duration, fps)
        t0 = loop.time()
        rgb = first
        for i in range(1, n + 1):
            await asyncio.sleep(max(0.0, t0 + i / fps - loop.time()))
            if gen != self._gen:
                return
            rgb = fades.frame_colour(plan, i / n)
            self._frame(rgb)
            self._shown = LampState(True, plan.hold, tuple(round(v) for v in rgb), None)  # type: ignore[arg-type]
        for _ in range(2):  # the final frame matters most; send it again in case one is lost
            await asyncio.sleep(0.05)
            if gen != self._gen:
                return
            self._frame(rgb)
        if plan.kind == fades.STREAM_OFF:
            await self._paced_send(protocol.turn(False))
            self._sent.on = False
            self._sent.colour = None  # the lamp keeps its pre-stream colour; resend on the next turn-on
            self._end_stream()
            self._start_verify()
            return
        end_rgb = plan.end.rgb or (255, 255, 255)
        if plan.end.brightness != plan.hold:
            # Move the lamp's brightness setting to the target and, in the same moment, show the
            # end colour at full strength, so the output stays where the last frame left it.
            await self._rebase(plan.end.brightness, end_rgb, gen)
            if gen != self._gen:
                return
            await asyncio.sleep(0.25)
        # Same colour and brightness as what is showing: a plain colour command hands over with
        # no visible change (tested), and puts the lamp back in normal mode.
        await self._paced_send(protocol.color(end_rgb))
        self._sent.colour = ("rgb", end_rgb)
        self._end_stream()
        self._start_verify()

    async def _rebase(self, level: int, frame: tuple[float, float, float], gen: int) -> None:
        """Change the lamp's brightness setting during a stream without changing its output:
        the brightness command and a frame scaled for the new setting go out back to back."""
        await self._paced_send(protocol.brightness(level))
        if gen != self._gen:
            return
        self._frame(frame)
        self._sent.on, self._sent.brightness = True, level
        if self._snapshot is not None:
            self._snapshot = replace(self._snapshot, brightness=level)
        await asyncio.sleep(0.04)
        if gen == self._gen:
            self._frame(frame)

    def _end_stream(self) -> None:
        self.streaming = False
        self._shown = None
        self._snapshot = None

    async def _steps(self, plan: fades.Plan, gen: int) -> None:
        loop = asyncio.get_running_loop()
        if plan.kind == fades.STEPS_ON:
            # On at 1% first, so the fade starts from the bottom rather than the stored brightness.
            await self._paced_send(protocol.brightness(1))
            self._sent.on, self._sent.brightness = True, 1
        colour = plan.end.colour if plan.kind != fades.STEPS_OFF and self.effect is None else None
        if colour is not None and self._sent.colour != colour:
            # The colour or white changes once, by the lamp's own crossfade; brightness then steps.
            await self._paced_send(protocol.kelvin(colour[1]) if colour[0] == "kelvin" else protocol.color(colour[1]))
            self._sent.on, self._sent.colour = True, colour
        if gen != self._gen:
            return
        t0 = loop.time()
        for at, level in fades.steps(plan):
            await asyncio.sleep(max(0.0, t0 + at - loop.time()))
            if gen != self._gen:
                return
            await self._paced_send(protocol.brightness(level))
            self._sent.on, self._sent.brightness = True, level
        if plan.kind == fades.STEPS_OFF:
            await asyncio.sleep(1.0)  # let the lamp's own fade reach 1% before the (instant) off
            if gen != self._gen:
                return
            await self._paced_send(protocol.turn(False))
            self._sent.on = False
        self._start_verify()

    # ---- sending ----

    def _next_packet(self) -> tuple[bytes, Callable[[], None]] | None:
        """The next packet that brings the lamp closer to the intended state, and how it changes _Sent."""
        want, s = self.state, self._sent
        if want is None:
            return None
        if not want.on:
            if s.on is False:
                return None
            return protocol.turn(False), lambda: setattr(s, "on", False)
        if s.on is not True:
            if self._power_via_turn and s.on is False:
                return protocol.turn(True), lambda: setattr(s, "on", True)
            colour = want.colour
            if colour is not None and s.colour != colour:
                # Colour first: a colour command switches the lamp on already in the new colour.
                # Brightness first showed the stored look (e.g. white) and then faded (tested).
                packet = protocol.kelvin(colour[1]) if colour[0] == "kelvin" else protocol.color(colour[1])

                def on_in_colour() -> None:
                    s.on, s.colour = True, colour
                return packet, on_in_colour

            # A brightness command switches the lamp on at the target level.
            def after() -> None:
                s.on, s.brightness = True, want.brightness
            return protocol.brightness(want.brightness), after
        if s.brightness != want.brightness:
            return protocol.brightness(want.brightness), lambda: setattr(s, "brightness", want.brightness)
        colour = want.colour
        if colour is not None and s.colour != colour and self.effect is None:  # a colour would end the scene
            packet = protocol.kelvin(colour[1]) if colour[0] == "kelvin" else protocol.color(colour[1])
            return packet, lambda: setattr(s, "colour", colour)
        return None

    async def _paced_send(self, payload: bytes) -> None:
        async with self._send_lock:
            loop = asyncio.get_running_loop()
            wait = self._last_packet + self.timing.gap - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                self._send_raw(self.ip, payload)
            except (OSError, ConnectionError, ValueError) as err:
                _LOGGER.debug("Send to %s failed: %s", self.ip, err)
            self._last_packet = loop.time()

    async def _sender(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            while (step := self._next_packet()) is not None:
                payload, after = step
                await self._paced_send(payload)
                after()
            self._start_verify()

    # ---- verification ----

    def _cancel_verify(self) -> None:
        if self._verify_task is not None and not self._verify_task.done():
            self._verify_task.cancel()
        self._verify_task = None

    def _start_verify(self) -> None:
        self._cancel_verify()
        self._verify_task = self._create_task(self._verify(self._gen), f"govee_lan verify {self.ip}")

    async def _verify(self, gen: int) -> None:
        t = self.timing
        await asyncio.sleep(t.verify_first)
        got = await self._query()
        if gen != self._gen or self.state is None:
            return
        if got is not None and matches(self.state, got, colour=self.effect is None):
            return
        await asyncio.sleep(max(0.0, t.verify_second - t.verify_first))
        got = await self._query()
        if gen != self._gen or self.state is None:
            return
        if got is not None and matches(self.state, got, colour=self.effect is None):
            return
        if not self._resent:
            _LOGGER.debug("%s did not reach %s (reported %s); resending", self.ip, self.state, got)
            self._resent = True
            # Resend only what the lamp has wrong; with no reply, everything.
            self._sent = _Sent(got.on, got.brightness, got.colour) if got is not None else _Sent()
            self._wake.set()
            return
        if got is not None:
            _LOGGER.warning("%s reports %s after a resend of %s; showing what the lamp reports", self.ip, got, self.state)
            self._adopt(got)

    # ---- status ----

    async def _query(self) -> LampState | None:
        """Send devStatus and wait for the reply. One query at a time per lamp."""
        async with self._query_lock:
            loop = asyncio.get_running_loop()
            self._waiter = loop.create_future()
            await self._paced_send(protocol.dev_status())
            try:
                got = await asyncio.wait_for(self._waiter, self.timing.reply_timeout)
            except asyncio.TimeoutError:
                got = None
                self._stale_until = time.monotonic() + self.timing.stale_window
            finally:
                self._waiter = None
        self._mark(got is not None)
        return got

    def _mark(self, answered: bool) -> None:
        was = self.available
        if answered:
            self._misses = 0
            self.available = True
        else:
            self._misses += 1
            if self._misses >= self.timing.misses_unavailable:
                self.available = False
        if was != self.available:
            self._notify()

    def handle_status(self, data: dict) -> None:
        got = LampState.from_status(data)
        if got is None or time.monotonic() < self._stale_until:
            return  # malformed, or probably the late answer to a query that already timed out
        self.reported = got
        if self._waiter is not None and not self._waiter.done():
            self._waiter.set_result(got)
        # A reply with no waiter (late, or unsolicited) is not trusted for state.

    def handle_scan(self, data: dict) -> None:
        keys = ("sku", "bleVersionHard", "bleVersionSoft", "wifiVersionHard", "wifiVersionSoft")
        self.info = {k: v for k, v in data.items() if k in keys and isinstance(v, str) and len(v) <= 32}
        device = data.get("device")
        if device and device != self.device_id:
            _LOGGER.warning("%s now answers as device %s, configured as %s", self.ip, device, self.device_id)

    def _busy(self) -> bool:
        verifying = self._verify_task is not None and not self._verify_task.done()
        fading = self._fade_task is not None and not self._fade_task.done()
        recent = time.monotonic() - self._last_command < self.timing.quiet_after_command
        return self._wake.is_set() or verifying or fading or recent

    def _adopt(self, got: LampState) -> None:
        self._end_stream()
        self.effect = None
        self._sent = _Sent(got.on, got.brightness, got.colour)
        if got != self.state:
            self.state = got
            self._notify()

    async def _poller(self) -> None:
        first = True
        while True:
            if not first:
                # Until the first reply, retry quickly: a lost first query would otherwise leave
                # the lamp unavailable for a whole poll interval after a restart.
                await asyncio.sleep(self.timing.sync_retry if self.state is None else self.timing.poll_interval)
            first = False
            if self._busy():
                continue
            gen = self._gen
            got = await self._query()
            if got is None or gen != self._gen or self._busy():
                continue
            if self.streaming:
                # devStatus can't see the stream; only a change from the pre-stream report means
                # someone else touched the lamp (which also ends stream mode).
                if self._snapshot is not None and not matches(self._snapshot, got):
                    _LOGGER.debug("%s changed outside Home Assistant during a stream: %s", self.ip, got)
                    self._adopt(got)
                continue
            if self.state is None or not matches(self.state, got, colour=self.effect is None):
                if self.state is not None:
                    _LOGGER.debug("%s changed outside Home Assistant: %s -> %s", self.ip, self.state, got)
                self._adopt(got)

    def diagnostics(self) -> dict:
        return {
            "sku": self.sku,
            "model": self.model.name,
            "available": self.available,
            "state": self.state.__dict__ if self.state else None,
            "reported": self.reported.__dict__ if self.reported else None,
            "sent": self._sent.__dict__,
            "streaming": self.streaming,
            "effect": self.effect,
            "scenes": len(self.scenes),
            "info": self.info,
            "misses": self._misses,
        }
