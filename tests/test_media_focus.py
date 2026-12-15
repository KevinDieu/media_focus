"""Unit tests for media_focus.

These exercise the logic without real hardware: the keyboard hook callback is
fed hand-built KBDLLHOOKSTRUCTs, and WinRT media sessions are replaced with
fakes. Nothing here touches the real registry, config, or media sessions.
"""

import asyncio
import copy
import ctypes
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Never, cast

import pytest

import media_focus as mf

PLAY_PAUSE, NEXT, PREV, STOP = (
    mf.VK_MEDIA_PLAY_PAUSE,
    mf.VK_MEDIA_NEXT_TRACK,
    mf.VK_MEDIA_PREV_TRACK,
    mf.VK_MEDIA_STOP,
)
VK_A = 0x41


# ---------------------------------------------------------------- fakes


class FakeSession:
    """Stands in for a WinRT GlobalSystemMediaTransportControlsSession."""

    def __init__(
        self,
        aumid: str,
        playing: bool = False,
        artist: str = "",
        title: str = "",
        props: bool = True,
        can_seek: bool = True,
    ) -> None:
        self.source_app_user_model_id = aumid
        self.playing = playing
        self.can_seek = can_seek
        self._props = SimpleNamespace(artist=artist, title=title) if props else None
        self.calls: list[str] = []

    def get_playback_info(self) -> SimpleNamespace:
        status = mf.Status.PLAYING if self.playing else mf.Status.PAUSED
        controls = SimpleNamespace(
            is_fast_forward_enabled=self.can_seek, is_rewind_enabled=self.can_seek
        )
        return SimpleNamespace(playback_status=status, controls=controls)

    async def try_fast_forward_async(self) -> None:
        self.calls.append("fast_forward")

    async def try_rewind_async(self) -> None:
        self.calls.append("rewind")

    async def try_get_media_properties_async(self) -> SimpleNamespace | None:
        return self._props

    async def try_toggle_play_pause_async(self) -> None:
        self.calls.append("toggle")

    async def try_skip_next_async(self) -> None:
        self.calls.append("next")

    async def try_skip_previous_async(self) -> None:
        self.calls.append("previous")

    async def try_stop_async(self) -> None:
        self.calls.append("stop")


def make_media(
    sessions: list[FakeSession],
    on_change: Callable[[], None] = lambda: None,
    current: FakeSession | None = None,
) -> Any:
    """Build a Media without starting its thread or calling WinRT."""
    m = cast(Any, mf.Media.__new__(mf.Media))
    m.on_change = on_change
    m.manager = SimpleNamespace(get_sessions=lambda: sessions, get_current_session=lambda: current)
    m.sessions, m.titles, m.current = {}, {}, None
    return m


def make_hook(should_capture: Callable[[int], bool] = lambda vk: True) -> Any:
    """Build a MediaKeyHook without installing a real system hook."""
    h = cast(Any, mf.MediaKeyHook.__new__(mf.MediaKeyHook))
    h.should_capture = should_capture
    h.received = []
    h.on_key = h.received.append
    h._swallowed = set()
    return h


def key_event(hook: Any, vk: int, msg: int) -> int:
    """Send one key event through the hook callback; return its result."""
    event = mf.KBDLLHOOKSTRUCT(vkCode=vk)
    return hook._callback(0, msg, ctypes.addressof(event))


# ---------------------------------------------------------------- pretty_name


@pytest.fixture(autouse=True)
def no_shell_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests independent of which apps this PC has registered."""
    monkeypatch.setattr(mf.appname, "shell_name", lambda aumid: None)


@pytest.mark.parametrize(
    "aumid, expected",
    [
        ("308046B0AF4A39CB", "Firefox"),
        ("Spotify.exe", "Spotify"),
        ("vlc.exe", "vlc"),
        ("VLC.EXE", "VLC"),
        ("Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic", "Media Player"),
        ("MicrosoftCorporationII.WindowsSubsystemForAndroid_8wekyb3d8bbwe!App", "Android apps"),
        ("Contoso.Player_abc123!Contoso.Player", "Player"),
        ("SomeVendor.App_abc123", "SomeVendor.App"),
    ],
)
def test_pretty_name(aumid: str, expected: str) -> None:
    assert mf.pretty_name(aumid) == expected


# ---------------------------------------------------------------- config


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the config and error log at a temp directory."""
    d = tmp_path / "MediaFocus"
    monkeypatch.setattr(mf, "DATA_DIR", d)
    monkeypatch.setattr(mf, "CONFIG_PATH", d / "config.yaml")
    monkeypatch.setattr(mf, "LEGACY_CONFIG_PATH", d / "config.json")
    monkeypatch.setattr(mf, "LOG_PATH", d / "error.log")
    return d


