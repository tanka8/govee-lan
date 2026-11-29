# Govee LAN

**Personal test project. Not supported and not intended for anyone else to install or use.** It may change or break
at any time, and issues and pull requests are not being taken.

A Home Assistant custom integration that controls Govee lights over the local LAN API, with light state taken only
from the lamps themselves, never from Govee's cloud.

## How it works

- One intended state per lamp. A command updates Home Assistant once; the integration then makes the lamp match it,
  packets 0.25 s apart, reads the lamp back privately, resends once if a packet was lost, and only changes what Home
  Assistant shows if the lamp really is different.
- Polls every 30 s pick up changes made elsewhere (the Govee app, a button, the lamp's own schedule).
- Replies are accepted only from the configured lamp addresses.

Message formats and what was seen on real lamps are in [docs/protocol.md](docs/protocol.md).

## Credits

The per-segment stream format and the command-spacing finding come from
[SaarthurR/govee-lights-app](https://github.com/SaarthurR/govee-lights-app) (MIT). Message formats follow
[wez/govee2mqtt](https://github.com/wez/govee2mqtt) (MIT). Not affiliated with Govee.

## License

MIT, see [LICENSE](LICENSE).
