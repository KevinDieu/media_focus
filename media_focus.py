"""Media Focus: pin keyboard media keys to one specific app.

Tray app. Intercepts Play/Pause, Next, Previous, Stop with a low-level keyboard
hook and sends them straight to the chosen app's Windows media session
(GlobalSystemMediaTransportControls), bypassing Windows' own "current session"
guess. If the pinned app has no media session open, the key passes through to
Windows as usual.

Run with pythonw.exe to avoid a console window.
"""

import asyncio
import ctypes
import json
import os
import sys
import threading
import traceback
import winreg
from ctypes import wintypes
from pathlib import Path

import pystray
from PIL import Image, ImageDraw
from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as SessionManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status,
)

APP_NAME = "MediaFocus"
DATA_DIR = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
CONFIG_PATH = DATA_DIR / "config.json"
LOG_PATH = DATA_DIR / "error.log"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_STOP = 0xB2
VK_MEDIA_PLAY_PAUSE = 0xB3
MEDIA_KEYS = {VK_MEDIA_NEXT_TRACK, VK_MEDIA_PREV_TRACK, VK_MEDIA_STOP, VK_MEDIA_PLAY_PAUSE}

# Friendly names for AppUserModelIDs that aren't self-explanatory.
KNOWN_APPS = {
    "308046B0AF4A39CB": "Firefox",
    "chrome": "Chrome",
    "msedge": "Edge",
    "Spotify.exe": "Spotify",
    "Microsoft.ZuneMusic_8wekyb3d8bbwe!Microsoft.ZuneMusic": "Media Player",
    "Microsoft.ZuneVideo_8wekyb3d8bbwe!Microsoft.ZuneVideo": "Movies & TV",
}


def pretty_name(aumid: str) -> str:
    if aumid in KNOWN_APPS:
        return KNOWN_APPS[aumid]
    name = aumid.split("!")[-1]           # packaged apps: Package_hash!AppId
    if name.lower().endswith(".exe"):
        name = name[:-4]
    return name.split(".")[-1] if "_" not in name else name.split("_")[0]


# ---------------------------------------------------------------- config

def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"target": None}


def save_config(cfg: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- autostart

def autostart_command() -> str:
    if getattr(sys, "frozen", False):          # packaged MediaFocus.exe
        return f'"{Path(sys.executable).resolve()}"'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else exe}" "{Path(__file__).resolve()}"'


def autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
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
    """Owns the asyncio loop and the cached list of media sessions."""

    def __init__(self, on_change):
        self.on_change = on_change
        self.loop = asyncio.new_event_loop()
        self.manager = None
        self.sessions = {}      # aumid -> list[session]
        self.titles = {}        # aumid -> "Artist - Title"
        self._ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(10)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._init())
        self._ready.set()
        self.loop.run_forever()

    async def _init(self):
        self.manager = await SessionManager.request_async()
        self.manager.add_sessions_changed(
            lambda *_: self.loop.call_soon_threadsafe(self._schedule_refresh))
        await self.refresh()
        self.loop.create_task(self._poll())

    def _schedule_refresh(self):
        self.loop.create_task(self.refresh())

    async def _poll(self):
        while True:  # catches title changes; session add/remove also comes via the event
            await asyncio.sleep(3)
            await self.refresh()

    async def refresh(self):
        sessions, titles = {}, {}
        for s in self.manager.get_sessions():
            aumid = s.source_app_user_model_id
            sessions.setdefault(aumid, []).append(s)
            try:
                p = await s.try_get_media_properties_async()
                t = " - ".join(x for x in (p.artist, p.title) if x)
                if t and (aumid not in titles or self._playing(s)):
                    titles[aumid] = t
            except Exception:
                pass
        changed = (sessions.keys() != self.sessions.keys()) or titles != self.titles
        self.sessions, self.titles = sessions, titles
        if changed:
            self.on_change()

    @staticmethod
    def _playing(s) -> bool:
        try:
            return s.get_playback_info().playback_status == Status.PLAYING
        except Exception:
            return False

    def has(self, aumid) -> bool:
        return bool(aumid) and aumid in self.sessions

    def send(self, aumid, vk):
        asyncio.run_coroutine_threadsafe(self._send(aumid, vk), self.loop)

    async def _send(self, aumid, vk):
        group = self.sessions.get(aumid) or []
        if not group:
            return
        # Several sessions can share one app id (e.g. browser tabs): act on the playing one.
        s = next((x for x in group if self._playing(x)), group[0])
        try:
            if vk == VK_MEDIA_PLAY_PAUSE:
                await s.try_toggle_play_pause_async()
            elif vk == VK_MEDIA_NEXT_TRACK:
                await s.try_skip_next_async()
            elif vk == VK_MEDIA_PREV_TRACK:
                await s.try_skip_previous_async()
            elif vk == VK_MEDIA_STOP:
                await s.try_stop_async()
        except Exception:
            pass
        await self.refresh()


