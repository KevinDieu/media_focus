"""Media Focus: pin keyboard media keys to one specific app.

Tray app. Intercepts Play/Pause, Next, Previous, Stop with a low-level keyboard
hook and sends them straight to the chosen app's Windows media session
(GlobalSystemMediaTransportControls), bypassing Windows' own "current session"
guess. If the pinned app has no media session open, the key passes through to
Windows as usual.

For apps listed in ``seek_apps`` (Android apps such as Audible, by default),
Next/Previous jump forward/back instead of skipping a track or chapter, whether
the app is pinned or is just Windows' current media session.

A global hotkey cycles the pinned app through the open media apps and Windows'
default, most recently pinned first (like Alt+Tab). Another swaps the default audio output between two devices; see
:mod:`audio_switch`.

Threads:
    main     -- pystray's tray icon and menu (Win32 message loop).
    hook     -- the low-level keyboard hook and its own message loop.
    asyncio  -- all WinRT media-session calls, owned by :class:`Media`.
    hotkey   -- RegisterHotKey message loops, one per hotkey (target cycle,
                audio swap).
    osd      -- the on-screen popup window for hotkey feedback; see :mod:`osd`.
    audio-*  -- device-list polling, and a short-lived worker per swap.

Run with pythonw.exe (or the packaged MediaFocus.exe) to avoid a console window.
"""

import asyncio
import copy
import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import winreg
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Literal, TypedDict

import pystray
import yaml
from PIL import Image, ImageDraw
from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSession as Session,
)
from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
)
from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status,
)

import appname
import audio_switch as audio
import osd
from audio_switch import DeviceSpec
from winapi import HOOKPROC, kernel32, user32

__version__ = "1.7.1"  # semver; see CHANGELOG.md

APP_NAME = "MediaFocus"
DATA_DIR = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
CONFIG_PATH = DATA_DIR / "config.yaml"
LEGACY_CONFIG_PATH = DATA_DIR / "config.json"
"""Config file used before 1.2.0; migrated to :data:`CONFIG_PATH` on first load."""
LOG_PATH = DATA_DIR / "error.log"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3
MEDIA_KEYS: frozenset[int] = frozenset(
    {
        VK_MEDIA_NEXT_TRACK,
        VK_MEDIA_PREV_TRACK,
        VK_MEDIA_STOP,
        VK_MEDIA_PLAY_PAUSE,
    }
)
SEEK_KEYS: frozenset[int] = frozenset({VK_MEDIA_NEXT_TRACK, VK_MEDIA_PREV_TRACK})
"""Keys that jump forward/back instead of skipping in a ``seek_apps`` app."""

WSA_AUMID = "MicrosoftCorporationII.WindowsSubsystemForAndroid_8wekyb3d8bbwe!App"

# Friendly names for AppUserModelIDs that aren't self-explanatory.
KNOWN_APPS: dict[str, str] = {
    "308046B0AF4A39CB": "Firefox",
    "chrome": "Chrome",
    "msedge": "Edge",
    "Spotify.exe": "Spotify",
    "Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic": "Media Player",
    "Microsoft.ZuneVideo_8wekyb3d8bbwe!Microsoft.ZuneVideo": "Movies & TV",
    # All Android apps share the subsystem's single session ID.
    WSA_AUMID: "Android apps",
}


CHROMIUM_USER_ID = re.compile(r"Chromium\.[A-Z2-7]{26}")
"""The ID Chromium gives any unbranded Chromium-based app (Spotify, for one): "Chromium."
plus a code derived from the Windows user, not the app, so it can't say which app it is."""


def pretty_name(aumid: str) -> str:
    """Turn an AppUserModelID into a short, human-readable app name.

    In order: :data:`KNOWN_APPS`; the name Windows has registered for the ID
    (see :mod:`appname`); "Chromium app" for :data:`CHROMIUM_USER_ID`; then
    heuristics: ``"Spotify.exe"`` -> ``"Spotify"``, and for packaged apps of
    the form ``"Publisher.App_hash!AppId"`` the most meaningful segment.
    Names set in config (``app_names``) win over all of these; see
    :meth:`App.app_name`.

    Args:
        aumid: The session's ``source_app_user_model_id``.

    Returns:
        A display name for menus and tooltips.
    """
    if aumid in KNOWN_APPS:
        return KNOWN_APPS[aumid]
    registered = appname.shell_name(aumid)
    if registered:
        return registered
    if CHROMIUM_USER_ID.fullmatch(aumid):
        return "Chromium app"
    name = aumid.split("!")[-1]  # packaged apps: Package_hash!AppId
    if name.lower().endswith(".exe"):
        name = name[:-4]
    return name.split(".")[-1] if "_" not in name else name.split("_")[0]


def log_exception(context: str, exc_info: tuple | None = None) -> None:
    """Append a timestamped traceback to :data:`LOG_PATH` (and stderr, if any).

    Args:
        context: One-line description of what failed.
        exc_info: ``(type, value, traceback)``; defaults to the exception
            currently being handled.
    """
    exc_type, exc, tb = exc_info or sys.exc_info()
    log_message(context + "\n" + "".join(traceback.format_exception(exc_type, exc, tb)).rstrip())


def log_message(message: str) -> None:
    """Append a timestamped line to :data:`LOG_PATH` (and stderr, if any)."""
    text = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n"
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        pass
    if sys.stderr:  # None under pythonw / the windowed exe
        sys.stderr.write(text)


