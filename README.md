# Govee LAN

A Home Assistant integration for Govee lights over the local LAN API. Light state comes only from the lamps
themselves, never from Govee's cloud, and Home Assistant shows one state change per command.

**Status: early (0.1).** Lights work: on/off, brightness, colour and white. Real fades, local segments and Govee
scenes are being added; see [Roadmap](#roadmap).

## Why

Existing bridges mix three state sources (LAN polls, Govee's IoT service and its cloud API) and show whichever
answered last. After a command that means a few seconds of stale values (off, on, off again), and a stale cloud read
can override the lamp. They also accept a `transition` and ignore it.

This integration keeps one intended state per lamp. A command updates Home Assistant at once; the integration then
makes the lamp match it, reads the lamp back privately, resends once if a packet was lost, and only changes what
Home Assistant shows if the lamp really is different (someone used the Govee app, a button, or the lamp's own
schedule).

## Requirements

- **LAN Control** turned on for each lamp in the Govee Home app (lamp settings, gear icon).
- A fixed IP address for each lamp (a DHCP reservation).
- Lamps reply on **UDP port 4002 of Home Assistant**. If the lamps are on another VLAN or subnet, allow UDP from the
  lamps to Home Assistant port 4002 in your firewall. Commands go from Home Assistant to the lamps on UDP 4003.
- Nothing else on the Home Assistant host may use UDP 4002. Remove the built-in **Govee lights local** integration
  first; it listens on the same port.

## Install

1. In HACS, add this repository as a custom repository (type: Integration) and download **Govee LAN**.
2. Restart Home Assistant.
3. Settings > Devices & services > Add integration > **Govee LAN**, and enter the lamps' IP addresses, separated by
   commas.

## How it talks to the lamps

| What | Message (JSON over UDP) |
| --- | --- |
| Scan | `scan` to lamp port 4001; reply to port 4002 with `device`, `sku`, firmware versions |
| Status | `devStatus` to port 4003; reply to port 4002 with `onOff`, `brightness`, `color`, `colorTemInKelvin` |
| Power, brightness, colour, white | `turn`, `brightness` (1-100), `colorwc` with a colour or `colorTemInKelvin` |
| Per-segment stream | `razer` frames; see [docs/protocol.md](docs/protocol.md) |

Packets to one lamp are spaced 0.25 s apart, because lamps drop commands that arrive back to back.

## Roadmap

1. Lights with clean state (this release).
2. Transitions that work: colour fades streamed frame by frame, fade-to-off, and stepped white fades.
3. Segments over the LAN, Govee scenes over the LAN, and optional cloud-only switches (zone toggles) with an API key.

Later: a wake-up light that starts dimmer than the lamp's own 1%, services for custom fades and painting all
segments at once, effects streamed from Home Assistant, and effects synced across lamps.

## Supported lamps

Any Govee light with LAN Control should get power, brightness, colour and white. Models tested on real hardware are
listed in [`models.py`](custom_components/govee_lan/core/models.py) with what was seen. Reports for other models are
welcome as issues.

## Credits

The per-segment stream format and the 0.25 s spacing finding come from
[SaarthurR/govee-lights-app](https://github.com/SaarthurR/govee-lights-app) (MIT). Scene encoding will follow
[wez/govee2mqtt](https://github.com/wez/govee2mqtt) and its community fork
[govee2mqtt-revived](https://github.com/fleshinachair/govee2mqtt-revived) (MIT). Not affiliated with Govee.

## License

MIT, see [LICENSE](LICENSE).