@pytest.mark.usefixtures("config_dir")
def test_load_config_defaults_when_missing() -> None:
    assert mf.load_config() == mf.DEFAULT_CONFIG


def test_load_config_defaults_when_corrupt(config_dir: Path) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("{not: [yaml", encoding="utf-8")
    assert mf.load_config() == mf.DEFAULT_CONFIG


@pytest.mark.usefixtures("config_dir")
def test_load_config_does_not_share_default_lists() -> None:
    mf.load_config()["audio_devices"][0]["name"] = "changed"
    assert mf.DEFAULT_CONFIG["audio_devices"][0]["name"] == "FiiO"


def test_config_round_trip_creates_directory(config_dir: Path) -> None:
    cfg = mf.load_config()
    cfg["target"] = "Spotify.exe"
    cfg["audio_devices"][1] = {"id": "{x}", "name": "Speakers"}
    mf.save_config(cfg)
    assert (config_dir / "config.yaml").exists()
    assert mf.load_config() == cfg


def test_load_config_upgrades_v1_file(config_dir: Path) -> None:
    """A 1.0 config ({"target": ...} only) keeps its target and gains audio defaults."""
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("target: Plex.exe\n", encoding="utf-8")
    cfg = mf.load_config()
    assert cfg["target"] == "Plex.exe"
    assert cfg["audio_hotkey"] == "alt+insert"
    assert cfg["audio_devices"] == mf.DEFAULT_CONFIG["audio_devices"]


def test_load_config_tolerates_hand_edits(config_dir: Path) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        '{"audio_hotkey": null, "audio_devices": ["FiiO", {"name": 5, "id": "{a}"}, "extra"],'
        ' "audio_notify": "yes", "target": 3}',
        encoding="utf-8",
    )
    cfg = mf.load_config()
    assert cfg["audio_hotkey"] is None
    assert cfg["audio_devices"] == [{"name": "FiiO"}, {"id": "{a}"}]
    assert cfg["audio_notify"] is True  # wrong type -> default
    assert cfg["target"] is None


def test_load_config_pads_short_device_list(config_dir: Path) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text('{"audio_devices": ["FiiO"]}', encoding="utf-8")
    assert mf.load_config()["audio_devices"] == [{"name": "FiiO"}, {}]


def test_saved_config_is_commented_yaml(config_dir: Path) -> None:
    cfg = mf.load_config()
    cfg["audio_devices"][0] = {
        "id": "{0.0.0.00000000}.{a827f099}",
        "name": "Speakers (3- FiiO Q series)",
    }
    mf.save_config(cfg)
    text = (config_dir / "config.yaml").read_text(encoding="utf-8")
    assert text.startswith("# MediaFocus settings.")
    assert "audio_hotkey: alt+insert\n" in text
    assert "name: Speakers (3- FiiO Q series)" in text
    assert mf.load_config() == cfg  # the braces in the id survive the round trip


def test_load_config_reads_hand_written_yaml(config_dir: Path) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        "target: Spotify.exe\n"
        "target_hotkey: k56\n"
        "target_notify: off\n"
        "audio_hotkey: ctrl+alt+f12\n"
        "audio_devices:\n"
        "  - name: FiiO\n"
        "  - Speakers (High Definition Audio Device)\n"
        "audio_notify: no\n",
        encoding="utf-8",
    )
    assert mf.load_config() == {
        "target": "Spotify.exe",
        "target_hotkey": "k56",
        "target_notify": False,
        "cycle_reset_seconds": 12.0,
        "audio_hotkey": "ctrl+alt+f12",
        "audio_devices": [{"name": "FiiO"}, {"name": "Speakers (High Definition Audio Device)"}],
        "audio_notify": False,
        "notify_sound": True,
        "app_names": {},
        "seek_apps": [mf.WSA_AUMID],
    }


@pytest.mark.parametrize(
    "text, expected",
    [
        ("seek_apps: [Plex.exe, ' ', 5]\n", ["Plex.exe"]),
        ("seek_apps:\n", []),
        ("seek_apps: []\n", []),
        ("seek_apps: Plex.exe\n", [mf.WSA_AUMID]),  # not a list -> default
        ("target: x\n", [mf.WSA_AUMID]),  # missing -> default
    ],
)
def test_load_config_seek_apps(config_dir: Path, text: str, expected: list[str]) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(text, encoding="utf-8")
    assert mf.load_config()["seek_apps"] == expected


@pytest.mark.parametrize("value", ["off", "no", "null", "~", "''"])
def test_load_config_hotkey_off_values_disable_it(config_dir: Path, value: str) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(f"audio_hotkey: {value}\n", encoding="utf-8")
    assert mf.load_config()["audio_hotkey"] is None


