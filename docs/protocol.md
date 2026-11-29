# Protocol notes

What this integration relies on, and what was seen on real lamps. Every message is JSON over UDP:
`{"msg": {"cmd": <name>, "data": {...}}}`.

## Ports and matching

- Commands go to the lamp's UDP 4003; scans to its UDP 4001.
- Every reply goes to **UDP 4002 of the sender**, whatever port the request came from. Only one process per host can
  listen there, so two integrations on one host split the replies.
- A `devStatus` reply carries no device id and there is no request id, so replies are matched to lamps by source
  address and to requests by order. A reply that arrives after its request timed out is discarded.

## Pacing and verification

Lamps drop commands that arrive back to back (govee-lights-app measured per-segment mode coming on for 5 of 12 lamps
with no gap and 12 of 12 with 0.12 s; colour and brightness landed 5 of 5 with 0.25 s). Nothing is acknowledged, so
`devStatus` is the only proof a command arrived. Read-backs round: a lamp asked for 2700 K may report 2702 K.

## Per-segment stream ("razer")

- Arm: `BB 00 01 B1 01` plus an XOR checksum byte (`0A`), base64 in `{"cmd": "razer", "data": {"pt": ...}}`.
  Disarm: `BB 00 01 B1 00` (`0B`).
- Frame: `BB <length hi> <length lo> B0 <blend> <n> R G B ...` plus the XOR of all bytes before it.
- Sending the arm packet again while frames stream blacks some strips out, so send it once per session.

Seen on real lamps (2026-11-29, by eye):

| Model | Slots | Notes |
| --- | --- | --- |
| H6022 Table Lamp 2 | 15 | A single frame holds with no live stream. RGB values scale the output: a fade from black starts far dimmer than the lamp's 1% brightness. At a 1% brightness setting a fade steps visibly (few output levels there); at 20% it is much smoother; a colour crossfade is smooth. A blend byte of 01 looked the same as 00. A plain `colorwc` of the same colour hands over with no visible change. |
| R1630 Lantern Floor Lamp S | 4 (unconfirmed) | Not on Govee's own razer list, but works. Fade to black smooth, then `turn 0` with no flash. |
| H61E5 COB Strip Light Pro | 12 | Fade to black steps near the end; `turn 0` afterwards with no flash. |
| H60B0 Uplighter Floor Lamp | 8 (unconfirmed) | Not tested yet. |

- While streaming, `devStatus` still reports the look from before the stream.
- Whites made from RGB look noticeably different from a lamp's white LEDs, so white looks should use `colorwc` with
  `colorTemInKelvin`.
