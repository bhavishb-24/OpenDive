# OpenDive on Windows 10/11 (port in progress)

Implement every name in `opendive/platforms/base.py` (`REQUIRED`) in this folder. Linux (`../linux`) is the reference.
Keep all Windows code here; don't edit shared code without a pull request reviewed by the owner.

| Piece | Suggested approach |
|---|---|
| Screen capture | DXGI Desktop Duplication (dirty rects = change-driven), `mss` fallback. Call `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)` so coordinates are physical pixels. |
| Input | `SendInput` via ctypes: absolute coords normalised to 0-65535 with `MOUSEEVENTF_VIRTUALDESK`, `KEYEVENTF_UNICODE` for typing. |
| Own cursor | One pointer on Windows: overlay draws the Ember cursor, real pointer borrowed and restored (snap-back). |
| Overlay window | Layered window: `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`, skia frame via `UpdateLayeredWindow` (premultiplied BGRA). Must never take keyboard focus. Only the stop button is hit-testable. |
| Accessibility | UI Automation (`uiautomation` or comtypes `UIAutomationCore`). |
| Hotkeys | `RegisterHotKey` + low-level keyboard hook for double-Esc. |
| Video encoder | PyAV `h264_mf` / `h264_qsv` / `h264_nvenc` / `h264_amf`, `libx264` fallback. |
| Launcher | `os.startfile` / `ShellExecuteW`. |
| Install | `install.ps1` (venv, deps, Start Menu shortcut with the orb `.ico`). |

Done when `pytest` passes and `missing(load("windows")) == []` with real implementations.
