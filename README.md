# MediaFocus

Pin your keyboard's media keys (Play/Pause, Next, Previous, Stop) to one specific app on Windows, and swap your audio output between two devices with a hotkey.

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

`build.ps1` installs its build packages into the active virtual environment. If none is active, it creates `.venv` in the project folder with the `python` on your PATH, so your system Python is left alone. To use a different Python, pass `-Python <path\to\python.exe>`. After changing the code, run both scripts again to update the installed copy.

To uninstall:

```powershell
powershell -ExecutionPolicy Bypass -File uninstall.ps1          # keeps your settings
powershell -ExecutionPolicy Bypass -File uninstall.ps1 -Purge   # also deletes them
```

## Usage

Right-click the tray icon (a play button):

- **Windows default (no override)**: MediaFocus does nothing, and Windows picks which app gets the keys.
- **One entry per app with media open**, showing what it's playing. Pick one to pin the media keys to it. If the app you pinned isn't open, it still appears, marked *(not running)*.
- **Audio switch**: see below.
- **Start with Windows**: turns starting at login on and off.

The icon is **green** while it's sending keys to the pinned app. It's **gray** when it's on Windows default or the pinned app isn't open.

### Next-app hotkey

A hotkey switches the pin between the open media apps and **Windows default**, like Alt+Tab: one press goes back to the app you had pinned before. Quick presses keep walking down the list, most recently pinned first, then apps you haven't pinned yet. An app only counts as used once you've stayed on it for 12 seconds (`cycle_reset_seconds` in config.yaml). Before that, more presses carry on down the same list even after a pause, so you can fumble around mid-game. After that, the next press starts from the top again. Before you've pinned anything, the order is the menu's. MediaFocus forgets the order when it restarts. It's off until you set one in the **Next app** submenu (or `target_hotkey` in config.yaml). The submenu also has **Next app now** and **Notify on change**, which shows a popup naming the new target.

### Jump instead of skip

In audiobook apps, Next and Previous skip whole chapters. For the apps ticked in **Next/Prev jump instead of skip**, MediaFocus sends fast-forward and rewind instead, so the keys jump by the app's own jump length (Audible's is set in its Player settings). This works when the app is pinned, and also on Windows default when the app is the one Windows is sending media keys to. Play/Pause is unchanged. **Android apps** (Windows Subsystem for Android, where Audible runs) is ticked by default. All Android apps share that one entry. If an app doesn't support fast-forward, the keys skip as usual. The list is `seek_apps` in config.yaml.

### App names

Windows identifies each media app by an app ID. MediaFocus shows the name Windows has registered for that ID (the one in the Start menu), so `308046B0AF4A39CB` shows as Firefox. Some apps report an ID that says nothing about them. Spotify, for example, reports `Chromium.` followed by a code that every unbranded Chromium-based app run by your Windows user shares. Those show as "Chromium app". To name one, choose **Edit config.yaml…**. The file lists the IDs of the apps with media open right now. Copy the ID into `app_names`:

```yaml
app_names:
  Chromium.Z2NVAA35CF3JFJCXYQJQQLKK2I: Spotify
```

### Hotkey popup

After each hotkey press, a small popup at the bottom of the screen says what happened (`Media keys → Plex`, `Audio → FiiO`), and Windows' notification sound plays. It shows on your main monitor. Pressing again replaces the text straight away, so you can tap through the apps quickly. It fades out about a second after the last press. It never takes focus, and clicks go through it. Turn the sound off with `notify_sound: false`. Problems, such as a hotkey another app already took, still use regular Windows notifications.

### Audio switch

Press **Alt+Insert** (by default) to flip the default playback device between two devices, for example headphones and speakers. It works while a fullscreen game has focus, so you don't have to dig out the taskbar's sound picker. It sets the default for all three Windows roles (console, multimedia and communications), so games, media and voice chat apps set to "Default" all follow.

The **Audio switch** submenu has:

- **Swap now**: does the same thing as the hotkey.
- **Device 1 / Device 2**: pick the two devices from a list of the playback devices that are connected. The current default is marked *← current*.
- **Hotkey**: choose from a few presets or turn it off. For any other combination, use **Edit config.yaml…**.
- **Notify on swap**: shows the popup saying which device it switched to. The popup can't draw over a game in exclusive fullscreen, but the sound still plays.
- **Edit config.yaml… / Reload config.yaml**: opens the settings in Notepad. After you save, choose Reload.

If one of the two devices isn't connected, the hotkey does nothing and the popup says which one is missing.

Settings are in `%APPDATA%\MediaFocus\config.yaml`. The file starts with a comment block that explains each setting:

```yaml
target: Spotify.exe
target_hotkey: k56
target_notify: true
audio_hotkey: alt+insert
audio_devices:
- name: FiiO
- name: Speakers (High Definition Audio Device)
audio_notify: true
notify_sound: true
```

