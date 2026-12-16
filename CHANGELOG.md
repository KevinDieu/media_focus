# Changelog

All notable changes to MediaFocus are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/): MAJOR for changes that break your
settings or how it's used, MINOR for new features, PATCH for fixes.

To cut a release: bump `__version__` in `media_focus.py`, move the
`Unreleased` notes under a new version heading, commit, and tag it `vX.Y.Z`.

## [Unreleased]

## [1.7.1] - 2026-12-16

### Added
- MIT license.

### Fixed
- `build.ps1` no longer installs packages into your system Python. It uses the
  active virtual environment, or creates `.venv` in the project folder.

## [1.7.0] - 2026-12-14

### Changed
- The next-app hotkey works like Alt+Tab: one press goes back to the app you
  had pinned before. Pressing again quickly walks on down the list, most
  recently pinned first, even after a pause of a few seconds. An app only counts
  as used once you've stayed on it for 12 seconds; after that, the next press
  starts from the top again. The order resets when MediaFocus restarts.

### Added
- `cycle_reset_seconds` in config.yaml (default 12) sets how long you have to
  stay on an app before it counts as used.

## [1.6.0] - 2026-12-06

### Added
- Next/Previous can jump forward/back instead of skipping a track or chapter,
  per app: tick the app under **Next/Prev jump instead of skip** (or list it in
  `seek_apps` in config.yaml). The jump length is the app's own (for Audible,
  set in its Player settings). It works when the app is pinned, and on Windows
  default when it's the app Windows is sending media keys to.
- Android apps (Audible in Windows Subsystem for Android) jump by default.

## [1.5.0] - 2026-11-27

### Added
- App names come from Windows: the name registered for an app's ID (what the
  Start menu shows) is used when MediaFocus has no built-in name for it.
- `app_names` in config.yaml sets the name shown for any app ID. "Edit
  config.yaml…" now lists the IDs of the apps with media open, to copy from.
- Unbranded Chromium-based apps (such as Spotify), whose ID is the same for all
  of them, show as "Chromium app" instead of a long code.

### Changed
- The hotkey popup always appears on the primary monitor.

## [1.4.0] - 2026-11-27

### Changed
- Hotkey feedback uses MediaFocus's own on-screen popup instead of Windows
  notifications. It replaces its text at once on every press, so tapping the
  next-app or audio hotkey repeatedly no longer queues up slow toasts. It
  appears bottom-center on the monitor you're using, fades out about a second
  after the last press, never takes focus, and lets clicks through.
- Windows' notification sound still plays with each press; `notify_sound: false`
  turns it off.
- Messages use an arrow: `Media keys → Plex`, `Audio → FiiO`.

## [1.3.0] - 2026-11-27

### Added
- Next-app hotkey (`target_hotkey`, off by default): each press pins the next
  open media app, then Windows default, then wraps around. A new "Next app"
  tray submenu has "Next app now", the hotkey picker, and "Notify on change"
  (`target_notify`).
- Hotkeys can use `k45` and `k56`, international keys that keyboard remapping
  apps (e.g. AULA) can assign. Their key code comes from the current keyboard
  layout. Both are in the hotkey presets.
- The other keys those apps offer (`k42`, `k14`, `k150`, `k151`) are refused
  with the reason: k42 is the backslash key, and the rest give Windows no
  usable key press.

## [1.2.0] - 2026-11-26

### Changed
- Settings are now YAML: `%APPDATA%\MediaFocus\config.yaml`, with a comment
  header explaining each key. An existing `config.json` is converted on first
  start and kept as `config.json.bak`.
- `audio_hotkey: off` (or `no`) disables the hotkey, like `null`.
- Invalid YAML is logged to `error.log` (the app falls back to defaults).
- New dependency: PyYAML.

## [1.1.0] - 2026-11-26

### Added
- Audio switch: a global hotkey (default **Alt+Insert**) swaps the default
  playback device between two chosen devices, even while a fullscreen game
  has focus. Configurable from the tray's new "Audio switch" submenu (the two
  devices, the hotkey, notifications) or by editing `config.json`.
- Tray menu shows the version number.
- New `config.json` keys: `audio_hotkey`, `audio_devices`, `audio_notify`.
  Existing 1.0 config files are upgraded automatically, and a hand-edit typo
  falls back to the defaults instead of crashing.

## [1.0.0] - 2026-11-08

### Added
- Tray app that pins the keyboard media keys (Play/Pause, Next, Previous, Stop)
  to one chosen app's Windows media session. If the pinned app isn't open, the
  keys fall back to normal Windows routing.
- Tray menu listing every app with a media session, plus what it's playing.
- "Start with Windows" toggle, an installer and an uninstaller.
- Unit tests and a README.

### Fixed
- Media keys were swallowed when an app was pinned at startup.