# ---------------------------------------------------------------- config


class Config(TypedDict):
    """Persisted settings, stored as YAML at :data:`CONFIG_PATH`."""

    target: str | None
    """AppUserModelID of the pinned app, or ``None`` for Windows' default routing."""
    target_hotkey: str | None
    """Hotkey that pins the next media app (see :func:`next_target`); ``None`` disables it."""
    target_notify: bool
    """Show a notification after each target change made with the hotkey."""
    cycle_reset_seconds: float
    """Presses of ``target_hotkey`` closer together than this are one walk down the
    recent list; after a longer pause the next press starts from the top again."""
    audio_hotkey: str | None
    """Hotkey that swaps the audio output, e.g. ``"alt+insert"``; ``None`` disables it."""
    audio_devices: list[DeviceSpec]
    """The two playback devices the hotkey swaps between."""
    audio_notify: bool
    """Show a notification after each swap."""
    notify_sound: bool
    """Play Windows' notification sound with each hotkey notification."""
    app_names: dict[str, str]
    """AppUserModelID -> the name to show for it, for apps whose ID says nothing useful."""
    seek_apps: list[str]
    """AppUserModelIDs whose Next/Previous keys jump forward/back (the app's own
    jump length, set in the app) instead of skipping track or chapter."""


DEFAULT_CONFIG: Config = {
    "target": None,
    "target_hotkey": None,
    "target_notify": True,
    # Long enough to fumble through the list mid-game without each stop counting as used.
    "cycle_reset_seconds": 12.0,
    "audio_hotkey": "alt+insert",
    "audio_devices": [
        {"name": "FiiO"},
        {"name": "Speakers (High Definition Audio Device)"},
    ],
    "audio_notify": True,
    "notify_sound": True,
    "app_names": {},
    # Audible in Windows Subsystem for Android: Next/Previous would skip whole chapters.
    "seek_apps": [WSA_AUMID],
}

HotkeySetting = Literal["target_hotkey", "audio_hotkey"]
"""Config keys that hold a hotkey."""

# Offered in the tray menu; any other hotkey can be typed into config.yaml.
HOTKEY_PRESETS = (
    "k45",
    "k56",
    "alt+insert",
    "ctrl+alt+insert",
    "alt+home",
    "alt+end",
    "alt+pageup",
    "ctrl+alt+a",
    "ctrl+shift+f12",
)


CONFIG_HEADER = """\
# MediaFocus settings. Edit, save, then choose "Reload config.yaml" in the tray menu.
#
# target:        app the media keys are pinned to (pick it from the tray menu),
#                or null for Windows' default routing.
# target_hotkey: pins another open media app (or Windows default), most recently
#                pinned first, like Alt+Tab. Same format as audio_hotkey.
# target_notify: show a popup after each target_hotkey press (true/false).
# cycle_reset_seconds: presses of target_hotkey closer together than this walk on
#                down the list. An app only counts as used once you've stayed on
#                it this long; then the next press starts from the top again
#                (the app you were on before). Default 12.
# audio_hotkey:  swaps the audio output, e.g. alt+insert, ctrl+alt+f12, win+shift+a.
#                Modifiers: ctrl alt shift win. Keys: a-z 0-9 f1-f24 insert delete
#                home end pageup pagedown up down left right num0-num9 pause
#                scrolllock space, punctuation, and the keys keyboard remapping
#                apps (e.g. AULA) call k45 and k56. null (or off) disables it.
# audio_devices: the two playback devices to swap between. Each has an id (the tray
#                menu fills it in) and/or a name; a partial name like "FiiO" is enough.
# audio_notify:  show a popup after each swap (true/false).
# notify_sound:  play Windows' notification sound with those popups (true/false).
# app_names:     names to show for apps whose ID is unhelpful, as  app ID: name.
#                e.g.  Chromium.Z2NVAA35CF3JFJCXYQJQQLKK2I: Spotify
#                "Edit config.yaml…" in the tray lists the IDs of the apps open now.
# seek_apps:     app IDs whose Next/Previous keys jump forward/back (the app's own
#                jump length) instead of skipping track or chapter. [] for none.

"""


def load_config() -> Config:
    """Read the saved config, filling in defaults for anything missing.

    A missing or corrupt file gives the defaults. Keys of the wrong type are
    replaced by their defaults too, so a hand-edit typo can't crash the app.
    A pre-1.2 ``config.json`` is converted to ``config.yaml`` (and renamed to
    ``config.json.bak``) the first time it's found.
    """
    if not CONFIG_PATH.exists() and LEGACY_CONFIG_PATH.exists():
        return _migrate_legacy_config()
    try:
        saved = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    except OSError:
        saved = None
    except yaml.YAMLError:
        log_exception(f"{CONFIG_PATH} isn't valid YAML; using defaults")
        saved = None
    return _merge_config(saved)


