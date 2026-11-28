"""On-screen display: a small text popup for hotkey feedback, like Windows' volume popup.

Windows toast notifications queue up and each stays on screen for seconds, so
pressing a hotkey several times in a row gives late, stacked toasts. This popup
replaces its text immediately on every :meth:`Osd.show`, restarts its timer,
and fades out shortly after the last press.

The window never takes focus (``WS_EX_NOACTIVATE``), lets clicks through
(``WS_EX_TRANSPARENT``), and shows bottom-center on the monitor of the focused
window. It lives on its own thread with its own message loop; :meth:`Osd.show`
is safe to call from any thread.
"""

import ctypes
import threading
import winsound
from ctypes import wintypes

from winapi import LRESULT, kernel32, user32

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shcore = ctypes.WinDLL("shcore", use_last_error=True)

WNDPROC = ctypes.WINFUNCTYPE(
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class WNDCLASSEXW(ctypes.Structure):
    """Win32 ``WNDCLASSEXW``."""

    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class PAINTSTRUCT(ctypes.Structure):
    """Win32 ``PAINTSTRUCT``."""

    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


class MONITORINFO(ctypes.Structure):
    """Win32 ``MONITORINFO``."""

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


_H = wintypes.HANDLE
user32.RegisterClassExW.argtypes = (ctypes.POINTER(WNDCLASSEXW),)
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = (
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
)
user32.CreateWindowExW.restype = wintypes.HWND
user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.restype = LRESULT
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.SetLayeredWindowAttributes.argtypes = (
    wintypes.HWND,
    wintypes.COLORREF,
    wintypes.BYTE,
    wintypes.DWORD,
)
user32.SetWindowPos.argtypes = (
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
)
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p)
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = (wintypes.HWND, ctypes.c_size_t)
user32.BeginPaint.argtypes = (wintypes.HWND, ctypes.POINTER(PAINTSTRUCT))
user32.BeginPaint.restype = wintypes.HDC
user32.EndPaint.argtypes = (wintypes.HWND, ctypes.POINTER(PAINTSTRUCT))
user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.FillRect.argtypes = (wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH)
user32.DrawTextW.argtypes = (
    wintypes.HDC,
    wintypes.LPCWSTR,
    ctypes.c_int,
    ctypes.POINTER(wintypes.RECT),
    wintypes.UINT,
)
user32.InvalidateRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL)
user32.GetDC.argtypes = (wintypes.HWND,)
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
user32.GetForegroundWindow.restype = wintypes.HWND
user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
user32.SetWindowRgn.argtypes = (wintypes.HWND, _H, wintypes.BOOL)
user32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
gdi32.CreateFontW.argtypes = (
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPCWSTR,
)
gdi32.CreateFontW.restype = wintypes.HFONT
gdi32.SelectObject.argtypes = (wintypes.HDC, _H)
gdi32.SelectObject.restype = _H
gdi32.DeleteObject.argtypes = (_H,)
gdi32.CreateSolidBrush.argtypes = (wintypes.COLORREF,)
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
gdi32.SetTextColor.argtypes = (wintypes.HDC, wintypes.COLORREF)
gdi32.SetBkMode.argtypes = (wintypes.HDC, ctypes.c_int)
gdi32.CreateRoundRectRgn.argtypes = (ctypes.c_int,) * 6
gdi32.CreateRoundRectRgn.restype = _H
shcore.GetDpiForMonitor.argtypes = (
    wintypes.HMONITOR,
    ctypes.c_int,
    ctypes.POINTER(wintypes.UINT),
    ctypes.POINTER(wintypes.UINT),
)

WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = 0x8, 0x20, 0x80
WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x80000, 0x08000000
WM_PAINT, WM_TIMER, WM_NCHITTEST, WM_APP_SHOW = 0x000F, 0x0113, 0x0084, 0x8000 + 2
HTTRANSPARENT = -1
SW_HIDE = 0
SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x10, 0x40
HWND_TOPMOST = wintypes.HWND(-1)
LWA_ALPHA = 0x2
DT_CENTER, DT_VCENTER, DT_SINGLELINE, DT_NOPREFIX, DT_CALCRECT = 0x1, 0x4, 0x20, 0x800, 0x400
TRANSPARENT_BK = 1
MONITOR_DEFAULTTOPRIMARY = 1
MDT_EFFECTIVE_DPI = 0
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
FW_SEMIBOLD = 600
CLEARTYPE_QUALITY = 5

HIDE_TIMER, FADE_TIMER = 1, 2
SHOW_MS = 1200
"""How long the popup stays fully visible after the last :meth:`Osd.show`."""
FADE_STEP_MS, ALPHA, ALPHA_STEP = 15, 235, 25
BG, FG = 0x202020, 0xFFFFFF  # COLORREF is 0x00BBGGRR; both are greys, so order doesn't matter
FONT_PT = 16


def scale(px: int, dpi: int) -> int:
    """Convert a size in 96-DPI pixels to physical pixels at ``dpi``."""
    return px * dpi // 96


def place(work: tuple[int, int, int, int], size: tuple[int, int], dpi: int) -> tuple[int, int]:
    """Top-left corner for the popup: centered horizontally, just above the work area's bottom.

    Args:
        work: The monitor's work area (left, top, right, bottom), i.e. without the taskbar.
        size: The popup's (width, height).
        dpi: The monitor's DPI, for the bottom margin.
    """
    left, _top, right, bottom = work
    width, height = size
    return left + (right - left - width) // 2, bottom - height - scale(64, dpi)


def play_sound() -> None:
    """Play Windows' notification sound (the one toasts use), without waiting for it."""
    winsound.PlaySound(
        "Notification.Default",
        winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
    )