def test_load_config_logs_invalid_yaml(config_dir: Path) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("audio_devices: [unclosed\n", encoding="utf-8")
    assert mf.load_config() == mf.DEFAULT_CONFIG
    assert "isn't valid YAML" in (config_dir / "error.log").read_text(encoding="utf-8")


def test_load_config_migrates_legacy_json(config_dir: Path) -> None:
    config_dir.mkdir()
    (config_dir / "config.json").write_text('{"target": "Plex.exe"}', encoding="utf-8")
    cfg = mf.load_config()
    assert cfg["target"] == "Plex.exe" and cfg["audio_hotkey"] == "alt+insert"
    assert not (config_dir / "config.json").exists()
    assert (config_dir / "config.json.bak").exists()
    assert mf.load_config() == cfg  # now read from config.yaml


def test_load_config_prefers_yaml_over_leftover_json(config_dir: Path) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("target: chrome\n", encoding="utf-8")
    (config_dir / "config.json").write_text('{"target": "Plex.exe"}', encoding="utf-8")
    assert mf.load_config()["target"] == "chrome"
    assert (config_dir / "config.json").exists()  # left alone


# ---------------------------------------------------------------- autostart_command


def test_autostart_command_frozen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exe = tmp_path / "MediaFocus.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert mf.autostart_command() == f'"{exe.resolve()}"'


def test_autostart_command_script_prefers_pythonw(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "python.exe").touch()
    (tmp_path / "pythonw.exe").touch()
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    cmd = mf.autostart_command()
    assert cmd.startswith(f'"{tmp_path / "pythonw.exe"}"')
    assert cmd.endswith(f'"{Path(mf.__file__).resolve()}"')


def test_autostart_command_script_falls_back_to_python(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "python.exe").touch()
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    assert mf.autostart_command().startswith(f'"{tmp_path / "python.exe"}"')


# ---------------------------------------------------------------- keyboard hook


def test_hook_swallows_captured_media_key_down_and_up() -> None:
    h = make_hook()
    assert key_event(h, PLAY_PAUSE, mf.WM_KEYDOWN) == 1
    assert h.received == [PLAY_PAUSE]
    assert key_event(h, PLAY_PAUSE, mf.WM_KEYUP) == 1
    assert h.received == [PLAY_PAUSE]  # key-up is swallowed but not forwarded
    assert h._swallowed == set()


def test_hook_passes_media_key_when_not_capturing() -> None:
    h = make_hook(should_capture=lambda vk: False)
    assert key_event(h, NEXT, mf.WM_KEYDOWN) != 1
    assert key_event(h, NEXT, mf.WM_KEYUP) != 1
    assert not h.received


def test_hook_ignores_non_media_keys() -> None:
    asked: list[int] = []
    h = make_hook(should_capture=lambda vk: asked.append(vk) or True)
    assert key_event(h, VK_A, mf.WM_KEYDOWN) != 1
    assert not asked and not h.received


def test_hook_passes_key_up_whose_key_down_it_did_not_swallow() -> None:
    # e.g. the target closed while the key was held: the down passed, so the up must too.
    h = make_hook()
    assert key_event(h, STOP, mf.WM_KEYUP) != 1


def test_hook_handles_syskey_messages() -> None:
    h = make_hook()
    assert key_event(h, PREV, mf.WM_SYSKEYDOWN) == 1
    assert key_event(h, PREV, mf.WM_SYSKEYUP) == 1
    assert h.received == [PREV]


def test_hook_skips_non_action_codes() -> None:
    h = make_hook()
    event = mf.KBDLLHOOKSTRUCT(vkCode=PLAY_PAUSE)
    assert h._callback(-1, mf.WM_KEYDOWN, ctypes.addressof(event)) != 1
    assert not h.received


# ---------------------------------------------------------------- Media.refresh


def test_refresh_groups_sessions_by_app() -> None:
    a1, a2, b = FakeSession("a"), FakeSession("a"), FakeSession("b")
    m = make_media([a1, a2, b])
    asyncio.run(m.refresh())
    assert m.sessions == {"a": [a1, a2], "b": [b]}
    assert m.has("a") and m.has("b")
    assert not m.has("c") and not m.has(None) and not m.has("")


def test_refresh_title_prefers_playing_session() -> None:
    m = make_media(
        [
            FakeSession("a", artist="Paused", title="Tab"),
            FakeSession("a", playing=True, artist="Playing", title="Tab"),
        ]
    )
    asyncio.run(m.refresh())
    assert m.titles == {"a": "Playing - Tab"}


def test_refresh_title_omits_missing_parts_and_none_properties() -> None:
    m = make_media(
        [
            FakeSession("a", title="Only title"),
            FakeSession("b", props=False),
            FakeSession("c"),  # empty artist and title
        ]
    )
    asyncio.run(m.refresh())
    assert m.titles == {"a": "Only title"}
    assert set(m.sessions) == {"a", "b", "c"}


