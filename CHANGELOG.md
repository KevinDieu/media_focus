# Changelog

All notable changes to MediaFocus are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/): MAJOR for changes that break your
settings or how it's used, MINOR for new features, PATCH for fixes.

To cut a release: bump `__version__` in `media_focus.py`, move the
`Unreleased` notes under a new version heading, commit, and tag it `vX.Y.Z`.

## [Unreleased]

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
