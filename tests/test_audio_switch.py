"""Unit tests for audio_switch's pure logic: hotkey parsing, device matching and
the toggle decision. COM calls are replaced with fakes; nothing here changes the
real default audio device or registers a real hotkey.
"""

# Tests reach into internals on purpose, pytest passes fixtures by parameter name, and test
# names already say what each test checks.
# pylint: disable=protected-access,redefined-outer-name
# pylint: disable=missing-function-docstring,missing-class-docstring

from typing import Any

import pytest

import audio_switch as a
import media_focus as mf

FIIO = a.Device("{0.0.0.00000000}.{f}", "Speakers (3- FiiO Q series)")
SPK = a.Device("{0.0.0.00000000}.{s}", "Speakers (High Definition Audio Device)")
SPDIF = a.Device("{0.0.0.00000000}.{d}", "Digital Audio (S/PDIF) (High Definition Audio Device)")
DEVICES = [SPDIF, FIIO, SPK]


# ---------------------------------------------------------------- hotkeys


@pytest.mark.parametrize(
    "text, expected",
    [
        ("alt+insert", (a.MOD_ALT, 0x2D)),
        ("Alt + Insert", (a.MOD_ALT, 0x2D)),
        ("ctrl+alt+ins", (a.MOD_CONTROL | a.MOD_ALT, 0x2D)),
        ("shift+win+F12", (a.MOD_SHIFT | a.MOD_WIN, 0x7B)),
        ("ctrl+a", (a.MOD_CONTROL, ord("A"))),
        ("pause", (0, 0x13)),
        ("alt+num5", (a.MOD_ALT, 0x65)),
    ],
)
def test_parse_hotkey(text: str, expected: tuple[int, int]) -> None:
    assert a.parse_hotkey(text) == expected


@pytest.mark.parametrize("text", ["", "alt", "alt+ctrl", "alt+nope", "a+b", "alt+insert+home"])
def test_parse_hotkey_rejects_bad_input(text: str) -> None:
    with pytest.raises(a.HotkeyError):
        a.parse_hotkey(text)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("alt+insert", "Alt+Insert"),
        ("insert+alt", "Alt+Insert"),
        ("shift+ctrl+pgdn", "Ctrl+Shift+PageDown"),
        ("win+alt+a", "Alt+Win+A"),
        ("garbage+", "garbage+"),  # unparseable: returned as-is
    ],
)
def test_format_hotkey(text: str, expected: str) -> None:
    assert a.format_hotkey(text) == expected


def test_every_preset_parses() -> None:
    for p in mf.HOTKEY_PRESETS:
        a.parse_hotkey(p)


# ---------------------------------------------------------------- resolve


def test_resolve_by_id_wins_over_name() -> None:
    assert a.resolve({"id": SPK.id, "name": "FiiO"}, DEVICES) == SPK


def test_resolve_falls_back_to_name_when_id_gone() -> None:
    assert a.resolve({"id": "{old}", "name": SPK.name}, DEVICES) == SPK


def test_resolve_prefers_exact_name_over_substring() -> None:
    # "High Definition Audio Device" is a substring of the S/PDIF name too.
    assert a.resolve({"name": "speakers (high definition audio device)"}, DEVICES) == SPK


def test_resolve_substring() -> None:
    assert a.resolve({"name": "fiio"}, DEVICES) == FIIO


def test_resolve_ignores_port_number_prefix() -> None:
    moved = a.Device("{new}", "Speakers (4- FiiO Q series)")
    assert a.resolve({"id": FIIO.id, "name": FIIO.name}, [moved]) == moved


@pytest.mark.parametrize("spec", [None, {}, {"name": ""}, {"name": "Sonos"}, {"id": "{nope}"}])
def test_resolve_no_match(spec: a.DeviceSpec | None) -> None:
    assert a.resolve(spec, DEVICES) is None


# ---------------------------------------------------------------- pick_next


@pytest.mark.parametrize(
    "current, pair, expected",
    [
        (FIIO.id, (FIIO, SPK), SPK),
        (SPK.id, (FIIO, SPK), FIIO),
        (SPDIF.id, (FIIO, SPK), FIIO),  # neither: go to the first
        (None, (FIIO, SPK), FIIO),
        (SPDIF.id, (None, SPK), SPK),  # first unplugged: second still reachable
        (FIIO.id, (FIIO, None), None),  # already on the only connected one
        (None, (None, None), None),
    ],
)
def test_pick_next(
    current: str | None,
    pair: tuple[a.Device | None, a.Device | None],
    expected: a.Device | None,
) -> None:
    assert a.pick_next(current, pair) == expected