def test_refresh_survives_and_logs_on_change_errors(config_dir: Path) -> None:
    def broken_ui() -> Never:
        raise AttributeError("'App' object has no attribute 'media'")

    m = make_media([FakeSession("a", title="Song")], on_change=broken_ui)
    asyncio.run(m.refresh())  # must not raise: that would kill the media loop
    assert m.has("a") and m.titles == {"a": "Song"}
    log = (config_dir / "error.log").read_text(encoding="utf-8")
    assert "on_change callback failed" in log and "no attribute 'media'" in log


def test_refresh_calls_on_change_only_when_something_changed() -> None:
    changes: list[int] = []
    sessions = [FakeSession("a", title="Song 1")]
    m = make_media(sessions, on_change=lambda: changes.append(1))
    asyncio.run(m.refresh())
    asyncio.run(m.refresh())
    assert len(changes) == 1  # second refresh saw the same state

    props = sessions[0]._props
    assert props is not None
    props.title = "Song 2"
    asyncio.run(m.refresh())
    assert len(changes) == 2

    sessions.append(FakeSession("b"))
    asyncio.run(m.refresh())
    assert len(changes) == 3


# ---------------------------------------------------------------- Media._send


@pytest.mark.parametrize(
    "vk, call",
    [(PLAY_PAUSE, "toggle"), (NEXT, "next"), (PREV, "previous"), (STOP, "stop")],
)
def test_send_maps_each_key_to_its_action(vk: int, call: str) -> None:
    s = FakeSession("a")
    m = make_media([s])
    asyncio.run(m.refresh())
    asyncio.run(m._send("a", vk))
    assert s.calls == [call]


@pytest.mark.parametrize(
    "vk, call",
    [(NEXT, "fast_forward"), (PREV, "rewind"), (PLAY_PAUSE, "toggle"), (STOP, "stop")],
)
def test_send_with_seek_jumps_instead_of_skipping(vk: int, call: str) -> None:
    s = FakeSession("a")
    m = make_media([s])
    asyncio.run(m.refresh())
    asyncio.run(m._send("a", vk, seek=True))
    assert s.calls == [call]


def test_send_with_seek_falls_back_to_skip_when_app_cannot_seek() -> None:
    s = FakeSession("a", can_seek=False)
    m = make_media([s])
    asyncio.run(m.refresh())
    asyncio.run(m._send("a", NEXT, seek=True))
    asyncio.run(m._send("a", PREV, seek=True))
    assert s.calls == ["next", "previous"]


def test_refresh_records_current_session() -> None:
    a, b = FakeSession("a"), FakeSession("b")
    m = make_media([a, b], current=b)
    asyncio.run(m.refresh())
    assert m.current == "b"
    m.manager.get_current_session = lambda: None
    asyncio.run(m.refresh())
    assert m.current is None


def test_send_targets_playing_session_when_app_has_several() -> None:
    paused, playing = FakeSession("a"), FakeSession("a", playing=True)
    m = make_media([paused, playing])
    asyncio.run(m.refresh())
    asyncio.run(m._send("a", PLAY_PAUSE))
    assert not paused.calls and playing.calls == ["toggle"]


def test_send_falls_back_to_first_session_when_none_playing() -> None:
    first, second = FakeSession("a"), FakeSession("a")
    m = make_media([first, second])
    asyncio.run(m.refresh())
    asyncio.run(m._send("a", PLAY_PAUSE))
    assert first.calls == ["toggle"] and not second.calls


def test_send_to_unknown_app_does_nothing() -> None:
    s = FakeSession("a")
    m = make_media([s])
    asyncio.run(m.refresh())
    asyncio.run(m._send("missing", PLAY_PAUSE))
    assert not s.calls


def test_send_survives_session_errors() -> None:
    s = FakeSession("a")

    async def boom() -> Never:
        raise OSError("session went away")

    s.try_toggle_play_pause_async = boom
    m = make_media([s])
    asyncio.run(m.refresh())
    asyncio.run(m._send("a", PLAY_PAUSE))  # must not raise


# ---------------------------------------------------------------- App


def make_app(
    target: str | None,
    sessions: dict[str, list[object]] | None = None,
    titles: dict[str, str] | None = None,
) -> Any:
    """Build an App without the tray icon, threads, or hook."""
    app = cast(Any, mf.App.__new__(mf.App))
    app.cfg = copy.deepcopy(mf.DEFAULT_CONFIG)
    app.cfg["target"] = target
    app.audio_devices, app.audio_default, app.hotkey_error = [], None, None
    app.target_hotkey_error = None
    app._init_cycle()
    app.cfg["notify_sound"] = False  # tests must not beep
    app.osd = None
    app.media = SimpleNamespace(
        sessions=sessions or {},
        titles=titles or {},
        current=None,
        sent=[],
    )
    app.media.has = lambda a: bool(a) and a in app.media.sessions
    app.media.send = lambda aumid, vk, seek=False: app.media.sent.append((aumid, vk, seek))
    return app


