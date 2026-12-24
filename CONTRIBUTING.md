# Contributing to OpenDive

OpenDive is created and owned by Bhavish Ballani (@bhavishb-24) and licensed under GPL-3.0.

## Layout
* `opendive/` - the shared core: models, early start, fast-path, grounding, calibration, guide mode, overlay design, settings.
* `opendive/platforms/linux` - Ubuntu/X11 (reference, maintained by the owner)
* `opendive/platforms/windows` - Windows port
* `opendive/platforms/macos` - macOS port

Each platform implements the contracts in `opendive/platforms/base.py`. Platform code stays in its own folder.

## How to contribute
1. Create a branch (`windows/capture`, `macos/overlay`, ...).
2. Keep changes inside your platform folder unless a shared change is unavoidable.
3. Run `pytest` - everything must pass.
4. Open a pull request. Nothing merges into `main` without the owner's approval.
