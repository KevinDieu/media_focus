"""Look up the display name Windows has registered for an AppUserModelID.

The Start menu's app list (the shell's ``AppsFolder``) knows a friendly name for
every registered app ID: Store apps, and desktop apps whose installer created a
shortcut carrying the ID. Asking it turns e.g. ``308046B0AF4A39CB`` into
``Firefox`` without a hardcoded table.
"""

import ctypes
import functools
from ctypes import wintypes

from audio_switch import GUID, com_init

shell32 = ctypes.WinDLL("shell32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)
shell32.SHCreateItemFromParsingName.argtypes = (
    wintypes.LPCWSTR,
    ctypes.c_void_p,
    ctypes.POINTER(GUID),
    ctypes.POINTER(ctypes.c_void_p),
)
shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)

IID_IShellItem = GUID.parse("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")
SIGDN_NORMALDISPLAY = 0


@functools.cache
def shell_name(aumid: str) -> str | None:
    """The name Windows shows for app ``aumid``, or ``None`` if it isn't registered.

    Cached: each ID is looked up once per run. Safe from any thread.
    """
    if not aumid or "\\" in aumid:
        return None
    com_init()
    item = ctypes.c_void_p()
    hr = shell32.SHCreateItemFromParsingName(
        "shell:AppsFolder\\" + aumid, None, ctypes.byref(IID_IShellItem), ctypes.byref(item)
    )
    if hr < 0 or not item:
        return None
    vtbl = ctypes.cast(item, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    try:
        # IShellItem::GetDisplayName (vtable slot 5)
        get_display_name = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
        )(vtbl[5])
        text = ctypes.c_void_p()
        if get_display_name(item, SIGDN_NORMALDISPLAY, ctypes.byref(text)) < 0 or not text.value:
            return None
        try:
            name = ctypes.wstring_at(text.value).strip()
        finally:
            ole32.CoTaskMemFree(text)
        # The shell echoes the ID back for things it doesn't really know.
        return name if name and name != aumid else None
    finally:
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtbl[2])(item)  # Release