def test_app_init_with_pinned_target_survives_first_refresh(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the first refresh fired _refresh_ui before App.media existed.

    With a pinned target, the menu builder touched self.media, raised, and the
    exception killed the media loop, so media keys were swallowed but never sent.
    """
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("target: Spotify.exe\n", encoding="utf-8")

    class StartingMedia(mf.Media):
        def start(self) -> None:  # simulate the first refresh finding sessions immediately
            self.sessions = cast(Any, {"Spotify.exe": [FakeSession("Spotify.exe")]})
            self.titles = {"Spotify.exe": "Artist - Song"}
            self.on_change()

    class FakeIcon:
        def __init__(self, name: str, icon: object, title: str, menu: Any) -> None:
            del name, icon, title  # pystray.Icon's signature; only the menu matters here
            self.menu = menu

        def update_menu(self) -> None:
            list(self.menu.items)  # build the menu, as pystray does

    monkeypatch.setattr(mf, "Media", StartingMedia)
    monkeypatch.setattr(mf, "MediaKeyHook", lambda **kw: None)
    monkeypatch.setattr(mf.pystray, "Icon", FakeIcon)
    monkeypatch.setattr(mf.audio, "HotkeyThread", lambda **kw: None)
    monkeypatch.setattr(mf.audio, "list_devices", lambda: [])
    monkeypatch.setattr(mf.audio, "get_default", lambda: None)
    monkeypatch.setattr(mf.App, "_poll_audio", lambda self: None)
    monkeypatch.setattr(mf.osd, "Osd", lambda: None)

    app = mf.App()
    assert app.media.has("Spotify.exe")
    assert app.icon.title == "Media keys → Spotify"
    assert not (config_dir / "error.log").exists()


def menu_labels(app: Any) -> list[str]:
    return [str(i.text) for i in app._menu_items() if i is not mf.pystray.Menu.SEPARATOR]


def test_menu_lists_running_apps_with_titles_and_missing_target() -> None:
    app = make_app(
        "Spotify.exe",
        sessions={"chrome": [object()]},
        titles={"chrome": "Artist - Song"},
    )
    assert menu_labels(app) == [
        "Windows default (no override)",
        "Chrome  —  Artist - Song",
        "Spotify  (not running)",
        "Next app",
        "Next/Prev jump instead of skip",
        "Audio switch",
        "Start with Windows",
        "Quit",
        f"MediaFocus {mf.__version__}",
    ]


def test_menu_shows_placeholder_when_nothing_is_open() -> None:
    labels = menu_labels(make_app(None))
    assert "(no media apps open)" in labels


def test_menu_truncates_long_labels() -> None:
    app = make_app(None, sessions={"chrome": [object()]}, titles={"chrome": "x" * 200})
    label = menu_labels(app)[1]
    assert len(label) == 70 and label.endswith("…")


def test_menu_radio_checks_follow_target() -> None:
    app = make_app("chrome", sessions={"chrome": [object()], "Spotify.exe": [object()]})
    items = [i for i in app._menu_items() if i is not mf.pystray.Menu.SEPARATOR]
    checked = {str(i.text): i.checked for i in items[:3]}
    assert checked == {
        "Windows default (no override)": False,
        "Chrome": True,
        "Spotify": False,
    }


def test_on_key_forwards_to_target() -> None:
    app = make_app("Spotify.exe", sessions={"Spotify.exe": [object()]})
    app._on_key(PLAY_PAUSE)
    assert app.media.sent == [("Spotify.exe", PLAY_PAUSE, False)]


def test_on_key_does_nothing_when_unpinned() -> None:
    app = make_app(None)
    app._on_key(PLAY_PAUSE)
    assert not app.media.sent


def test_on_key_seeks_in_pinned_seek_app() -> None:
    app = make_app(mf.WSA_AUMID, sessions={mf.WSA_AUMID: [object()]})
    app._on_key(NEXT)
    app._on_key(PLAY_PAUSE)
    assert app.media.sent == [(mf.WSA_AUMID, NEXT, True), (mf.WSA_AUMID, PLAY_PAUSE, True)]


@pytest.mark.parametrize("target", [None, "closed.exe"])
def test_route_takes_next_prev_for_current_seek_app(target: str | None) -> None:
    """Unpinned (or pinned app closed): Windows routes keys, except Next/Prev
    for a seek app that is Windows' current session."""
    app = make_app(target, sessions={mf.WSA_AUMID: [object()]})
    app.media.current = mf.WSA_AUMID
    assert app._route(NEXT) == mf.WSA_AUMID
    assert app._route(PREV) == mf.WSA_AUMID
    assert app._route(PLAY_PAUSE) is None
    app._on_key(PREV)
    assert app.media.sent == [(mf.WSA_AUMID, PREV, True)]


def test_route_leaves_current_non_seek_app_to_windows() -> None:
    app = make_app(None, sessions={"Plex.exe": [object()]})
    app.media.current = "Plex.exe"
    assert app._route(NEXT) is None


def test_route_prefers_pinned_app_over_current_seek_app() -> None:
    app = make_app("Plex.exe", sessions={"Plex.exe": [object()], mf.WSA_AUMID: [object()]})
    app.media.current = mf.WSA_AUMID
    assert app._route(NEXT) == "Plex.exe"
    app._on_key(NEXT)
    assert app.media.sent == [("Plex.exe", NEXT, False)]


@pytest.mark.usefixtures("config_dir")
def test_seek_menu_toggles_and_saves() -> None:
    app = make_app(None, sessions={"Plex.exe": [object()]})
    menu = visible(app._seek_menu())
    assert [(str(i.text), i.checked) for i in menu] == [
        ("Plex", False),
        ("Android apps  (not running)", True),
    ]
    menu[0](None)  # click Plex
    menu[1](None)  # click Android apps
    assert mf.load_config()["seek_apps"] == ["Plex.exe"]


def visible(menu: Any) -> list[Any]:
    return [i for i in menu.items if i is not mf.pystray.Menu.SEPARATOR]


def test_audio_menu_shows_devices_hotkey_and_current() -> None:
    app = make_app(None)
    fiio = mf.audio.Device("{f}", "Speakers (3- FiiO Q series)")
    spk = mf.audio.Device("{s}", "Speakers (High Definition Audio Device)")
    app.audio_devices, app.audio_default = [fiio, spk], "{f}"
    labels = [str(i.text) for i in visible(app._audio_menu())]
    assert labels[0] == "Swap now  (Alt+Insert)"
    assert "Device 1: Speakers (3- FiiO Q series)  ← current" in labels
    assert "Device 2: Speakers (High Definition Audio Device)" in labels
    assert "Hotkey: Alt+Insert" in labels


def test_audio_menu_marks_missing_device_and_hotkey_error() -> None:
    app = make_app(None)
    app.hotkey_error = "Alt+Insert: already used by another app"
    labels = [str(i.text) for i in visible(app._audio_menu())]
    assert "⚠ Hotkey not active: Alt+Insert: already used by another app" in labels
    assert "Device 1: FiiO  (not connected)" in labels


@pytest.mark.usefixtures("config_dir")
def test_set_audio_device_saves_id_and_name() -> None:
    app = make_app(None)
    app.icon = SimpleNamespace(update_menu=lambda: None)
    app._set_audio_device(1, mf.audio.Device("{s}", "Speakers"))
    assert mf.load_config()["audio_devices"][1] == {"id": "{s}", "name": "Speakers"}


def test_hotkey_submenu_includes_custom_hotkey() -> None:
    app = make_app(None)
    app.cfg["audio_hotkey"] = "ctrl+shift+f9"
    hotkey_item = next(i for i in visible(app._audio_menu()) if str(i.text).startswith("Hotkey:"))
    items = visible(hotkey_item.submenu)
    assert "Ctrl+Shift+F9" in [str(i.text) for i in items]
    assert [str(i.text) for i in items if i.checked] == ["Ctrl+Shift+F9"]


# ---------------------------------------------------------------- target cycling


def test_cycle_ring_without_history_uses_menu_order_then_windows_default() -> None:
    assert mf.cycle_ring("firefox", [], ["Plex", "firefox", "Spotify"]) == [
        "firefox",
        "Plex",
        "Spotify",
        None,
    ]


def test_cycle_ring_puts_most_recently_pinned_first() -> None:
    # Pinned Plex, then Windows default, then Spotify; firefox never pinned.
    mru = ["Spotify", None, "Plex"]
    assert mf.cycle_ring("Spotify", mru, ["Plex", "firefox", "Spotify"]) == [
        "Spotify",
        None,
        "Plex",
        "firefox",
    ]


def test_cycle_ring_drops_closed_apps_but_starts_from_a_closed_pin() -> None:
    assert mf.cycle_ring("gone", ["gone", "old", "Plex"], ["Plex"]) == ["gone", "Plex", None]


def test_cycle_ring_with_no_apps_is_just_windows_default() -> None:
    assert mf.cycle_ring(None, [], []) == [None]
    assert mf.cycle_ring(None, ["Plex"], []) == [None]


class FakeClock:
    """Stands in for time.monotonic so tests decide how far apart presses are."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    c = FakeClock()
    monkeypatch.setattr(mf.time, "monotonic", c)
    return c


def make_cycling_app(target: str | None, sessions: list[str]) -> Any:
    app = make_app(target, sessions={a: [object()] for a in sessions})
    app.notes = []
    app.osd = SimpleNamespace(show=app.notes.append)
    app.icon = SimpleNamespace(update_menu=lambda: None, icon=None, title="")
    app.media.has = lambda a: bool(a) and a in app.media.sessions
    return app


def press(app: Any, clock: FakeClock, after: float) -> str | None:
    """Press the cycle hotkey ``after`` seconds after the previous event; return the new pin."""
    clock.now += after
    app._cycle_target()
    return app.target


@pytest.mark.usefixtures("config_dir")
def test_cycle_target_pins_next_app_saves_and_notifies(clock: FakeClock) -> None:
    app = make_cycling_app("Plex.exe", ["Plex.exe", "Spotify.exe"])
    assert press(app, clock, 0) == "Spotify.exe"
    assert mf.load_config()["target"] == "Spotify.exe"
    assert app.notes == ["Media keys → Spotify"]
    assert press(app, clock, 0.5) is None
    assert app.notes[-1] == "Media keys: Windows default"
    assert press(app, clock, 0.5) == "Plex.exe"


@pytest.mark.usefixtures("config_dir")
def test_cycle_target_respects_notify_off(clock: FakeClock) -> None:
    app = make_cycling_app(None, ["Plex.exe"])
    app.cfg["target_notify"] = False
    assert press(app, clock, 0) == "Plex.exe" and not app.notes


@pytest.mark.usefixtures("config_dir")
def test_single_press_goes_back_to_previous_app(clock: FakeClock) -> None:
    """Like Alt+Tab: one press returns to the app pinned before this one."""
    app = make_cycling_app(None, ["Plex", "firefox", "Spotify"])
    app._set_target("Plex")  # from the tray menu
    clock.now += 60
    app._set_target("Spotify")
    assert press(app, clock, 60) == "Plex"
    assert press(app, clock, 30) == "Spotify"
    assert press(app, clock, 30) == "Plex"


@pytest.mark.usefixtures("config_dir")
def test_quick_presses_walk_down_the_recent_list(clock: FakeClock) -> None:
    app = make_cycling_app(None, ["Plex", "firefox", "Spotify"])
    app._set_target("Plex")
    app._set_target("Spotify")
    # Recent order: Spotify, Plex, Windows default (start), then firefox (never pinned).
    assert press(app, clock, 60) == "Plex"
    assert press(app, clock, 0.5) is None
    assert press(app, clock, 0.5) == "firefox"
    assert press(app, clock, 0.5) == "Spotify"
    assert press(app, clock, 0.5) == "Plex"


@pytest.mark.usefixtures("config_dir")
def test_pause_ends_the_attempt_and_next_press_starts_from_the_top(clock: FakeClock) -> None:
    app = make_cycling_app(None, ["Plex", "firefox", "Spotify"])
    app._set_target("Plex")
    app._set_target("Spotify")
    assert press(app, clock, 60) == "Plex"
    assert press(app, clock, 0.5) is None  # landed on Windows default; came from Spotify
    assert press(app, clock, 13) == "Spotify"  # new attempt: back where we came from
    assert press(app, clock, 13) is None


@pytest.mark.usefixtures("config_dir")
def test_fumbling_with_pauses_under_the_default_reset_time_is_one_attempt(
    clock: FakeClock,
) -> None:
    """Pauses of several seconds (e.g. checking a game) don't make a stop count as used."""
    app = make_cycling_app(None, ["Plex", "firefox", "Spotify"])
    app._set_target("Plex")
    app._set_target("Spotify")
    assert press(app, clock, 60) == "Plex"
    assert press(app, clock, 8) is None
    assert press(app, clock, 11) == "firefox"
    # Settled on firefox: after the reset time, one press goes back to Spotify.
    assert press(app, clock, 13) == "Spotify"


@pytest.mark.usefixtures("config_dir")
def test_reset_time_comes_from_config(clock: FakeClock) -> None:
    app = make_cycling_app(None, ["Plex", "firefox", "Spotify"])
    app.cfg["cycle_reset_seconds"] = 5.0
    app._set_target("Plex")
    app._set_target("Spotify")
    assert press(app, clock, 60) == "Plex"
    assert press(app, clock, 3) is None  # 3 s < 5 s: still the same attempt
    app.cfg["cycle_reset_seconds"] = 1.0
    assert press(app, clock, 3) == "Spotify"  # 3 s > 1 s: new attempt


@pytest.mark.usefixtures("config_dir")
def test_app_closing_mid_attempt_is_skipped(clock: FakeClock) -> None:
    app = make_cycling_app(None, ["Plex", "firefox", "Spotify"])
    app._set_target("Plex")
    app._set_target("Spotify")
    assert press(app, clock, 60) == "Plex"
    del app.media.sessions["firefox"]
    assert press(app, clock, 0.5) is None
    assert press(app, clock, 0.5) == "Spotify"


@pytest.mark.usefixtures("config_dir")
def test_menu_pick_ends_the_attempt(clock: FakeClock) -> None:
    app = make_cycling_app(None, ["Plex", "firefox", "Spotify"])
    app._set_target("Plex")
    app._set_target("Spotify")
    assert press(app, clock, 60) == "Plex"
    clock.now += 0.5
    app._set_target("firefox")
    # Within the reset time, but the menu pick started over: back to Plex.
    assert press(app, clock, 0.5) == "Plex"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("cycle_reset_seconds: 3.5\n", 3.5),
        ("cycle_reset_seconds: 4\n", 4.0),
        ("cycle_reset_seconds: -1\n", 12.0),
        ("cycle_reset_seconds: yes\n", 12.0),
        ("cycle_reset_seconds: soon\n", 12.0),
    ],
)
def test_load_config_cycle_reset_seconds(config_dir: Path, text: str, expected: float) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(text, encoding="utf-8")
    assert mf.load_config()["cycle_reset_seconds"] == expected


