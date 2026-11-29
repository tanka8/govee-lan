"""Scene encoding, checked against govee2mqtt-revived's test vectors (src/ble.rs)."""

import pytest

from core import scenes


def hex_lines(lines):
    return [" ".join(f"{b:02x}" for b in line) for line in lines]


def test_h6022_aurora_matches_the_hardware_verified_vector():
    param = ("QQD/AGQAAi0AAx8AARoAAP8LFRYgISorLDQ1Nj4/QElKS1VdYGdocnN8fVFkBgAB//8AAAAAIgADFAABD4sA"
             "/xchIiwtNjc4Qmhpc3R+f1lkBgAB//8AAAAA")
    assert hex_lines(scenes.encode("H6022", param, 8481)) == [
        "a3 00 01 06 58 5a 00 ff 00 64 00 02 2d 00 03 1f 00 01 1a 15",
        "a3 01 00 00 ff 0b 15 16 20 21 2a 2b 2c 34 35 36 3e 3f 40 0f",
        "a3 02 49 4a 4b 55 5d 60 67 68 72 73 7c 7d 51 64 06 00 01 bc",
        "a3 03 ff ff 00 00 00 00 22 00 03 14 00 01 0f 8b 00 ff 17 f8",
        "a3 04 21 22 2c 2d 36 37 38 42 68 69 73 74 7e 7f 59 64 06 e2",
        "a3 ff 00 01 ff ff 00 00 00 00 00 00 00 00 00 00 00 00 00 5d",
        "33 05 04 21 21 00 00 00 00 00 00 00 00 00 00 00 00 00 00 32",
    ]


def test_generic_forest_matches_the_vector():
    param = ("AyYAAQAKAgH/GQG0CgoCyBQF//8AAP//////AP//lP8AFAGWAAAAACMAAg8FAgH/FAH7AAAB+goEBP8AtP8AR///"
             "4/8AAAAAAAAAABoAAAABAgH/BQHIFBQC7hQBAP8AAAAAAAAAAA==")
    lines = hex_lines(scenes.encode("H6199", param, 212))
    assert lines[:5] == [
        "a3 00 01 07 02 03 26 00 01 00 0a 02 01 ff 19 01 b4 0a 0a d9",
        "a3 01 02 c8 14 05 ff ff 00 00 ff ff ff ff ff 00 ff ff 94 12",
        "a3 02 ff 00 14 01 96 00 00 00 00 23 00 02 0f 05 02 01 ff 0a",
        "a3 03 14 01 fb 00 00 01 fa 0a 04 04 ff 00 b4 ff 00 47 ff b3",
        "a3 04 ff e3 ff 00 00 00 00 00 00 00 00 1a 00 00 00 01 02 5d",
    ]
    assert lines[-1].startswith("33 05 04 d4 00")
    assert all(len(line.split()) == 20 for line in lines)


def test_prefix_rules():
    assert scenes.apply_rules(scenes.rules_for("H6199"), bytes([0x41, 0x99])) == bytes([0x02, 0x41, 0x99])
    assert scenes.apply_rules(scenes.rules_for("H60B0"), bytes([0x51, 0x00, 0x10, 0x0a, 0x01])) == bytes([0x0a, 0x01])
    assert scenes.apply_rules(scenes.rules_for("H6022"), bytes([0x00, 0x07])) == bytes([0x04, 0x07])


def test_parse_catalog_keeps_playable_scenes_and_drops_junk():
    catalog = {"status": 200, "data": {"categories": [
        {"categoryName": "Natural", "scenes": [
            {"sceneName": "Forest", "lightEffects": [{"scenceParam": "AQI=", "sceneCode": 212}]},
            {"sceneName": "Rainbow", "lightEffects": [{"scenceParam": "", "sceneCode": 22}]},  # built-in: code only
            {"sceneName": "Broken", "lightEffects": [{"scenceParam": "not base64!", "sceneCode": 5}]},
            {"sceneName": "No code", "lightEffects": [{"scenceParam": "AQI="}]},
            {"sceneName": "x" * 100, "lightEffects": [{"scenceParam": "AQI=", "sceneCode": 9}]},
            {"sceneName": "Forest", "lightEffects": [{"scenceParam": "AwQ=", "sceneCode": 99}]},  # duplicate name
            "junk",
        ]},
        {"categoryName": "Odd", "scenes": "not a list"},
    ]}}
    parsed = scenes.parse_catalog(catalog, "H61E5")
    assert parsed == {"Forest": ("AQI=", 212, -1), "Rainbow": ("", 22, -1)}
    library = {"Rainbow": ("", 22, 0), "Fire": ("UAEA", 9, 5)}
    assert scenes.playable(library, frozenset({0})) == {"Rainbow": ("", 22)}
    assert scenes.playable(library, None) == {"Rainbow": ("", 22), "Fire": ("UAEA", 9)}
    for bad in ({"status": 500}, [], {"status": 200, "data": {}}):
        with pytest.raises(ValueError):
            scenes.parse_catalog(bad, "H61E5")


def test_bad_input_is_refused():
    for args in (("H6022", "not base64!", 1), ("H6022", "QQ==", 0), ("H6022", "QQ==", 70000)):
        with pytest.raises(ValueError):
            scenes.encode(*args)
    with pytest.raises(ValueError):
        scenes.encode("H6022", __import__("base64").b64encode(b"x" * 5000).decode(), 1)