Saving from the tray menu rewrites the file, so comments you add yourself aren't kept. Versions before 1.2.0 used `config.json`. On first start it's converted to `config.yaml` automatically, and the old file is kept as `config.json.bak`.

- `audio_hotkey`: modifiers `ctrl`, `alt`, `shift` and `win`, plus one key: a letter, a digit, `f1` to `f24`, `insert`, `delete`, `home`, `end`, `pageup`, `pagedown`, the arrow keys, `num0` to `num9`, `pause`, `scrolllock`, `space`, or punctuation. Use `null` or `off` to turn the hotkey off. If another app has already taken the combination, the menu shows a warning. `target_hotkey` takes the same values.
- **Keys from keyboard remapping apps:** `k45` and `k56` are international (ISO, Japanese) keys that apps like AULA's let you assign, named the way those apps name them. A US keyboard doesn't have them, which makes them good hotkeys: in the keyboard app, map e.g. Fn+Del to K56, then use `k56` here. Until MediaFocus claims it, K45 types `\`. The other keys those apps offer are refused with a reason: `k42` is the backslash key itself, Windows gives `k14` no key code, and `k150`/`k151` send only key releases.
- `audio_devices`: each entry can have an `id` (the tray menu saves this) and/or a `name`. The match goes by `id` first, then by exact name, then by any device whose name contains `name`, so `"FiiO"` alone is enough. Windows' port-number prefix (the `3-` in `Speakers (3- FiiO Q series)`) is ignored, so a USB device still matches after you plug it into another port.

## How it works

```
 keyboard --> keyboard hook --"is the pinned app open?"--> cached list of media apps
              (hook thread)                                 (asyncio thread)
                  | yes: block the key, tell the asyncio          |
                  |      thread to send it                        v
                  | no:  pass the key on to Windows        Windows media controls --> app
                  v
             tray menu (main thread) <--> config.yaml + Run registry key
```

- **Keyboard hook** (`MediaKeyHook`): a low-level keyboard hook (`WH_KEYBOARD_LL`) sees every key press before any app does. For media keys it checks whether to take the key. If it takes the key down, it also blocks the matching key up, so apps never see half a key press. Windows silently removes hooks that respond too slowly, so the hook does no real work itself: it checks a cached list and hands the key off.
- **Media sessions** (`Media`): Windows' media controls API (`GlobalSystemMediaTransportControlsSessionManager`, the same one behind the media panel in the volume flyout) is used to list apps with media open and send them commands. It updates its list when Windows reports a change, and also re-checks every 3 seconds to pick up track changes. When one app has several sessions (such as browser tabs), keys go to the one that's playing.
- **Audio switch** (`audio_switch.py`): `RegisterHotKey` on its own thread catches the hotkey. Windows' Core Audio API (`IMMDeviceEnumerator`) lists the devices, and `IPolicyConfig` sets the default. `IPolicyConfig` is undocumented, but it's what the Sound control panel itself uses, and it has been stable since Windows 7. It's called through ctypes, so there's no extra dependency. The device list is refreshed every 5 seconds for the menu.
- **Tray** (`App`): uses pystray. The menu is rebuilt from the cached list every time it changes.

It runs at login rather than as a Windows service. A service runs outside your desktop session, so it couldn't show a tray icon, catch your keys or see your media apps.

## Files

| What | Where |
|---|---|
| Installed program | `C:\Program Files\MediaFocus\` |
| Settings (pinned app, audio switch) | `%APPDATA%\MediaFocus\config.yaml` |
| Crash log | `%APPDATA%\MediaFocus\error.log` |
| Start at login | `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, value `MediaFocus` |

## Limitations

- **Apps must hook into Windows' media controls.** Spotify, Chrome, Edge, Firefox, Media Player and most modern players do. Firefox only shows up while a tab is playing, or was paused recently.
- **All Android apps count as one app.** Apps on Windows Subsystem for Android share a single media session, so they appear together as "Android apps". If an Android app doesn't show up, close and reopen it.
- **Some keyboard software takes the keys first.** If your keyboard's own software (Logitech, Razer, etc.) handles media keys itself instead of passing them to Windows, MediaFocus never sees them.
- **The audio switch relies on an undocumented Windows interface.** If a future Windows update breaks `IPolicyConfig`, the swap would fail (logged to `error.log`). Media-key pinning would keep working.
- **Only one copy runs at a time.** Opening it again while it's running does nothing.

## Development

```powershell
python -m pip install -r requirements-dev.txt
python media_focus.py                         # run from source (with a console, so you see errors)
python -m pytest                              # unit tests
python -m ruff format *.py tests              # format
python -m ty check *.py tests                 # type check
python -m ruff check *.py tests               # lint
```

The tests don't need real hardware, and they never change your real audio device. They feed hand-built key events to the hook and use fake media sessions, and they never touch your real registry or settings. When run from source, MediaFocus uses the same `%APPDATA%\MediaFocus` settings as the installed copy. Running from source while the installed copy is running exits immediately, because only one copy can run. Quit the tray icon first.

## License

[MIT](LICENSE)
