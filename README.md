# MediaFocus

Pin your keyboard's media keys (Play/Pause, Next, Previous, Stop) to one specific app on Windows.

Windows sends media keys to whichever app it thinks is the "current" media session, and it often guesses wrong. With a browser tab, Spotify and an Android app all open, Play/Pause can land anywhere. MediaFocus lives in the system tray: pick an app and the media keys go to that app only. If the app you picked isn't open, the keys work the normal Windows way, so they never just stop working.

## Requirements

- Windows 10 or 11
- Python 3.13 to build it (the installed app is a standalone exe and doesn't need Python)

## Build and install

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1     # builds release\MediaFocus\MediaFocus.exe
powershell -ExecutionPolicy Bypass -File install.ps1   # installs it and launches it
```

Run `install.ps1` as your normal user, not from an admin window. It asks for admin rights (a UAC prompt) only to copy the files. It:

1. Stops any copy that's already running.
2. Copies the build to `C:\Program Files\MediaFocus` and adds a Start Menu shortcut for all users.
3. Sets MediaFocus to start when you log in.
4. Launches it.

`build.ps1` uses the active virtual environment's Python, or `python` on your PATH if none is active. To use a different Python, pass `-Python <path\to\python.exe>`. After changing the code, run both scripts again to update the installed copy.

To uninstall:

```powershell
powershell -ExecutionPolicy Bypass -File uninstall.ps1          # keeps your settings
powershell -ExecutionPolicy Bypass -File uninstall.ps1 -Purge   # also deletes them
```

## Usage

Right-click the tray icon (a play button):

- **Windows default (no override)**: MediaFocus does nothing, and Windows picks which app gets the keys.
- **One entry per app with media open**, showing what it's playing. Pick one to pin the media keys to it. If the app you pinned isn't open, it still appears, marked *(not running)*.
- **Start with Windows**: turns starting at login on and off.

The icon is **green** while it's sending keys to the pinned app. It's **gray** when it's on Windows default or the pinned app isn't open.

## How it works

```
 keyboard --> keyboard hook --"is the pinned app open?"--> cached list of media apps
              (hook thread)                                 (asyncio thread)
                  | yes: block the key, tell the asyncio          |
                  |      thread to send it                        v
                  | no:  pass the key on to Windows        Windows media controls --> app
                  v
             tray menu (main thread) <--> config.json + Run registry key
```

- **Keyboard hook** (`MediaKeyHook`): a low-level keyboard hook (`WH_KEYBOARD_LL`) sees every key press before any app does. For media keys it checks whether to take the key. If it takes the key down, it also blocks the matching key up, so apps never see half a key press. Windows silently removes hooks that respond too slowly, so the hook does no real work itself: it checks a cached list and hands the key off.
- **Media sessions** (`Media`): Windows' media controls API (`GlobalSystemMediaTransportControlsSessionManager`, the same one behind the media panel in the volume flyout) is used to list apps with media open and send them commands. It updates its list when Windows reports a change, and also re-checks every 3 seconds to pick up track changes. When one app has several sessions (such as browser tabs), keys go to the one that's playing.
- **Tray** (`App`): uses pystray. The menu is rebuilt from the cached list every time it changes.

It runs at login rather than as a Windows service. A service runs outside your desktop session, so it couldn't show a tray icon, catch your keys or see your media apps.

## Files

| What | Where |
|---|---|
| Installed program | `C:\Program Files\MediaFocus\` |
| Settings (the pinned app) | `%APPDATA%\MediaFocus\config.json` |
| Crash log | `%APPDATA%\MediaFocus\error.log` |
| Start at login | `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, value `MediaFocus` |

## Limitations

- **Apps must hook into Windows' media controls.** Spotify, Chrome, Edge, Firefox, Media Player and most modern players do. Firefox only shows up while a tab is playing, or was paused recently.
- **All Android apps count as one app.** Apps on Windows Subsystem for Android share a single media session, so they appear together as "Android apps". If an Android app doesn't show up, close and reopen it.
- **Some keyboard software takes the keys first.** If your keyboard's own software (Logitech, Razer, etc.) handles media keys itself instead of passing them to Windows, MediaFocus never sees them.
- **Only one copy runs at a time.** Opening it again while it's running does nothing.

## Development

```powershell
python -m pip install -r requirements-dev.txt
python media_focus.py                         # run from source (with a console, so you see errors)
python -m pytest                              # unit tests
python -m mypy --ignore-missing-imports media_focus.py
```

The tests don't need real hardware. They feed hand-built key events to the hook and use fake media sessions, and they never touch your real registry or settings. When run from source, MediaFocus uses the same `%APPDATA%\MediaFocus` settings as the installed copy. Running from source while the installed copy is running exits immediately, because only one copy can run. Quit the tray icon first.
