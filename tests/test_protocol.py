import asyncio
import base64
import json

from core import protocol


def test_arm_bytes_match_what_worked_on_real_lamps():
    assert protocol.ARM == bytes.fromhex("bb0001b1010a")
    assert protocol.DISARM == bytes.fromhex("bb0001b1000b")


def test_razer_frame_layout_and_checksum():
    frame = protocol.razer_frame([(255, 0, 0), (0, 0, 255)])
    assert frame[:6] == bytes([0xBB, 0x00, 0x08, 0xB0, 0x00, 0x02])
    assert frame[6:12] == bytes([255, 0, 0, 0, 0, 255])
    x = 0
    for b in frame[:-1]:
        x ^= b
    assert frame[-1] == x


def test_razer_frame_clamps_and_rounds_channels():
    frame = protocol.razer_frame([(300, -5, 12.6)])
    assert frame[6:9] == bytes([255, 0, 13])


def test_long_frames_use_the_high_length_byte():
    frame = protocol.razer_frame([(1, 2, 3)] * 100)
    n = 3 + 300 - 1
    assert frame[1] == n >> 8 and frame[2] == n & 0xFF


def test_messages():
    assert json.loads(protocol.brightness(0))["msg"]["data"]["value"] == 1
    assert json.loads(protocol.brightness(250))["msg"]["data"]["value"] == 100
    assert json.loads(protocol.kelvin(2700))["msg"]["data"]["colorTemInKelvin"] == 2700
    c = json.loads(protocol.color((1, 2, 3)))["msg"]
    assert c["cmd"] == "colorwc" and c["data"]["color"] == {"r": 1, "g": 2, "b": 3}
    r = json.loads(protocol.razer(protocol.ARM))["msg"]
    assert base64.b64decode(r["data"]["pt"]) == protocol.ARM


def test_parse_rejects_bad_input():
    assert protocol.parse(b"not json") is None
    assert protocol.parse(b'{"msg": {"cmd": 1, "data": {}}}') is None
    assert protocol.parse(b'{"msg": {"cmd": "devStatus", "data": []}}') is None
    assert protocol.parse(b" " * (protocol.MAX_DATAGRAM + 1)) is None
    assert protocol.parse(b'{"msg": {"cmd": "devStatus", "data": {"onOff": 1}}}') == ("devStatus", {"onOff": 1})


def test_private_ipv4_only():
    assert protocol.is_private_ipv4("10.0.0.5")
    assert protocol.is_private_ipv4("172.16.4.2")
    assert protocol.is_private_ipv4("172.31.255.254")
    bad = ("8.8.8.8", "127.0.0.1", "169.254.1.1", "fe80::1", "lamp.local", "", "0.0.0.0", "255.255.255.255",
           "192.0.2.1", "198.18.0.1", "100.64.1.1", "224.0.0.1", "240.0.0.1", "10.0.0.0", "10.0.0.255", "172.32.0.1")
    for host in bad:
        assert not protocol.is_private_ipv4(host), host


def test_scan_replies_are_validated():
    from core.hub import valid_scan

    assert valid_scan({"device": "00:11:22:33:44:55:66:77", "sku": "H6022"})
    assert valid_scan({"device": "00:11:22:33:44:55", "sku": "R1630"})
    assert not valid_scan({"device": "00:11:22:33:44:55:66:77", "sku": "H6022; rm -rf"})
    assert not valid_scan({"device": "x" * 30, "sku": "H6022"})
    assert not valid_scan({"device": 7, "sku": "H6022"})
    assert not valid_scan({"sku": "H6022"})


def test_transport_drops_datagrams_from_unknown_addresses():
    seen = []
    t = protocol.Transport(lambda ip, cmd, data: seen.append(ip), allowed=["10.0.0.5"])
    good = b'{"msg": {"cmd": "devStatus", "data": {"onOff": 1}}}'
    t.datagram_received(good, ("10.0.0.9", 4003))
    t.datagram_received(b"garbage", ("10.0.0.5", 4003))
    t.datagram_received(good, ("10.0.0.5", 4003))
    assert seen == ["10.0.0.5"]


def test_transport_refuses_to_send_to_unknown_addresses():
    async def run():
        t = await protocol.Transport.open(lambda *a: None, allowed=["10.0.0.5"], port=0)
        try:
            try:
                t.send("10.0.0.9", b"x")
            except ValueError:
                return True
            return False
        finally:
            t.close()

    assert asyncio.run(run())


def test_a_reload_can_rebind_the_port_at_once_and_waits_for_a_held_one():
    async def go():
        h = lambda *a: None  # noqa: E731
        t1 = await protocol.Transport.open(h, port=0)
        port = t1._transport.get_extra_info("sockname")[1]
        await t1.aclose()  # the port is free when this returns
        t2 = await protocol.Transport.open(h, port=port, wait_for_port=0)

        async def release_later():
            await asyncio.sleep(0.3)
            await t2.aclose()

        task = asyncio.create_task(release_later())
        t3 = await protocol.Transport.open(h, port=port, wait_for_port=2)  # waits for t2 to let go
        await task
        await t3.aclose()
        return True

    assert asyncio.run(go())