def _migrate_legacy_config() -> Config:
    """Convert ``config.json`` to ``config.yaml``, keeping the old file as ``.bak``."""
    try:
        saved = json.loads(LEGACY_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = None
    cfg = _merge_config(saved)
    try:
        save_config(cfg)
        LEGACY_CONFIG_PATH.replace(LEGACY_CONFIG_PATH.with_name("config.json.bak"))
    except OSError:
        log_exception("Migrating config.json to config.yaml failed")
    return cfg


def _merge_config(saved: object) -> Config:
    """Overlay the valid keys of a parsed config file onto the defaults."""
    cfg: Config = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(saved, dict):
        return cfg
    if isinstance(saved.get("target"), str):
        cfg["target"] = saved["target"]
    hotkey_keys: tuple[HotkeySetting, ...] = ("target_hotkey", "audio_hotkey")
    for key in hotkey_keys:
        if key in saved:
            hk = saved[key]
            if hk is None or hk is False:  # YAML reads a bare `off` / `no` as False
                cfg[key] = None
            elif isinstance(hk, str):
                cfg[key] = hk.strip() or None
    notify_keys: tuple[Literal["target_notify", "audio_notify", "notify_sound"], ...] = (
        "target_notify",
        "audio_notify",
        "notify_sound",
    )
    for key in notify_keys:
        if isinstance(saved.get(key), bool):
            cfg[key] = saved[key]
    reset = saved.get("cycle_reset_seconds")
    # bool is an int subclass: `yes` must not read as 1 second.
    if isinstance(reset, int | float) and not isinstance(reset, bool) and reset > 0:
        cfg["cycle_reset_seconds"] = float(reset)
    names = saved.get("app_names")
    if isinstance(names, dict):
        cfg["app_names"] = {
            str(k): str(v).strip() for k, v in names.items() if isinstance(v, str) and v.strip()
        }
    seek = saved.get("seek_apps")
    if seek is None and "seek_apps" in saved:  # a bare `seek_apps:` means none
        cfg["seek_apps"] = []
    elif isinstance(seek, list):
        cfg["seek_apps"] = [s.strip() for s in seek if isinstance(s, str) and s.strip()]
    devices = saved.get("audio_devices")
    if isinstance(devices, list):
        specs = [_device_spec(d) for d in devices[:2]]
        cfg["audio_devices"] = (specs + [DeviceSpec(), DeviceSpec()])[:2]
    return cfg


def _device_spec(raw: object) -> DeviceSpec:
    """Clean up one ``audio_devices`` entry: a plain string means a device name."""
    if isinstance(raw, str):
        return DeviceSpec(name=raw)
    spec = DeviceSpec()
    if isinstance(raw, dict):
        if isinstance(raw.get("id"), str):
            spec["id"] = raw["id"]
        if isinstance(raw.get("name"), str):
            spec["name"] = raw["name"]
    return spec


def save_config(cfg: Config, open_apps: dict[str, str] | None = None) -> None:
    """Write the config to disk as commented YAML, creating the data directory if needed.

    Args:
        cfg: The settings.
        open_apps: App ID -> display name of the apps with media open now. Listed
            in a comment, so the IDs can be copied into ``app_names``.
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    header = CONFIG_HEADER
    if open_apps:
        lines = "".join(f"#   {aumid}   ({name})\n" for aumid, name in open_apps.items())
        header += f"# Apps with media open when this file was saved:\n{lines}\n"
    body = yaml.safe_dump(dict(cfg), sort_keys=False, allow_unicode=True, width=1000)
    CONFIG_PATH.write_text(header + body, encoding="utf-8")


# ---------------------------------------------------------------- autostart


def autostart_command() -> str:
    """Build the command line that the login Run key should execute.

    For the packaged exe this is just the exe itself. When running as a
    script, it prefers ``pythonw.exe`` next to the current interpreter so no
    console window appears at login.
    """
    if getattr(sys, "frozen", False):  # packaged MediaFocus.exe
        return f'"{Path(sys.executable).resolve()}"'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else exe}" "{Path(__file__).resolve()}"'


def autostart_enabled() -> bool:
    """Return whether a MediaFocus entry exists in the current user's Run key."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    """Add or remove the MediaFocus entry in ``HKCU\\...\\Run``.

    Args:
        enabled: ``True`` to start at login, ``False`` to stop doing so.
    """
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except OSError:
                pass


# ---------------------------------------------------------------- media sessions


class Media:
    """Owns the asyncio loop and a cached snapshot of Windows media sessions.

    All WinRT calls run on a private asyncio thread. Other threads read the
    cached :attr:`sessions` dict (cheap and non-blocking, which the keyboard
    hook needs) and submit work with :meth:`send`.

    Attributes:
        sessions: AppUserModelID -> sessions for that app. One app can own
            several sessions (e.g. multiple browser tabs).
        titles: AppUserModelID -> ``"Artist - Title"`` of what it's playing,
            preferring a session that is currently playing.
        current: AppUserModelID of Windows' current session (the one an
            un-intercepted media key goes to), or ``None``.
    """

    def __init__(self, on_change: Callable[[], None]) -> None:
        """Set up empty state. Nothing runs, and ``on_change`` is never called,
        until :meth:`start`, so the owner can finish storing this object first.

        Args:
            on_change: Called after a refresh whenever the set of apps or their
                titles changed. Runs on the asyncio thread; exceptions it raises
                are logged, not propagated.
        """
        self.on_change = on_change
        self.loop = asyncio.new_event_loop()
        self.manager: SessionManager | None = None
        self.sessions: dict[str, list[Session]] = {}
        self.titles: dict[str, str] = {}
        self.current: str | None = None
        self._ready = threading.Event()

    def start(self) -> None:
        """Start the asyncio thread and wait (up to 10 s) for the first refresh."""
        threading.Thread(target=self._run, name="media-asyncio", daemon=True).start()
        self._ready.wait(10)

    def _run(self) -> None:
        """Thread entry point: initialize, signal readiness, run the loop forever.

        The loop keeps running even if initialization fails, so :meth:`send`
        never hands work to a dead loop.
        """
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._init())
        except Exception:  # keep the loop alive
            log_exception("Media initialization failed")
        finally:
            self._ready.set()
        self.loop.run_forever()

    async def _init(self) -> None:
        """Get the session manager, subscribe to changes, and start polling."""
        self.manager = await SessionManager.request_async()
        # WinRT fires this on a thread-pool thread; hop back onto our loop.
        self.manager.add_sessions_changed(
            lambda *_: self.loop.call_soon_threadsafe(self._schedule_refresh)
        )
        self.manager.add_current_session_changed(
            lambda *_: self.loop.call_soon_threadsafe(self._schedule_refresh)
        )
        await self.refresh()
        self.loop.create_task(self._poll())

    def _schedule_refresh(self) -> None:
        """Queue a :meth:`refresh` on the loop (must be called on the loop thread)."""
        self.loop.create_task(self.refresh())

    async def _poll(self) -> None:
        """Refresh every 3 s to catch track/title changes.

        Sessions appearing or disappearing also arrive via the
        ``sessions_changed`` event; this loop covers everything else.
        """
        while True:
            await asyncio.sleep(3)
            await self.refresh()

    async def refresh(self) -> None:
        """Rebuild :attr:`sessions` and :attr:`titles` from the session manager.

        Calls :attr:`on_change` if the set of apps or any title changed.
        """
        assert self.manager is not None
        sessions: dict[str, list[Session]] = {}
        titles: dict[str, str] = {}
        for s in self.manager.get_sessions():
            aumid = s.source_app_user_model_id
            sessions.setdefault(aumid, []).append(s)
            try:
                p = await s.try_get_media_properties_async()
                if p is None:
                    continue
                t = " - ".join(x for x in (p.artist, p.title) if x)
                if t and (aumid not in titles or self._playing(s)):
                    titles[aumid] = t
            except Exception:  # a title is optional
                pass
        try:
            cur = self.manager.get_current_session()
            self.current = cur.source_app_user_model_id if cur else None
        except Exception:  # only used for seek_apps routing; keep the rest working
            self.current = None
        changed = (sessions.keys() != self.sessions.keys()) or titles != self.titles
        self.sessions, self.titles = sessions, titles
        if changed:
            try:
                self.on_change()
            # A UI error must never take down the media loop.
            except Exception:
                log_exception("on_change callback failed")

    @staticmethod
    def _playing(s: Session) -> bool:
        """Return whether a session is currently playing (``False`` on any error)."""
        try:
            return s.get_playback_info().playback_status == Status.PLAYING
        except Exception:  # closing session
            return False

    def has(self, aumid: str | None) -> bool:
        """Return whether ``aumid`` currently has at least one media session.

        Safe to call from any thread; reads only the cached snapshot.
        """
        return bool(aumid) and aumid in self.sessions

    def send(self, aumid: str, vk: int, seek: bool = False) -> None:
        """Asynchronously deliver a media key to an app. Returns immediately.

        Args:
            aumid: Target app's AppUserModelID.
            vk: One of the ``VK_MEDIA_*`` virtual-key codes.
            seek: Turn Next/Previous into fast-forward/rewind (a jump of the
                app's own length) where the session supports them.
        """
        asyncio.run_coroutine_threadsafe(self._send(aumid, vk, seek), self.loop)

    async def _send(self, aumid: str, vk: int, seek: bool = False) -> None:
        """Perform the media action for ``vk`` on ``aumid``'s session, then refresh."""
        group = self.sessions.get(aumid) or []
        if not group:
            return
        # Several sessions can share one app id (e.g. browser tabs): act on the playing one.
        s = next((x for x in group if self._playing(x)), group[0])
        try:
            if vk == VK_MEDIA_PLAY_PAUSE:
                await s.try_toggle_play_pause_async()
            elif vk == VK_MEDIA_NEXT_TRACK:
                if seek and s.get_playback_info().controls.is_fast_forward_enabled:
                    await s.try_fast_forward_async()
                else:
                    await s.try_skip_next_async()
            elif vk == VK_MEDIA_PREV_TRACK:
                if seek and s.get_playback_info().controls.is_rewind_enabled:
                    await s.try_rewind_async()
                else:
                    await s.try_skip_previous_async()
            elif vk == VK_MEDIA_STOP:
                await s.try_stop_async()
        except Exception:  # app may have quit
            pass
        await self.refresh()


# ---------------------------------------------------------------- keyboard hook

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105


class KBDLLHOOKSTRUCT(ctypes.Structure):
    """Win32 ``KBDLLHOOKSTRUCT``: the key event a low-level keyboard hook receives."""

    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MediaKeyHook:
    """System-wide low-level keyboard hook that can swallow media keys.

    Runs on its own thread with its own message loop (a ``WH_KEYBOARD_LL``
    hook is only called while its installing thread pumps messages). Windows
    silently removes hooks that respond too slowly, so the callback must not
    block: it only consults ``should_capture`` and hands off to ``on_key``.
    """

    def __init__(
        self,
        should_capture: Callable[[int], bool],
        on_key: Callable[[int], None],
    ) -> None:
        """Install the hook on a new daemon thread.

        Args:
            should_capture: Given a ``VK_MEDIA_*`` code, return ``True`` to
                swallow the key. Must be fast and non-blocking.
            on_key: Called with the code of each swallowed key-down. Must be
                fast; schedule real work elsewhere.
        """
        self.should_capture = should_capture
        self.on_key = on_key
        self._swallowed: set[int] = set()  # keys whose keydown we ate, so we eat the keyup too
        self._proc = HOOKPROC(self._callback)  # keep a reference so ctypes doesn't free it
        threading.Thread(target=self._run, daemon=True).start()

    def _callback(self, code: int, wparam: int, lparam: int) -> int:
        """``LowLevelKeyboardProc``: decide whether to swallow each key event.

        Args:
            code: Hook code; only ``0`` (``HC_ACTION``) may be processed.
            wparam: The keyboard message (``WM_KEYDOWN``, ``WM_KEYUP``, ...).
            lparam: Pointer to a :class:`KBDLLHOOKSTRUCT`.

        Returns:
            ``1`` to swallow the event, otherwise the next hook's result.
        """
        if code == 0:
            vk = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents.vkCode
            if vk in MEDIA_KEYS:
                if wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                    if self.should_capture(vk):
                        self._swallowed.add(vk)
                        self.on_key(vk)
                        return 1
                elif wparam in (WM_KEYUP, WM_SYSKEYUP) and vk in self._swallowed:
                    self._swallowed.discard(vk)
                    return 1
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _run(self) -> None:
        """Thread entry point: install the hook, then pump messages forever."""
        hook = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._proc, kernel32.GetModuleHandleW(None), 0
        )
        if not hook:
            raise ctypes.WinError(ctypes.get_last_error())
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