# ---------------------------------------------------------------- keyboard hook

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
LRESULT = ctypes.c_ssize_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = LRESULT
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class MediaKeyHook:
    def __init__(self, should_capture, on_key):
        self.should_capture = should_capture   # (vk) -> bool, must be fast
        self.on_key = on_key                   # (vk) -> None
        self._swallowed = set()                # keys whose keydown we ate, so we eat the keyup too
        self._proc = HOOKPROC(self._callback)  # keep a reference alive
        threading.Thread(target=self._run, daemon=True).start()

    def _callback(self, code, wparam, lparam):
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

    def _run(self):
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc,
                                        kernel32.GetModuleHandleW(None), 0)
        if not hook:
            raise ctypes.WinError(ctypes.get_last_error())
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


# ---------------------------------------------------------------- tray

def make_icon(active: bool) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), fill=(46, 160, 67) if active else (110, 110, 110))
    d.polygon([(24, 16), (24, 48), (50, 32)], fill="white")
    return img


class App:
    def __init__(self):
        self.cfg = load_config()
        self.icon = pystray.Icon(APP_NAME, make_icon(False), APP_NAME, pystray.Menu(self._menu_items))
        self.media = Media(on_change=self._refresh_ui)
        self.hook = MediaKeyHook(should_capture=lambda vk: self.media.has(self.cfg.get("target")),
                                 on_key=lambda vk: self.media.send(self.cfg["target"], vk))
        self._refresh_ui()

    @property
    def target(self):
        return self.cfg.get("target")

    def _set_target(self, aumid):
        self.cfg["target"] = aumid
        save_config(self.cfg)
        self._refresh_ui()

    def _refresh_ui(self):
        t = self.target
        active = self.media.has(t) if hasattr(self, "media") else False
        if t is None:
            tip = "Media keys: Windows default"
        elif active:
            tip = f"Media keys -> {pretty_name(t)}"
        else:
            tip = f"Media keys -> {pretty_name(t)} (not running; using Windows default)"
        self.icon.icon = make_icon(active)
        self.icon.title = tip[:127]
        self.icon.update_menu()

    def _menu_items(self):
        items = [pystray.MenuItem("Windows default (no override)",
                                  lambda: self._set_target(None),
                                  checked=lambda _: self.target is None, radio=True),
                 pystray.Menu.SEPARATOR]
        apps = list(self.media.sessions) if hasattr(self, "media") else []
        if self.target and self.target not in apps:
            apps.append(self.target)
        if not apps:
            items.append(pystray.MenuItem("(no media apps open)", None, enabled=False))
        for aumid in apps:
            label = pretty_name(aumid)
            if aumid not in self.media.sessions:
                label += "  (not running)"
            elif self.media.titles.get(aumid):
                label += f"  —  {self.media.titles[aumid]}"
            if len(label) > 70:
                label = label[:69] + "…"
            items.append(pystray.MenuItem(label, (lambda a: lambda: self._set_target(a))(aumid),
                                          checked=(lambda a: lambda _: self.target == a)(aumid),
                                          radio=True))
        items += [pystray.Menu.SEPARATOR,
                  pystray.MenuItem("Start with Windows", lambda: set_autostart(not autostart_enabled()),
                                   checked=lambda _: autostart_enabled()),
                  pystray.MenuItem("Quit", lambda: self.icon.stop())]
        return items

    def run(self):
        self.icon.run()


def single_instance() -> bool:
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    single_instance.handle = kernel32.CreateMutexW(None, False, f"Local\\{APP_NAME}")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def main():
    if not single_instance():
        return
    try:
        App().run()
    except Exception:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            traceback.print_exc(file=f)
        raise


if __name__ == "__main__":
    main()