# ---------------------------------------------------------------- AudioToggler


@pytest.fixture
def fake_audio(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the COM calls with an in-memory device list and default."""
    state: dict[str, Any] = {"default": FIIO.id, "devices": list(DEVICES), "set": []}

    def set_default(device_id: str) -> None:
        state["set"].append(device_id)
        state["default"] = device_id

    monkeypatch.setattr(a, "list_devices", lambda: state["devices"])
    monkeypatch.setattr(a, "get_default", lambda: state["default"])
    monkeypatch.setattr(a, "set_default", set_default)
    return state


def make_toggler(pair: tuple[a.DeviceSpec, a.DeviceSpec]) -> tuple[a.AudioToggler, list[str]]:
    messages: list[str] = []
    return a.AudioToggler(lambda: pair, messages.append), messages


def test_toggle_swaps_back_and_forth(fake_audio: dict[str, Any]) -> None:
    t, msgs = make_toggler(({"name": "FiiO"}, {"name": SPK.name}))
    assert t.toggle() == SPK
    assert t.toggle() == FIIO
    assert fake_audio["set"] == [SPK.id, FIIO.id]
    assert msgs == [f"Audio -> {SPK.name}", f"Audio -> {FIIO.name}"]


def test_toggle_reports_unplugged_device(fake_audio: dict[str, Any]) -> None:
    fake_audio["devices"] = [FIIO, SPDIF]
    t, msgs = make_toggler(({"name": "FiiO"}, {"name": SPK.name}))
    assert t.toggle() is None
    assert not fake_audio["set"]
    assert msgs == [f"Audio switch: {SPK.name} not connected"]


@pytest.mark.usefixtures("fake_audio")
def test_toggle_reports_same_device_twice() -> None:
    t, msgs = make_toggler(({"name": "FiiO"}, {"id": FIIO.id}))
    assert t.toggle() is None
    assert msgs == ["Audio switch: pick two different devices"]


@pytest.mark.usefixtures("fake_audio")
def test_toggle_reports_unconfigured() -> None:
    t, msgs = make_toggler(({}, {}))
    assert t.toggle() is None
    assert msgs == ["Audio switch: pick two devices in the tray menu first"]


def test_toggle_is_dropped_while_another_is_running(fake_audio: dict[str, Any]) -> None:
    t, msgs = make_toggler(({"name": "FiiO"}, {"name": SPK.name}))
    with t._lock:  # as if another toggle were in progress
        assert t.toggle() is None
    assert not fake_audio["set"] and not msgs


# ---------------------------------------------------------------- keyboard-app keys


def test_scan_keys_resolve_through_the_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(a, "scan_to_vk", lambda sc: {0x73: 0xC1, 0x56: 0xE2}.get(sc, 0))
    assert a.parse_hotkey("k56") == (0, 0xC1)
    assert a.parse_hotkey("ctrl+K45") == (a.MOD_CONTROL, 0xE2)
    assert a.format_hotkey("k56") == "K56"
    assert a.format_hotkey("ctrl + k45") == "Ctrl+K45"


def test_scan_key_without_a_key_code_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(a, "scan_to_vk", lambda sc: 0)
    with pytest.raises(a.HotkeyError, match="no key code"):
        a.parse_hotkey("k56")


@pytest.mark.parametrize(
    "key, why",
    [("k42", "backslash"), ("k14", "no key code"), ("k150", "releases"), ("k151", "releases")],
)
def test_unusable_keyboard_app_keys_are_refused(key: str, why: str) -> None:
    with pytest.raises(a.HotkeyError, match=why):
        a.parse_hotkey(key)
    assert a.format_hotkey(key) == key


def test_k56_and_k45_resolve_on_a_us_layout() -> None:
    """Real layout lookup; on the US layout these are the free 0xC1 / 0xE2 codes."""
    if (a.user32.GetKeyboardLayout(0) or 0) & 0xFFFF != 0x0409:
        pytest.skip("not a US keyboard layout")
    assert a.parse_hotkey("k56") == (0, 0xC1)
    assert a.parse_hotkey("k45") == (0, 0xE2)
