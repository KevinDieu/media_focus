"""Audio output switching for MediaFocus: a global hotkey flips the default
playback device between two chosen devices.

Pieces:
    * :func:`list_devices` / :func:`get_default` / :func:`set_default` -- the
      Windows Core Audio API (``IMMDeviceEnumerator``) plus the undocumented but
      long-stable ``IPolicyConfig`` interface, which is what the Sound control
      panel itself uses to change the default device. Called through raw ctypes
      vtables so no extra COM library is needed.
    * :func:`parse_hotkey` / :func:`format_hotkey` -- ``"alt+insert"`` <->
      ``(MOD_ALT, VK_INSERT)``.
    * :class:`HotkeyThread` -- owns a ``RegisterHotKey`` registration and the
      message loop that receives ``WM_HOTKEY``.
    * :class:`AudioToggler` -- picks the other device and switches to it, on a
      worker thread with COM initialized.

COM objects are only ever used on the thread that created them; every public
function here initializes COM for the calling thread itself.
"""

from __future__ import annotations

import ctypes
import re
import threading
import uuid
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass

# ---------------------------------------------------------------- COM plumbing

ole32 = ctypes.WinDLL("ole32", use_last_error=True)
HRESULT = ctypes.c_long


class GUID(ctypes.Structure):
    """Win32 ``GUID``."""

    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, text: str) -> GUID:
        """Build a GUID from ``"{xxxxxxxx-xxxx-...}"``."""
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class PROPERTYKEY(ctypes.Structure):
    """Win32 ``PROPERTYKEY``: a property-set GUID plus a property id."""

    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    """Just enough of ``PROPVARIANT`` to read a string (``VT_LPWSTR``) value.

    The real union is 16 bytes on 64-bit Windows (24 total); the padding keeps
    the size right so ``GetValue`` doesn't write past the buffer.
    """

    _fields_ = [
        ("vt", wintypes.USHORT),
        ("r1", wintypes.WORD),
        ("r2", wintypes.WORD),
        ("r3", wintypes.WORD),
        ("pwszVal", ctypes.c_void_p),
        ("_pad", ctypes.c_void_p),
    ]


CLSID_MMDeviceEnumerator = GUID.parse("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_IMMDeviceEnumerator = GUID.parse("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
CLSID_PolicyConfig = GUID.parse("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}")
IID_IPolicyConfig = GUID.parse("{F8679F50-850A-41CF-9C72-430F290290C8}")
PKEY_Device_FriendlyName = PROPERTYKEY(
    GUID.parse("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14
)

CLSCTX_ALL = 0x17
COINIT_MULTITHREADED = 0x0
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106: COM already initialized differently
E_RENDER = 0  # EDataFlow.eRender (playback devices)
DEVICE_STATE_ACTIVE = 0x1
STGM_READ = 0
VT_LPWSTR = 31
ROLES = (0, 1, 2)  # eConsole, eMultimedia, eCommunications

ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
ole32.CoInitializeEx.restype = HRESULT
ole32.CoCreateInstance.argtypes = (
    ctypes.POINTER(GUID),
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(GUID),
    ctypes.POINTER(ctypes.c_void_p),
)
ole32.CoCreateInstance.restype = HRESULT
ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
ole32.PropVariantClear.argtypes = (ctypes.POINTER(PROPVARIANT),)


class ComError(OSError):
    """A COM call returned a failing HRESULT."""


def _check(hr: int, what: str) -> None:
    if hr < 0:
        raise ComError(f"{what} failed (HRESULT 0x{hr & 0xFFFFFFFF:08X})")


def _method(ptr: ctypes.c_void_p, index: int, *argtypes: object) -> Callable[..., int]:
    """Return vtable slot ``index`` of COM object ``ptr`` as a callable.

    The returned function takes the method's arguments *without* ``this``.
    """
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)  # type: ignore[arg-type]
    fn = proto(vtbl[index])
    return lambda *args: fn(ptr, *args)


def _release(ptr: ctypes.c_void_p) -> None:
    """``IUnknown::Release`` (vtable slot 2)."""
    if ptr:
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtbl[2])(ptr)


