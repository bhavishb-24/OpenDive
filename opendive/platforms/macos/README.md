# OpenDive on macOS (port in progress)

Implement every name in `opendive/platforms/base.py` (`REQUIRED`) in this folder. Linux (`../linux`) is the reference.
Keep all macOS code here; don't edit shared code without a pull request reviewed by the owner.

| Piece | Suggested approach |
|---|---|
| Screen capture | ScreenCaptureKit (macOS 12.3+) via PyObjC; needs Screen Recording permission. Convert Retina points to physical pixels at this edge. |
| Input | Quartz `CGEventCreateMouseEvent` / `CGEventCreateKeyboardEvent` (+ `CGEventKeyboardSetUnicodeString` for typing); needs Accessibility permission. |
| Own cursor | Overlay draws the Ember cursor; real pointer borrowed and restored (snap-back). |
| Overlay window | Borderless `NSPanel`, level above everything, `ignoresMouseEvents` except the stop button, non-activating, joins all Spaces. |
| Accessibility | `AXUIElement` tree via PyObjC (ApplicationServices). |
| Hotkeys | Quartz event tap (double-Esc) + `NSEvent` global monitor. |
| Video encoder | PyAV `h264_videotoolbox`, `libx264` fallback. |
| Launcher | `open <url or app>`. |
| Install | `install-macos.sh` + permission walkthrough in `opendive doctor`. |

Done when `pytest` passes and `missing(load("macos")) == []` with real implementations.