# ---------------------------------------------------------------- tray


def make_icon(active: bool) -> Image.Image:
    """Draw the tray icon: a play triangle, green when routing is active, else gray."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill=(46, 160, 67) if active else (110, 110, 110))
    d.polygon([(24, 16), (24, 48), (50, 32)], fill="white")
    return img


def bind(fn: Callable[..., object], *args: object) -> Callable[..., object]:
    """``fn(*args)`` as a menu callback: ignores whatever pystray passes.

    pystray calls actions with ``(icon, item)`` and ``checked`` with ``(item)``;
    binding the arguments now also avoids the late-binding trap in loops.
    """
    return lambda *_: fn(*args)


def touch(mru: list[str | None], target: str | None) -> list[str | None]:
    """``mru`` with ``target`` moved (or added) to the front."""
    return [target, *(m for m in mru if m != target)]


def cycle_ring(current: str | None, mru: list[str | None], apps: list[str]) -> list[str | None]:
    """The order the cycle hotkey steps through, starting at ``current``.

    ``current`` first, then the rest by when they were last pinned (``mru``,
    most recent first), then apps never pinned in ``apps`` (menu) order, then
    Windows default (``None``) if it hasn't been pinned yet. Apps that aren't in
    ``apps`` (they closed) are dropped, except ``current``, so a closed pin
    still moves on to the next one.
    """
    ring: list[str | None] = [current]
    for t in (*mru, *apps, None):
        if t not in ring and (t is None or t in apps):
            ring.append(t)
    return ring


class App:  # it's the wiring hub
    """Wires together config, the media-session cache, the key hook and the tray."""

    def __init__(self) -> None:
        """Load config, start the media and hook threads, and build the tray icon."""
        self.cfg: Config = load_config()
        # Everything the menu builder reads must exist before anything can
        # trigger a menu rebuild (the first media refresh does).
        self.audio_devices: list[audio.Device] = []
        self.audio_default: str | None = None
        self.hotkey_error: str | None = None
        self.target_hotkey_error: str | None = None
        self._init_cycle()
        self.icon = pystray.Icon(
            APP_NAME, make_icon(False), APP_NAME, pystray.Menu(self._menu_items)
        )
        self.media = Media(on_change=self._refresh_ui)
        # Start only after self.media is assigned: the first refresh calls
        # _refresh_ui, which reads self.media.
        self.media.start()
        try:
            self.osd: osd.Osd | None = osd.Osd()
        except OSError:
            log_exception("On-screen popup unavailable; using Windows notifications")
            self.osd = None
        self.hook = MediaKeyHook(
            should_capture=lambda vk: self._route(vk) is not None,
            on_key=self._on_key,
        )
        # Audio output switching.
        self.toggler = audio.AudioToggler(
            get_pair=lambda: self.cfg["audio_devices"],
            on_result=self._on_audio_result,
        )
        self._poll_audio_once()
        self.hotkeys = audio.HotkeyThread(
            get_hotkey=lambda: self.cfg["audio_hotkey"],
            on_press=self.toggler.toggle_async,
            on_status=self._on_hotkey_status,
        )
        self.target_hotkeys = audio.HotkeyThread(
            get_hotkey=lambda: self.cfg["target_hotkey"],
            on_press=self._cycle_target,
            on_status=self._on_target_hotkey_status,
        )
        threading.Thread(target=self._poll_audio, name="audio-poll", daemon=True).start()
        self._refresh_ui()

    # ------------------------------------------------------------ audio switching

    def _poll_audio_once(self) -> None:
        """Re-read the playback device list and default; update the menu if they changed."""
        try:
            devices, default = audio.list_devices(), audio.get_default()
        except OSError:
            log_exception("Listing audio devices failed")
            return
        if devices != self.audio_devices or default != self.audio_default:
            self.audio_devices, self.audio_default = devices, default
            self.icon.update_menu()

    def _poll_audio(self) -> None:
        """Keep the device list fresh for the menu (devices come and go, e.g. USB DACs)."""
        while True:
            time.sleep(5)
            self._poll_audio_once()

    def _on_audio_result(self, message: str) -> None:
        """After a swap attempt: refresh the menu's checkmarks and maybe notify."""
        self._poll_audio_once()
        if self.cfg["audio_notify"]:
            self._feedback(message)

    def _feedback(self, message: str) -> None:
        """Hotkey feedback: the on-screen popup (a toast if it's unavailable) and a sound.

        The popup replaces its text at once, so pressing a hotkey repeatedly
        shows the latest result instead of a queue of slow toasts.
        """
        if self.cfg["notify_sound"]:
            osd.play_sound()
        if self.osd:
            self.osd.show(message)
            return
        try:
            self.icon.notify(message, APP_NAME)
        except Exception:  # a toast is optional
            log_exception("Notification failed")

    def _on_hotkey_status(self, error: str | None) -> None:
        """Record whether the hotkey registered, and tell the user if it didn't."""
        self.hotkey_error = error
        if error:
            log_message(f"Audio hotkey not registered: {error}")
            try:
                self.icon.notify(f"Audio hotkey not active. {error}", APP_NAME)
            except Exception:  # a toast is optional
                pass
        self.icon.update_menu()

    def _set_audio_device(self, slot: int, dev: audio.Device) -> None:
        """Assign ``dev`` to audio-switch slot 0 or 1 and save."""
        self.cfg["audio_devices"][slot] = DeviceSpec(id=dev.id, name=dev.name)
        save_config(self.cfg)
        self.icon.update_menu()

    def _set_hotkey(self, hotkey: str | None) -> None:
        """Change (or with ``None``, disable) the swap hotkey, save, and re-register it."""
        self.cfg["audio_hotkey"] = hotkey
        save_config(self.cfg)
        self.hotkeys.reregister()

    def _toggle_notify(self) -> None:
        self.cfg["audio_notify"] = not self.cfg["audio_notify"]
        save_config(self.cfg)

    def _open_config(self) -> None:
        """Open config.yaml in Notepad, saving the current settings first so it exists.

        The saved file lists the IDs of the open media apps, for ``app_names``.
        """
        save_config(self.cfg, {a: self.app_name(a) for a in self.media.sessions})
        # Fire and forget: Notepad outlives this call.
        subprocess.Popen(["notepad.exe", str(CONFIG_PATH)])

    def _reload_config(self) -> None:
        """Re-read config.yaml after a hand edit and apply it."""
        self.cfg = load_config()
        self.hotkeys.reregister()
        self.target_hotkeys.reregister()
        self._refresh_ui()

    def _hotkey_is(self, key: HotkeySetting, hotkey: str | None) -> bool:
        return self.cfg[key] == hotkey

    def _hotkey_menu(
        self, key: HotkeySetting, set_hotkey: Callable[[str | None], None]
    ) -> pystray.Menu:
        """Hotkey picker for config key ``key``: presets, the current custom one, Disabled."""
        current = self.cfg[key]
        presets = list(HOTKEY_PRESETS)
        if current and current not in presets:
            presets.append(current)
        return pystray.Menu(
            *[
                pystray.MenuItem(
                    audio.format_hotkey(p),
                    bind(set_hotkey, p),
                    checked=bind(self._hotkey_is, key, p),
                    radio=True,
                )
                for p in presets
            ],
            pystray.MenuItem(
                "Disabled",
                bind(set_hotkey, None),
                checked=bind(self._hotkey_is, key, None),
                radio=True,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Other: edit config.yaml…", self._open_config),
        )

    def _audio_menu(self) -> pystray.Menu:
        """The "Audio switch" submenu: swap now, the two devices, hotkey, options."""
        hk = self.cfg["audio_hotkey"]
        hk_label = audio.format_hotkey(hk) if hk else "no hotkey"
        items: list[pystray.MenuItem] = [
            pystray.MenuItem(f"Swap now  ({hk_label})", self._swap_now),
        ]
        if self.hotkey_error:
            items.append(
                pystray.MenuItem(f"⚠ Hotkey not active: {self.hotkey_error}", None, enabled=False)
            )
        items.append(pystray.Menu.SEPARATOR)
        for slot in (0, 1):
            items.append(self._device_slot_menu(slot))
        items += [
            pystray.MenuItem(
                f"Hotkey: {hk_label}", self._hotkey_menu("audio_hotkey", self._set_hotkey)
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Notify on swap",
                self._toggle_notify,
                checked=bind(self._flag, "audio_notify"),
            ),
            pystray.MenuItem("Edit config.yaml…", self._open_config),
            pystray.MenuItem("Reload config.yaml", self._reload_config),
        ]
        return pystray.Menu(*items)

    def _device_slot_menu(self, slot: int) -> pystray.MenuItem:
        """Submenu choosing which playback device fills swap slot ``slot``."""
        spec = self.cfg["audio_devices"][slot]
        chosen = audio.resolve(spec, self.audio_devices)  # type: ignore[arg-type]
        if chosen:
            title = chosen.name
        elif spec.get("name") or spec.get("id"):
            title = f"{spec.get('name') or spec.get('id')}  (not connected)"
        else:
            title = "(not set)"
        if chosen and chosen.id == self.audio_default:
            title += "  ← current"
        entries = [
            pystray.MenuItem(
                d.name + ("  ← current" if d.id == self.audio_default else ""),
                bind(self._set_audio_device, slot, d),
                checked=bind(lambda d: chosen is not None and chosen.id == d.id, d),
                radio=True,
            )
            for d in self.audio_devices
        ] or [pystray.MenuItem("(no playback devices)", None, enabled=False)]
        return pystray.MenuItem(f"Device {slot + 1}: {title}", pystray.Menu(*entries))

    def _route(self, vk: int) -> str | None:
        """The app a media key should be sent to by MediaFocus, or ``None`` to let it pass.

        The pinned app, if it has a session. Otherwise Windows routes the key
        itself, except Next/Previous for a ``seek_apps`` app that is Windows'
        current session: those are intercepted so they can jump instead of skip.
        Called on the hook thread, so it reads only cached state.
        """
        if self.media.has(self.target):
            return self.target
        current = self.media.current
        if vk in SEEK_KEYS and current in self.cfg["seek_apps"] and self.media.has(current):
            return current
        return None

    def _on_key(self, vk: int) -> None:
        """Forward a swallowed media key to its app (called on the hook thread)."""
        aumid = self._route(vk)  # re-check: the target may have changed since should_capture
        if aumid is not None:
            self.media.send(aumid, vk, seek=aumid in self.cfg["seek_apps"])

    @property
    def target(self) -> str | None:
        """AppUserModelID of the pinned app, or ``None`` for Windows' default."""
        return self.cfg.get("target")

    def _set_target(self, aumid: str | None) -> None:
        """Pin media keys to ``aumid`` (``None`` to unpin) from the menu.

        Puts it at the top of the recent list and ends any cycle-hotkey attempt.
        """
        self._mru = touch(touch(self._mru, self.target), aumid)
        self._cycle_ring = []
        self._pin(aumid)

    def _pin(self, aumid: str | None) -> None:
        """Pin media keys to ``aumid`` (``None`` to unpin), save, and update the UI."""
        self.cfg["target"] = aumid
        save_config(self.cfg)
        self._refresh_ui()

    def _apps(self) -> list[str]:
        """Apps the menu lists, in menu order: every app with a media session,
        plus the pinned app if it isn't running."""
        apps = list(self.media.sessions)
        if self.target and self.target not in apps:
            apps.append(self.target)
        return apps

    def _init_cycle(self) -> None:
        """Empty recent list and no cycle-hotkey attempt in progress."""
        self._mru: list[str | None] = []
        """Targets by when they were last pinned, most recent first (not saved)."""
        self._cycle_ring: list[str | None] = []
        """The current attempt's order, frozen at its first press; empty between attempts."""
        self._cycle_pos = 0
        self._cycle_base: list[str | None] = []
        """:attr:`_mru` as it was when the attempt started."""
        self._cycle_last = 0.0

    def _cycle_target(self) -> None:
        """Pin the next app in the recent list (see :func:`cycle_ring`).

        Presses less than ``cycle_reset_seconds`` apart are one attempt that
        walks on down the list as it stood at the first press. After a longer
        pause the next press starts over from the top, like releasing Alt in
        Alt+Tab. Apps that close during an attempt are skipped. Called on the
        hotkey thread.
        """
        now = time.monotonic()
        apps = list(self.media.sessions)
        if not self._cycle_ring or now - self._cycle_last > self.cfg["cycle_reset_seconds"]:
            self._cycle_base = touch(self._mru, self.target)
            self._cycle_ring = cycle_ring(self.target, self._cycle_base, apps)
            self._cycle_pos = 0
        self._cycle_last = now
        ring = self._cycle_ring
        for _ in ring:
            self._cycle_pos = (self._cycle_pos + 1) % len(ring)
            if ring[self._cycle_pos] is None or ring[self._cycle_pos] in apps:
                break
        target = ring[self._cycle_pos]
        # Recent order as if the attempt ended here: where it started stays second.
        self._mru = touch(self._cycle_base, target)
        self._pin(target)
        if self.cfg["target_notify"]:
            self._feedback(
                f"Media keys → {self.app_name(target)}" if target else "Media keys: Windows default"
            )

    def _set_target_hotkey(self, hotkey: str | None) -> None:
        """Change (or with ``None``, disable) the cycle hotkey, save, and re-register it."""
        self.cfg["target_hotkey"] = hotkey
        save_config(self.cfg)
        self.target_hotkeys.reregister()

    def _on_target_hotkey_status(self, error: str | None) -> None:
        """Record whether the cycle hotkey registered, and tell the user if it didn't."""
        self.target_hotkey_error = error
        if error:
            log_message(f"Next-app hotkey not registered: {error}")
            try:
                self.icon.notify(f"Next-app hotkey not active. {error}", APP_NAME)
            except Exception:  # a toast is optional
                pass
        self.icon.update_menu()

    def _toggle_seek(self, aumid: str) -> None:
        """Add ``aumid`` to ``seek_apps`` or take it out, and save."""
        apps = self.cfg["seek_apps"]
        if aumid in apps:
            apps.remove(aumid)
        else:
            apps.append(aumid)
        save_config(self.cfg)

    def _seeks(self, aumid: str) -> bool:
        return aumid in self.cfg["seek_apps"]

    def _seek_menu(self) -> pystray.Menu:
        """The "Next/Prev jump instead of skip" submenu: a check item per app."""
        apps = self._apps() + [a for a in self.cfg["seek_apps"] if a not in self._apps()]
        entries = [
            pystray.MenuItem(
                self.app_name(a) + ("" if a in self.media.sessions else "  (not running)"),
                bind(self._toggle_seek, a),
                checked=bind(self._seeks, a),
            )
            for a in apps
        ] or [pystray.MenuItem("(no media apps open)", None, enabled=False)]
        return pystray.Menu(*entries)

    def _toggle_target_notify(self) -> None:
        self.cfg["target_notify"] = not self.cfg["target_notify"]
        save_config(self.cfg)

    def _refresh_ui(self) -> None:
        """Update the tray icon color, tooltip, and menu to match current state."""
        t = self.target
        active = self.media.has(t)
        if t is None:
            tip = "Media keys: Windows default"
        elif active:
            tip = f"Media keys → {self.app_name(t)}"
        else:
            tip = f"Media keys → {self.app_name(t)} (not running; using Windows default)"
        self.icon.icon = make_icon(active)
        self.icon.title = tip[:127]  # Windows tooltip limit
        self.icon.update_menu()

    def _menu_items(self) -> list[pystray.MenuItem]:
        """Build the tray menu. pystray calls this each time the menu is rebuilt.

        Lists every app with a media session (plus the pinned app if it's not
        running) as radio items, followed by autostart and quit.
        """
        items: list[pystray.MenuItem] = [
            pystray.MenuItem(
                "Windows default (no override)",
                bind(self._set_target, None),
                checked=bind(self._target_is, None),
                radio=True,
            ),
            pystray.Menu.SEPARATOR,
        ]
        apps = self._apps()
        if not apps:
            items.append(pystray.MenuItem("(no media apps open)", None, enabled=False))
        for aumid in apps:
            label = self.app_name(aumid)
            if aumid not in self.media.sessions:
                label += "  (not running)"
            elif self.media.titles.get(aumid):
                label += f"  —  {self.media.titles[aumid]}"
            if len(label) > 70:
                label = label[:69] + "…"
            # bind() captures aumid now; a bare closure would see the loop's last value.
            items.append(
                pystray.MenuItem(
                    label,
                    bind(self._set_target, aumid),
                    checked=bind(self._target_is, aumid),
                    radio=True,
                )
            )
        thk = self.cfg["target_hotkey"]
        thk_label = audio.format_hotkey(thk) if thk else "no hotkey"
        next_items = [
            pystray.MenuItem(f"Next app now  ({thk_label})", self._cycle_target),
        ]
        if self.target_hotkey_error:
            next_items.append(
                pystray.MenuItem(
                    f"⚠ Hotkey not active: {self.target_hotkey_error}", None, enabled=False
                )
            )
        next_items += [
            pystray.MenuItem(
                f"Hotkey: {thk_label}",
                self._hotkey_menu("target_hotkey", self._set_target_hotkey),
            ),
            pystray.MenuItem(
                "Notify on change",
                self._toggle_target_notify,
                checked=bind(self._flag, "target_notify"),
            ),
        ]
        items += [
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Next app", pystray.Menu(*next_items)),
            pystray.MenuItem("Next/Prev jump instead of skip", self._seek_menu()),
            pystray.MenuItem("Audio switch", self._audio_menu()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Start with Windows",
                bind(lambda: set_autostart(not autostart_enabled())),
                checked=bind(autostart_enabled),
            ),
            pystray.MenuItem("Quit", self._quit),
            pystray.MenuItem(f"{APP_NAME} {__version__}", None, enabled=False),
        ]
        return items

    def app_name(self, aumid: str) -> str:
        """Display name for an app: the config's ``app_names`` entry, else :func:`pretty_name`."""
        return self.cfg["app_names"].get(aumid) or pretty_name(aumid)

    def _flag(self, key: Literal["target_notify", "audio_notify"]) -> bool:
        # Reads self.cfg on each call: _reload_config replaces the dict.
        return self.cfg[key]

    def _swap_now(self) -> None:
        # Looked up on click: the menu can be built before self.toggler exists.
        self.toggler.toggle_async()

    def _target_is(self, aumid: str | None) -> bool:
        return self.target == aumid

    def _quit(self) -> None:
        self.icon.stop()

    def run(self) -> None:
        """Show the tray icon and block until Quit is chosen."""
        self.icon.run()


def single_instance() -> int | None:
    """Claim a per-session named mutex.

    Returns:
        The mutex handle if this is the only running instance (keep it for the
        process lifetime), or ``None`` if another instance already holds it.
    """
    handle = kernel32.CreateMutexW(None, False, f"Local\\{APP_NAME}")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def main() -> None:
    """Entry point: enforce a single instance, run the app, log crashes to disk."""
    mutex = single_instance()
    if mutex is None:
        return
    # Background-thread crashes would otherwise vanish (no console in the exe).
    threading.excepthook = lambda args: log_exception(
        f"Uncaught exception in thread {args.thread.name if args.thread else '?'}",
        (args.exc_type, args.exc_value, args.exc_traceback),
    )
    try:
        App().run()
    except Exception:
        log_exception("App crashed")
        raise


if __name__ == "__main__":
    main()