_com_ready = threading.local()


def com_init() -> None:
    """Initialize COM on the calling thread once (multithreaded apartment).

    A thread already initialized in another mode (e.g. pystray's STA) is fine
    too: the calls here work in either apartment.
    """
    if getattr(_com_ready, "done", False):
        return
    hr = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    if hr < 0 and hr != RPC_E_CHANGED_MODE:
        _check(hr, "CoInitializeEx")
    _com_ready.done = True


def _create(clsid: GUID, iid: GUID) -> ctypes.c_void_p:
    com_init()
    p = ctypes.c_void_p()
    _check(
        ole32.CoCreateInstance(
            ctypes.byref(clsid), None, CLSCTX_ALL, ctypes.byref(iid), ctypes.byref(p)
        ),
        "CoCreateInstance",
    )
    return p


def _device_id(dev: ctypes.c_void_p) -> str:
    """``IMMDevice::GetId`` (slot 5)."""
    s = ctypes.c_void_p()
    _check(_method(dev, 5, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(s)), "GetId")
    try:
        return ctypes.wstring_at(s.value)  # type: ignore[arg-type]
    finally:
        ole32.CoTaskMemFree(s)


def _device_name(dev: ctypes.c_void_p) -> str:
    """Friendly name via ``IMMDevice::OpenPropertyStore`` (slot 4)."""
    store = ctypes.c_void_p()
    _check(
        _method(dev, 4, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
            STGM_READ, ctypes.byref(store)
        ),
        "OpenPropertyStore",
    )
    try:
        pv = PROPVARIANT()
        # IPropertyStore::GetValue (slot 5)
        _check(
            _method(store, 5, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(
                ctypes.byref(PKEY_Device_FriendlyName), ctypes.byref(pv)
            ),
            "GetValue",
        )
        try:
            return ctypes.wstring_at(pv.pwszVal) if pv.vt == VT_LPWSTR and pv.pwszVal else ""
        finally:
            ole32.PropVariantClear(ctypes.byref(pv))
    finally:
        _release(store)


@dataclass(frozen=True)
class Device:
    """An audio playback endpoint."""

    id: str
    """Endpoint id, e.g. ``"{0.0.0.00000000}.{guid}"``; stable across reboots."""
    name: str
    """Friendly name, e.g. ``"Speakers (High Definition Audio Device)"``."""


def list_devices() -> list[Device]:
    """Return the active (plugged in and enabled) playback devices."""
    enum = _create(CLSID_MMDeviceEnumerator, IID_IMMDeviceEnumerator)
    try:
        coll = ctypes.c_void_p()
        # IMMDeviceEnumerator::EnumAudioEndpoints (slot 3)
        _check(
            _method(enum, 3, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
                E_RENDER, DEVICE_STATE_ACTIVE, ctypes.byref(coll)
            ),
            "EnumAudioEndpoints",
        )
        try:
            count = wintypes.UINT()
            _check(_method(coll, 3, ctypes.POINTER(wintypes.UINT))(ctypes.byref(count)), "GetCount")
            out = []
            for i in range(count.value):
                dev = ctypes.c_void_p()
                _check(
                    _method(coll, 4, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(
                        i, ctypes.byref(dev)
                    ),
                    "Item",
                )
                try:
                    out.append(Device(_device_id(dev), _device_name(dev)))
                finally:
                    _release(dev)
            return out
        finally:
            _release(coll)
    finally:
        _release(enum)


def get_default() -> str | None:
    """Return the id of the current default playback device, or ``None`` if none."""
    enum = _create(CLSID_MMDeviceEnumerator, IID_IMMDeviceEnumerator)
    try:
        dev = ctypes.c_void_p()
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint (slot 4)
        hr = _method(enum, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
            E_RENDER, 0, ctypes.byref(dev)
        )
        if hr < 0:
            return None  # E_NOTFOUND: no playback devices at all
        try:
            return _device_id(dev)
        finally:
            _release(dev)
    finally:
        _release(enum)


def set_default(device_id: str) -> None:
    """Make ``device_id`` the default playback device for every role.

    Sets console, multimedia and communications, so games, media and voice
    chat (when set to "Default") all follow the switch.
    """
    policy = _create(CLSID_PolicyConfig, IID_IPolicyConfig)
    try:
        # IPolicyConfig::SetDefaultEndpoint (slot 13)
        fn = _method(policy, 13, wintypes.LPCWSTR, ctypes.c_int)
        for role in ROLES:
            _check(fn(device_id, role), "SetDefaultEndpoint")
    finally:
        _release(policy)


# ---------------------------------------------------------------- device choice


def resolve(spec: dict[str, str] | None, devices: list[Device]) -> Device | None:
    """Find the active device a config entry refers to.

    Matches by exact id first (what the tray menu saves), then by name: an
    exact (case-insensitive) name, then a name containing ``spec["name"]``.
    The name fallback lets a hand-edited config say just ``"FiiO"``, and keeps
    working if Windows re-creates the device with a new id.

    Args:
        spec: ``{"id": ..., "name": ...}``; either key may be missing.
        devices: Currently active devices (from :func:`list_devices`).
    """
    if not spec:
        return None
    if spec.get("id"):
        for d in devices:
            if d.id == spec["id"]:
                return d
    name = normalize_name(spec.get("name") or "")
    if not name:
        return None
    for d in devices:
        if normalize_name(d.name) == name:
            return d
    for d in devices:
        if name in normalize_name(d.name):
            return d
    return None


def normalize_name(name: str) -> str:
    """Lowercase a device name and drop Windows' per-port number prefix.

    Windows names a USB device plugged into a different port
    ``"Speakers (3- FiiO Q series)"``, ``"Speakers (4- FiiO Q series)"``, ...;
    those should all count as the same device.
    """
    return re.sub(r"\b\d+- ", "", name).strip().lower()


def pick_next(current: str | None, pair: tuple[Device | None, Device | None]) -> Device | None:
    """Choose the device to switch to: the other one of the pair.

    If the current default is neither, the first available device of the
    pair wins. Returns ``None`` if there's nothing to switch to (the other
    device isn't connected, or the pair isn't configured).
    """
    a, b = pair
    if a and current == a.id:
        return b
    if b and current == b.id:
        return a
    return a or b


# ---------------------------------------------------------------- hotkeys

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
_MODS = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
}
_MOD_ORDER = ((MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift"), (MOD_WIN, "Win"))

# Key name -> (virtual-key code, display name)
KEYS: dict[str, tuple[int, str]] = {
    "insert": (0x2D, "Insert"),
    "ins": (0x2D, "Insert"),
    "delete": (0x2E, "Delete"),
    "del": (0x2E, "Delete"),
    "home": (0x24, "Home"),
    "end": (0x23, "End"),
    "pageup": (0x21, "PageUp"),
    "pgup": (0x21, "PageUp"),
    "pagedown": (0x22, "PageDown"),
    "pgdn": (0x22, "PageDown"),
    "up": (0x26, "Up"),
    "down": (0x28, "Down"),
    "left": (0x25, "Left"),
    "right": (0x27, "Right"),
    "space": (0x20, "Space"),
    "tab": (0x09, "Tab"),
    "enter": (0x0D, "Enter"),
    "backspace": (0x08, "Backspace"),
    "pause": (0x13, "Pause"),
    "scrolllock": (0x91, "ScrollLock"),
    "printscreen": (0x2C, "PrintScreen"),
    "`": (0xC0, "`"),
    "-": (0xBD, "-"),
    "=": (0xBB, "="),
    "[": (0xDB, "["),
    "]": (0xDD, "]"),
    "\\": (0xDC, "\\"),
    ";": (0xBA, ";"),
    "'": (0xDE, "'"),
    ",": (0xBC, ","),
    ".": (0xBE, "."),
    "/": (0xBF, "/"),
    **{c.lower(): (ord(c), c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
    **{f"f{n}": (0x6F + n, f"F{n}") for n in range(1, 25)},
    **{f"num{n}": (0x60 + n, f"Num{n}") for n in range(10)},
}


# Extra keys some keyboards' remapping software (e.g. AULA) can assign, named the
# way that software names them: the key-position numbers of the international
# (ISO / JIS / Korean) keys. A US keyboard has none of them physically, which
# makes the unused ones good hotkeys: bind e.g. Fn+Del to "K56" in the keyboard
# app and use ``k56`` here. Value: (scan code, display name). Their virtual-key
# code depends on the keyboard layout, so it's looked up when the hotkey is parsed.
SCAN_KEYS: dict[str, tuple[int, str]] = {
    "k45": (0x56, "K45"),  # ISO extra key left of Z (VK_OEM_102)
    "k56": (0x73, "K56"),  # JIS Ro / Brazilian ABNT C1
}

# The other keys those apps offer, and why they can't be hotkeys (checked on an
# AULA F108Pro with a US layout).
UNUSABLE_KEYS = {
    "k42": "K42 is the same key as backslash, so it would take over your backslash key",
    "k14": "Windows gives K14 no key code, so it can't be a hotkey; use k45 or k56",
    "k150": "K150 sends only key releases, so it can't be a hotkey; use k45 or k56",
    "k151": "K151 sends only key releases, so it can't be a hotkey; use k45 or k56",
}

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetKeyboardLayout.argtypes = (wintypes.DWORD,)
user32.GetKeyboardLayout.restype = ctypes.c_void_p
user32.MapVirtualKeyExW.argtypes = (wintypes.UINT, wintypes.UINT, ctypes.c_void_p)
user32.MapVirtualKeyExW.restype = wintypes.UINT
MAPVK_VSC_TO_VK_EX = 3


def scan_to_vk(scan: int) -> int:
    """Virtual-key code the current keyboard layout gives scan code ``scan`` (0: none)."""
    return int(user32.MapVirtualKeyExW(scan, MAPVK_VSC_TO_VK_EX, user32.GetKeyboardLayout(0)))


class HotkeyError(ValueError):
    """A hotkey string couldn't be parsed."""


def _split(text: str) -> tuple[int, str]:
    """Split a hotkey string into (modifier flags, key name); validates the names."""
    mods, key = 0, None
    for p in text.replace(" ", "").lower().split("+"):
        if p in _MODS:
            mods |= _MODS[p]
        elif p in KEYS or p in SCAN_KEYS:
            if key is not None:
                raise HotkeyError(f"{text!r}: more than one key")
            key = p
        elif p in UNUSABLE_KEYS:
            raise HotkeyError(f"{text!r}: {UNUSABLE_KEYS[p]}")
        else:
            raise HotkeyError(f"{text!r}: unknown key {p!r}")
    if key is None:
        raise HotkeyError(f"{text!r}: no key, only modifiers")
    return mods, key


def parse_hotkey(text: str) -> tuple[int, int]:
    """Parse ``"alt+insert"`` (case and spaces don't matter) into ``(mods, vk)``.

    Raises:
        HotkeyError: Unknown key or modifier, not exactly one non-modifier key,
            or a :data:`SCAN_KEYS` key the current keyboard layout has no
            virtual-key code for.
    """
    mods, key = _split(text)
    if key in KEYS:
        return mods, KEYS[key][0]
    scan, name = SCAN_KEYS[key]
    vk = scan_to_vk(scan)
    if not vk:
        raise HotkeyError(f"{text!r}: {name} has no key code on this keyboard layout")
    return mods, vk


def format_hotkey(text: str) -> str:
    """Display form of a hotkey string, e.g. ``"alt+insert"`` -> ``"Alt+Insert"``.

    Returns the input unchanged if it doesn't parse.
    """
    try:
        mods, key = _split(text)
    except HotkeyError:
        return text
    if key in SCAN_KEYS:
        name = SCAN_KEYS[key][1]
    else:
        vk = KEYS[key][0]
        name = next(n for code, n in KEYS.values() if code == vk)
    return "+".join([n for m, n in _MOD_ORDER if mods & m] + [name])


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.PeekMessageW.argtypes = (
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
)
WM_HOTKEY = 0x0312
WM_APP_REREGISTER = 0x8000 + 1  # WM_APP + 1
HOTKEY_ID = 1


class HotkeyThread:
    """Registers one global hotkey and calls ``on_press`` when it's pressed.

    ``RegisterHotKey`` with no window ties the hotkey to the calling thread's
    message queue, so this owns a thread that registers it and pumps messages.
    Windows delivers registered hotkeys even while a fullscreen game has focus,
    and they don't leak through to the focused app.
    """

    def __init__(
        self,
        get_hotkey: Callable[[], str | None],
        on_press: Callable[[], None],
        on_status: Callable[[str | None], None] = lambda _: None,
    ) -> None:
        """Start the thread and register ``get_hotkey()``.

        Args:
            get_hotkey: Returns the hotkey string to register, or ``None`` for none.
            on_press: Called on this thread on each press; must be quick.
            on_status: Called after each (re)registration with ``None`` on
                success (or when disabled), or an error message.
        """
        self.get_hotkey = get_hotkey
        self.on_press = on_press
        self.on_status = on_status
        self._thread_id = 0
        self._started = threading.Event()
        threading.Thread(target=self._run, name="hotkey", daemon=True).start()
        self._started.wait(5)

    def reregister(self) -> None:
        """Re-read ``get_hotkey()`` and register that instead. Safe from any thread."""
        user32.PostThreadMessageW(self._thread_id, WM_APP_REREGISTER, 0, 0)

    def _register(self) -> None:
        user32.UnregisterHotKey(None, HOTKEY_ID)
        text = self.get_hotkey()
        if not text:
            self.on_status(None)
            return
        try:
            mods, vk = parse_hotkey(text)
        except HotkeyError as e:
            self.on_status(str(e))
            return
        if user32.RegisterHotKey(None, HOTKEY_ID, mods | MOD_NOREPEAT, vk):
            self.on_status(None)
        else:
            err = ctypes.get_last_error()
            reason = "already used by another app" if err == 1409 else ctypes.FormatError(err).strip()
            self.on_status(f"{format_hotkey(text)}: {reason}")

    def _run(self) -> None:
        msg = wintypes.MSG()
        # Force the thread's message queue to exist before anyone posts to it.
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._thread_id = kernel32.GetCurrentThreadId()
        self._started.set()
        self._register()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                self.on_press()
            elif msg.message == WM_APP_REREGISTER:
                self._register()


# ---------------------------------------------------------------- toggling


class AudioToggler:
    """Switches the default playback device between a configured pair.

    Work runs on short-lived worker threads (one at a time) so the hotkey
    thread never blocks on COM.
    """

    def __init__(
        self,
        get_pair: Callable[[], tuple[dict[str, str] | None, dict[str, str] | None]],
        on_result: Callable[[str], None],
    ) -> None:
        """
        Args:
            get_pair: Returns the two config entries (``{"id", "name"}`` dicts).
            on_result: Called with a one-line message after each attempt,
                e.g. ``"Audio -> Speakers (High Definition Audio Device)"``.
        """
        self.get_pair = get_pair
        self.on_result = on_result
        self._lock = threading.Lock()

    def toggle_async(self) -> None:
        """Toggle on a worker thread. Presses during a switch in progress are dropped."""
        if self._lock.locked():
            return
        threading.Thread(target=self.toggle, name="audio-toggle", daemon=True).start()

    def toggle(self) -> Device | None:
        """Switch to the other device of the pair now; return it (``None`` if not switched)."""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            specs = self.get_pair()
            devices = list_devices()
            pair = (resolve(specs[0], devices), resolve(specs[1], devices))
            if not any(specs):
                self.on_result("Audio switch: pick two devices in the tray menu first")
                return None
            current = get_default()
            target = pick_next(current, pair)
            if target is None or target.id == current:
                missing = [
                    (s or {}).get("name") or "device"
                    for s, d in zip(specs, pair)
                    if d is None
                ]
                self.on_result(
                    f"Audio switch: {', '.join(missing)} not connected"
                    if missing
                    else "Audio switch: pick two different devices"
                )
                return None
            set_default(target.id)
            self.on_result(f"Audio -> {target.name}")
            return target
        finally:
            self._lock.release()