def test_next_app_menu_shows_hotkey_and_error() -> None:
    app = make_app(None)
    app.cfg["target_hotkey"] = "k56"
    app.target_hotkey_error = "K56: already used by another app"
    item = next(i for i in app._menu_items() if str(i.text) == "Next app")
    labels = [str(i.text) for i in visible(item.submenu)]
    assert labels[0] == "Next app now  (K56)"
    assert "⚠ Hotkey not active: K56: already used by another app" in labels
    assert "Hotkey: K56" in labels


# ---------------------------------------------------------------- hotkey feedback


def test_feedback_plays_sound_and_shows_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    sounds: list[int] = []
    monkeypatch.setattr(mf.osd, "play_sound", lambda: sounds.append(1))
    app = make_cycling_app(None, [])
    app.cfg["notify_sound"] = True
    app._feedback("Audio → FiiO")
    assert app.notes == ["Audio → FiiO"] and sounds == [1]


def test_feedback_falls_back_to_a_toast_without_the_popup() -> None:
    app = make_cycling_app(None, [])
    app.osd = None
    toasts: list[str] = []
    app.icon.notify = lambda msg, title: toasts.append(msg)
    app._feedback("Audio → FiiO")
    assert toasts == ["Audio → FiiO"]


def test_osd_sits_centered_above_the_taskbar() -> None:
    # 1920x1080 monitor at x=1920 with a 48 px taskbar, 200x40 popup, 96 DPI.
    assert mf.osd.place((1920, 0, 3840, 1032), (200, 40), 96) == (2780, 928)


