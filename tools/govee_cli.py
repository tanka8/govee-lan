"""Drive one Govee lamp from a terminal with the integration's own core code (no Home Assistant).

Commands only go out (UDP 4003); replies come back to port 4002 of this machine, which a
firewall between the lamp and this machine may block. Examples:

  python tools/govee_cli.py 10.0.0.5 on
  python tools/govee_cli.py 10.0.0.5 brightness 20
  python tools/govee_cli.py 10.0.0.5 color 255 140 0
  python tools/govee_cli.py 10.0.0.5 kelvin 2700
  python tools/govee_cli.py 10.0.0.5 frame 255 0 0 --slots 15        # one per-segment frame, held
  python tools/govee_cli.py 10.0.0.5 ramp 255 140 0 0 0 0 --secs 15   # stream a fade
"""

from __future__ import annotations

import argparse
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "govee_lan"))

from core import protocol  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("ip")
    p.add_argument("--slots", type=int, default=15)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("on")
    sub.add_parser("off")
    sub.add_parser("arm")
    sub.add_parser("disarm")
    sub.add_parser("status", help="send devStatus and print the reply (needs replies to reach this machine)")
    b = sub.add_parser("brightness"); b.add_argument("value", type=int)
    c = sub.add_parser("color"); c.add_argument("rgb", type=int, nargs=3)
    k = sub.add_parser("kelvin"); k.add_argument("value", type=int)
    f = sub.add_parser("frame"); f.add_argument("rgb", type=int, nargs=3)
    r = sub.add_parser("ramp"); r.add_argument("start", type=int, nargs=3); r.add_argument("end", type=int, nargs=3)
    r.add_argument("--secs", type=float, default=10); r.add_argument("--fps", type=float, default=12)
    a = p.parse_args()

    if not protocol.is_private_ipv4(a.ip):
        sys.exit("Use a private IPv4 address.")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send(payload: bytes, port: int = protocol.COMMAND_PORT) -> None:
        sock.sendto(payload, (a.ip, port))

    def frame(rgb) -> None:
        send(protocol.razer(protocol.razer_frame([rgb] * a.slots)))

    if a.cmd in ("on", "off"):
        send(protocol.turn(a.cmd == "on"))
    elif a.cmd == "arm":
        send(protocol.razer(protocol.ARM))
    elif a.cmd == "disarm":
        send(protocol.razer(protocol.DISARM))
    elif a.cmd == "brightness":
        send(protocol.brightness(a.value))
    elif a.cmd == "color":
        send(protocol.color(a.rgb))
    elif a.cmd == "kelvin":
        send(protocol.kelvin(a.value))
    elif a.cmd == "frame":
        send(protocol.razer(protocol.ARM))
        time.sleep(0.25)
        for _ in range(3):
            frame(a.rgb)
            time.sleep(0.1)
    elif a.cmd == "ramp":
        n = max(1, round(a.secs * a.fps))
        t0 = time.monotonic()
        for i in range(n + 1):
            frame([s + (e - s) * i / n for s, e in zip(a.start, a.end)])
            time.sleep(max(0.0, t0 + (i + 1) / a.fps - time.monotonic()))
    elif a.cmd == "status":
        listen = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        listen.bind(("0.0.0.0", protocol.LISTEN_PORT))
        listen.settimeout(2)
        send(protocol.dev_status())
        try:
            data, addr = listen.recvfrom(protocol.MAX_DATAGRAM)
            print(addr[0], protocol.parse(data))
        except socket.timeout:
            sys.exit("No reply (a firewall may block replies to port 4002 of this machine).")


if __name__ == "__main__":
    main()
