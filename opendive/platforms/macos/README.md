# OpenDive on macOS

Works on macOS 14 or newer (tested on Apple silicon, macOS 26). Install with `./install-mac.sh` in the repository root.

| Piece | File | How |
|---|---|---|
| Screen capture | `capture.py` | ScreenCaptureKit; OpenDive's own windows are filtered out |
| Input, own cursor | `input.py` | Quartz events; the real pointer is borrowed and put back |
| Overlay window | `overlay.py` | non-activating panel, one Core Animation layer per skia sprite |
| Accessibility | `ax.py` | `AXUIElement` tree |
| Text recognition | `ocr.py` | Vision framework, no tesseract |
| Hotkeys | `hotkeys.py` | Carbon hotkeys (no permission needed), `NSEvent` monitor for Esc twice |
| Apps, windows, volume | `apps.py` | the Mac side of the instant commands |
| Command palette | `palette.py` | non-activating panel; history and rows are shared with Linux |
| Teach mode | `teach_source.py` | `NSEvent` monitors feed the shared recorder; nothing is recorded while secure input is on |
| Menu bar app | `app.py`, `permissions.py` | |
| Onboarding | `onboarding.py`, `stage.py`, `mascot.py` | steps on the left, one animated scene per step on the right |
| Settings, controls | `settings.py`, `ui.py` | native, light and dark |
| Updates | `updates.py`, `update_window.py`, `notify.py` | newest GitHub release with an `OpenDive-mac.dmg`; checked, swapped in after quitting |
| Doctor | `doctor.py` | `opendive doctor` |
| App bundle | `/packaging/macos` | small launcher that runs Python in-process, so permissions belong to OpenDive |

**Units.** `platforms/base.py` asks for physical pixels. This port uses *points* everywhere instead: capture, clicks and
Accessibility boxes share that unit, so nothing is converted and nothing can be off by a factor of two. The reason is the
shared grounding code, whose limits are in pixels (`SNAP_PX = 14`, targets up to 420 x 120): on a Retina screen in
physical pixels it would drop every control wider than 210 points.

**Releases.** The app offers a release only if it has a file called `OpenDive-mac.dmg` (`packaging/macos/build_dmg.sh`); the
first list items of the release notes are shown in the update window. Sign every release with the same certificate
(`CODESIGN_IDENTITY`). macOS recognises the app by it, so permissions survive an update, and a signed app refuses an update
that is not signed with it. Never commit the key; losing it means everyone has to download the app by hand once.

**Not there yet:** only the main display is used, letter shortcuts assume a US-style keyboard layout (typing text works
on any), and only the Gemini provider has been tested on a Mac.