# ---------------------------------------------------------------- app names


def test_pretty_name_uses_the_name_windows_registered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mf.appname, "shell_name", {"Vendor.Player_x!App": "Cool Player"}.get)
    assert mf.pretty_name("Vendor.Player_x!App") == "Cool Player"
    assert mf.pretty_name("Spotify.exe") == "Spotify"  # KNOWN_APPS still wins


def test_pretty_name_labels_anonymous_chromium_apps() -> None:
    assert mf.pretty_name("Chromium.Z2NVAA35CF3JFJCXYQJQQLKK2I") == "Chromium app"


def test_app_names_from_config_win() -> None:
    app = make_app(None)
    app.cfg["app_names"] = {"Chromium.Z2NVAA35CF3JFJCXYQJQQLKK2I": "Spotify"}
    assert app.app_name("Chromium.Z2NVAA35CF3JFJCXYQJQQLKK2I") == "Spotify"
    assert app.app_name("Plex.exe") == "Plex"


def test_load_config_reads_app_names_and_drops_bad_entries(config_dir: Path) -> None:
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        "app_names:\n  Chromium.ABC: ' Spotify '\n  Other.App: 5\n  Empty.App: ''\n",
        encoding="utf-8",
    )
    assert mf.load_config()["app_names"] == {"Chromium.ABC": "Spotify"}


def test_saved_config_lists_open_app_ids(config_dir: Path) -> None:
    mf.save_config(mf.load_config(), {"Chromium.ABC": "Chromium app"})
    text = (config_dir / "config.yaml").read_text(encoding="utf-8")
    assert "#   Chromium.ABC   (Chromium app)" in text
    assert mf.load_config() == mf.DEFAULT_CONFIG  # the list is only a comment