class Osd:
    """The popup window and the thread that owns it."""

    def __init__(self) -> None:
        """Start the window thread and wait (up to 5 s) for the window to exist.

        Raises:
            OSError: The window couldn't be created.
        """
        self._text = ""
        self._hwnd: int | None = None
        self._alpha = 0
        self._dpi = 96  # of the monitor the popup is on
        self._fonts: dict[int, int] = {}  # dpi -> HFONT
        self._brush = gdi32.CreateSolidBrush(BG)
        self._proc = WNDPROC(self._wndproc)  # keep a reference so ctypes doesn't free it
        self._error: OSError | None = None
        ready = threading.Event()
        threading.Thread(target=self._run, args=(ready,), name="osd", daemon=True).start()
        ready.wait(5)
        # Both are set by the window thread, which ty can't see.
        if self._error:  # ty: ignore[redundant-condition]
            raise self._error
        if not self._hwnd:  # ty: ignore[redundant-condition]
            raise OSError("OSD window wasn't created in time")

    def show(self, text: str) -> None:
        """Show ``text`` now, replacing whatever is showing. Safe from any thread."""
        self._text = text
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_APP_SHOW, 0, 0)

    # ------------------------------------------------------------ window thread

    def _run(self, ready: threading.Event) -> None:
        # Per-monitor DPI for this thread only: sharp text on every monitor, and the
        # rest of the app keeps its default.
        user32.SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW(
            cbSize=ctypes.sizeof(WNDCLASSEXW),
            lpfnWndProc=self._proc,
            hInstance=hinst,
            lpszClassName="MediaFocusOsd",
        )
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            self._error = ctypes.WinError(ctypes.get_last_error())
            ready.set()
            return
        self._hwnd = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT,
            "MediaFocusOsd",
            "MediaFocus",
            WS_POPUP,
            0,
            0,
            0,
            0,
            None,
            None,
            hinst,
            None,
        )
        if not self._hwnd:
            self._error = ctypes.WinError(ctypes.get_last_error())
        ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_APP_SHOW:
            self._show(hwnd)
            return 0
        if msg == WM_TIMER:
            self._on_timer(hwnd, wparam)
            return 0
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        if msg == WM_NCHITTEST:
            return HTTRANSPARENT
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _font(self, dpi: int) -> int:
        if dpi not in self._fonts:
            self._fonts[dpi] = gdi32.CreateFontW(
                -FONT_PT * dpi // 72, 0, 0, 0, FW_SEMIBOLD, 0, 0, 0, 0, 0, 0,
                CLEARTYPE_QUALITY, 0, "Segoe UI",
            )  # fmt: skip
        return self._fonts[dpi]

    def _show(self, hwnd: int) -> None:
        """Size and place the window for the current text, show it, restart the timer."""
        monitor = user32.MonitorFromWindow(user32.GetForegroundWindow(), MONITOR_DEFAULTTOPRIMARY)
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        user32.GetMonitorInfoW(monitor, ctypes.byref(info))
        dpi_x, dpi_y = wintypes.UINT(96), wintypes.UINT(96)
        shcore.GetDpiForMonitor(
            monitor, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)
        )
        dpi = dpi_x.value or 96
        self._dpi = dpi

        # Measure the text in this monitor's font.
        hdc = user32.GetDC(None)
        old = gdi32.SelectObject(hdc, self._font(dpi))
        r = wintypes.RECT()
        user32.DrawTextW(
            hdc, self._text, -1, ctypes.byref(r), DT_CALCRECT | DT_SINGLELINE | DT_NOPREFIX
        )
        gdi32.SelectObject(hdc, old)
        user32.ReleaseDC(None, hdc)

        w = r.right - r.left + 2 * scale(22, dpi)
        h = r.bottom - r.top + 2 * scale(12, dpi)
        work = info.rcWork
        x, y = place((work.left, work.top, work.right, work.bottom), (w, h), dpi)
        radius = scale(16, dpi)
        user32.SetWindowRgn(
            hwnd, gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, radius, radius), True
        )

        user32.KillTimer(hwnd, FADE_TIMER)
        self._alpha = ALPHA
        user32.SetLayeredWindowAttributes(hwnd, 0, ALPHA, LWA_ALPHA)
        user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
        user32.InvalidateRect(hwnd, None, True)
        user32.SetTimer(hwnd, HIDE_TIMER, SHOW_MS, None)  # replaces a running one

    def _on_timer(self, hwnd: int, timer: int) -> None:
        if timer == HIDE_TIMER:  # time's up: start fading
            user32.KillTimer(hwnd, HIDE_TIMER)
            user32.SetTimer(hwnd, FADE_TIMER, FADE_STEP_MS, None)
        elif timer == FADE_TIMER:
            self._alpha -= ALPHA_STEP
            if self._alpha <= 0:
                user32.KillTimer(hwnd, FADE_TIMER)
                user32.ShowWindow(hwnd, SW_HIDE)
            else:
                user32.SetLayeredWindowAttributes(hwnd, 0, self._alpha, LWA_ALPHA)

    def _paint(self, hwnd: int) -> None:
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            rect = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            user32.FillRect(hdc, ctypes.byref(rect), self._brush)
            gdi32.SetBkMode(hdc, TRANSPARENT_BK)
            gdi32.SetTextColor(hdc, FG)
            old = gdi32.SelectObject(hdc, self._font(self._dpi))
            user32.DrawTextW(
                hdc,
                self._text,
                -1,
                ctypes.byref(rect),
                DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX,
            )
            gdi32.SelectObject(hdc, old)
        finally:
            user32.EndPaint(hwnd, ctypes.byref(ps))
