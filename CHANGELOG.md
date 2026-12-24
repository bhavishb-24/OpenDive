# Changelog

## Unreleased

### Windows 10 / 11
- New port in `opendive/platforms/windows`: screen capture, mouse and keyboard, overlay, tray menu, global shortcuts,
  double-Esc, UI Automation, instant commands (installed apps, sites, windows, volume), installer, first-run setup
  and settings window. Linux keeps its own code; `opendive/platforms` picks the right one.
- Shortcuts on Windows: Ctrl+Shift+Space to talk, Ctrl+Alt+Space to type. If another app owns one, OpenDive takes a
  free one and says so.
- OpenDive opens with a window: what it is doing, Start / Stop, a box to type requests, recent activity, session cost,
  the settings and Quit. It listens only after you press Start or the shortcut. The window minimizes while OpenDive works.
- Closing the window quits OpenDive (Settings → General → "Keep running when I close the window" changes that). "Quit
  OpenDive" is also in the menu of the orb and of the tray icon, and can be said or typed.
- One mouse for two: while OpenDive works, your pointer is hidden and only its own cursor is visible; afterwards yours is
  back where you left it. Move the mouse and you have it at once: OpenDive waits, and stops if you keep it.
  `cursor_mode = "shared"` leaves the pointer visible.
- The pointer no longer flickers: screenshots use the copy mode that does not touch it, and the overlay is only raised
  when another window covers it.
- **Connected apps** (window → Apps): Notion, Todoist, Linear, GitHub, Zapier (Gmail, Google Calendar, Slack, ...) or any
  MCP address. Sign in once in the browser; OpenDive then works in the app directly instead of clicking. It asks yes or no
  before it changes something there (can be switched off per app). Sign-ins are stored encrypted on the PC.
- **Routines** ("when I say start work, open Outlook and Slack"): run by name, or by themselves at a time of day.
  **Reminders** ("remind me in 20 minutes to ...", also "in ten minutes, open ..."). Both work while OpenDive is running.
- **Private apps** (window → Privacy): their windows are blacked out in every picture before it leaves the PC. Password
  managers are on the list from the start.
- Finds and opens your files by name; "pause the music", "next song" and "lock my PC" are instant.
- Starting OpenDive while an older copy runs, also one from another folder, now replaces that copy; before, the old one
  answered and started listening without a window. The installer stops every copy and corrects taskbar pins and "Start with
  Windows". The window shows its version, and if it cannot open, OpenDive tries again and then says why.
- **Cost** (window → Cost): "Balanced" (the default on Windows) leaves out the live video, ends a voice session after two
  quiet minutes, and lets Luna answer questions and work with tools while the chosen model clicks. "Lowest cost" replaces
  the live conversation by press, speak, done (`gpt-transcribe`) and starts every task on Luna. "Best quality" is as before.
  Today's and this month's estimate, and an optional daily limit.
- Works without clicking: reads PDF, Word, Excel, PowerPoint and text files, writes new documents, reads web pages, looks things
  up on the web, uses the clipboard, arranges windows, opens Windows settings pages. A PowerShell command is shown in full and
  runs only after a click on Yes. "Remember that ..." keeps a note (window → Privacy).
- **New app icon** that is visible on every wallpaper and drawn for each size. Shortcuts keep it when the program folder moves,
  are repaired at start, and OpenDive can be pinned to the taskbar.
- **Dark mode** for the window, like Windows or chosen under General.
- **Hears better.** The microphone uses the voice mode of Windows (its noise and echo filters), a quiet one is turned up, and
  "Lowest cost" cuts silence and filters the recording properly. OpenAI is told the languages set up in Windows and names you
  are likely to say. Window → Voice: language, how long you may pause, your own list of names, and a Test that shows what was
  understood. "Open whats app" and "open excell" find the right app.
- More connected apps: Canva, Airtable, Granola, Stripe, Wix, monday.com.
- Typing a request while OpenDive is paused no longer opens the microphone or a voice session.
- `.github/workflows/tests.yml` runs the tests on Ubuntu and on Windows.

### Both platforms
- "Remind me at five to call Mom and send the report" and other requests about later stay one request: the early start no
  longer runs the second half at once.
- Speech recorded during a short hang of the program is kept (5 s instead of 1 s).
- Optional platform function `open_microphone`.
- `cost_mode` (`best`, `balanced`, `saver`), `live_video` and `live_end_idle_s` in config.toml; unset, nothing changes on Linux.
- Typed follow-ups ("now make it shorter") know the last requests.
- `ActionEngine.toolbox`: an optional hook with which a platform offers the model more tools.
- The first-run setup now opens after a fresh install: the `sk-...` placeholder in the sample config counted as a key.
- Networks that block WebRTC (many VPNs, offices, firewalls): the voice session now continues over a WebSocket
  instead of failing with "GPT-Live did not send session.started within 20 s". No live video on that route; actions
  still see the screen. It has no cheap standby, so a session nobody uses ends after 3 minutes. `live_transport` in
  config.toml: `auto`, `webrtc` or `websocket`.
- A missing credit, a wrong key or a lost connection is now named instead of a timeout; `opendive doctor` tests
  credits, a real voice session and the direct link.
- What the microphone recorded while connecting is dropped, so speech no longer lags behind.
- The cost pill no longer covers the Yes / No buttons of a question.
- Config files are always read and written as UTF-8.
- `make_capture_backend` may return the same array for an unchanged screen; such frames are neither analysed nor
  converted for the video again (`Frame.content_id`).

## 0.3.0 — 2026-12-23

### Speed
- **Early start on the live transcript** (`intents.py`): clauses are acted on as soon as they are complete
  ("open youtube, ummm" opens YouTube during the "ummm"); what follows is queued and runs next (multi-intent queue).
  Corrections ("no wait", "actually …") cancel what is still pending/running. When the voice model's delegation
  arrives it is attached to the work already running instead of starting it twice.
- **Instant local fast-path** (`fastpath.py`): open apps / sites / URLs, "search YouTube for …", "play … on YouTube",
  scroll, press keys and shortcuts, go back, new/close tab, close window, volume, maximize/minimize, switch to an
  app — via xdg-open / xdotool / wmctrl / pactl / XTest, no model round trip (~1-8 ms vs 1-3 s).
- Early-started tasks **never click before the target is confirmed** against the current frame.
- Warm connections (HTTP keep-alive 300 s instead of httpx's 5 s + a warm-up GET while you speak); marks
  precomputed while you speak; follow-up tasks wait for a just-opened window to appear.

### Accuracy (benchmark gate, `tests/bench/gate.py`)
- v0.3 vs frozen v0.2 path on synthetic UIs with mocked models: Terra 100% → 100% (identical path), Luna-like
  76.1% → 77.3-77.5%, Gemini-like 76.9% → 78.6%; 0 clicks made worse. Luna/Gemini snapping ignores clearly farther
  rivals (`snap_rival_ratio = 3.0`): near-miss fixes 277 → 475 of 2573 in the grounding harness, no new wrong targets.

### CPU
- Video: BGRA → I420 in one cv2 pass, our own H.264 (Intel **VAAPI** via ffmpeg, else x264 ultrafast at ≤ 4 fps /
  960 px), packets handed to aiortc (no second encode), unchanged screens re-sent only every 0.5 s.
  Measured pipeline CPU here: 27.6% → 4.6% (1366x768), 39.6% → ~1% (1920x1080) of one core.
- **XDamage-driven capture** (no grabs while nothing changes; self-disables if the compositor hides damage),
  lower idle capture rate, cached orb sprites while idle (0% vs 4% per core for the scene), optional 0 fps idle
  (`overlay_idle_animation = false`), 1 Hz keep-on-top, 5 Hz hover poll, no busy loops (hotkey thread now blocks).
- New defaults: capture 8 fps, video 5 fps / 1024 px active, 1 fps / 768 px idle, overlay idle 15 fps.
- `opendive doctor --cpu`: measures the running app for 10 s (or benchmarks the v0.2 vs v0.3 video pipeline).

### OpenDive's own cursor
- X11 **MPX second master pointer** (`cursor.py`): your mouse never moves. Ember cursor fades in only while a task
  runs and fades out after; parked invisibly in a corner otherwise. Snap-back fallback for apps that ignore the
  second pointer (`cursor_fallback_apps`, plus apps learned when a click visibly did nothing) and when XInput 2 is
  missing. Stale masters are removed at start, on exit/SIGTERM/SIGHUP and by `opendive cleanup`.
- Flicker fixed: the cursor no longer disappears 1.6 s after each move (it blinked between model steps), its damage
  box covers the shadow, and cursor updates are coalesced.

### Settings / setup app
- `opendive settings`: 900x720 resizable desktop window in the Ember theme with sidebar sections (General, Provider &
  Models, API keys, Voice & Replies, Speed & Accuracy, Overlay, Calibration, Shortcuts, About), live save to
  config.toml, key validation, mic test, compositor check/fix, calibration launch, doctor output. First-run
  onboarding opens automatically when no key is configured. Also in the tray and pill menus.
- App icon: rendered from the real skia overlay orb (all hicolor sizes + SVG); the .desktop file gains Settings /
  Doctor actions and `StartupWMClass`; install refreshes the icon caches.

### Gemini
- `provider = "gemini"` replaces OpenAI entirely: Gemini Live (`gemini-live-1`, voice + 1 fps screen JPEGs, tool
  delegation, session resumption) and Gemini Computer Use (`gemini-helium`, normalized 0-999 coordinates mapped
  through calibration, snapping, zoom-refine, guide tools, early-start guard). Rate limits retried with backoff.
  Key in `[gemini] api_key` or `GEMINI_API_KEY`. See docs/API_NOTES.md for verified vs assumed.

### Fixed (audit of the whole codebase)
- GPT-Live session never stopped its microphone stream: one PortAudio input leaked per session restart.
- A delegation that arrived before its transcript re-ran the **previous** request.
- `scroll` actions without coordinates moved the pointer to (0, 0) (top-left panel) first.
- A failed/cancelled executor let the response stream run to its end before stopping.
- Bad values or a broken `config.toml` crashed startup; now skipped with a warning (doctor shows them).
- The overlay's scale factor was read from GTK on non-GTK threads (grounding/capture).
- Spoken model commands could be executed twice (pause timer + early start).
- Gemini mode: "switch to luna" would have switched the Gemini engine to an OpenAI model name.
- Hotkey thread polled X every 20 ms forever.
- An instant command after Stop failed because the old cancel flag was still set.
- ffmpeg capture backend excluded from damage gating (its pipe must be read continuously).

## 0.2.0 — 2026-12-23

### New
- **Skydive-size overlay rendered with skia-python** (`skin.py`, `scene.py`): orb, status pill, cost pill,
  reply bubbles, cursor halo, click ripples and drawings as cached skia sprites with blur, soft shadows,
  gradients, bundled Inter + Caveat fonts and colour-emoji fallback. Animations for appear, breathing, state
  changes, pill hover/tooltip and stroke draw-on. Adaptive frame rate (60 fps transitions, 30 fps idle,
  0 paused), dirty-region redraws, frame-clock watchdog. Falls back to the v0.1 cairo renderer without skia
  (`overlay_renderer`). `overlay_scale` for a bigger cluster.
- **In-app model switching**: tray menu, right-click menu on the pill, and local commands ("switch to luna",
  "use terra", "use gpt-6-luna"). Saved to `config.toml`; a switch mid-task continues on a fresh response chain
  for the new model. Per-model calibration files.
- **Speed switching** from the same menus and by voice/text ("fastest mode", "default speed").
- **Guide mode** (`guide.py`): "where is…/show me…/how do I…" requests point instead of acting, with the tools
  `point_to`, `show_bubble`, `draw_shape`, `write_text`, `move_annotation`, `remove_annotation`; clicks and
  typing are blocked in guide mode (`guide_enforce`); annotations fade after `guide_timeout_s` unless pinned.
- **Set-of-marks grounding** (`grounding.py`): elements from AT-SPI, tesseract OCR and OpenCV contours are
  numbered on the screenshot, plus a `click_element` tool and snapping. `grounding = "auto"`: **off for Terra**
  (v0.1 path), **on (marks) for Luna**; `grounding_per_model` overrides. `zoom_refine_policy = "smart"` skips the
  refine pass after a snap.
- **Silent bubble replies** (`reply_mode = "bubbles"`, new default): replies as on-screen bubbles, GPT-Live audio
  muted (no output stream). `"voice"` restores v0.1 spoken replies; `"both"` does both.
- **Costs**: Luna prices built in (cached input $0.01/M), prompt-cache writes at 1.25× input, cost pill follows
  the selected model.
- **XFCE / desktop detection** (`desktop.py`): `opendive doctor` reports desktop, WM, compositor, tray host,
  skia/OCR/OpenCV; `--fix` enables xfwm4 compositing via xfconf; `--overlay` measures overlay fps.
- `opendive preview <dir>` renders overlay previews headlessly (`preview.py`).
- Packaging: version 0.2.0; optional extras `skia`, `opencv`, `ocr`, `grounding`, `all`, `test`; fonts shipped
  as package data. `install.sh` adds `tesseract-ocr libegl1 fonts-noto-color-emoji` and `xfconf` (XFCE only),
  installs skia-python / opencv-python-headless / pytesseract as optional (warn and continue on failure), and
  never overwrites an existing `~/.config/opendive/config.toml`.

### Fixed (bugs present in v0.1)
- **Annotations never appeared** — root cause: an *empty* `AnnotationLayer` is falsy, so
  `annotations or AnnotationLayer()` gave the engine its own private layer that the overlay never drew. The
  overlay and engine now share the one layer (`is not None` check).
- **Calibration crashed in Pillow's text layout**: inside the GTK process Pillow's RAQM/HarfBuzz layout returned
  garbage or raised `DecompressionBombError`; the calibration board now uses Pillow's BASIC layout.
- **Overlay covered the calibration target**: the orb/pill sat on top of the top-centre ring. The overlay is
  now hidden for the duration of calibration (and progress toasts are off while it runs).
- **Typed-request race**: a new typed request started while the cancelled one was still unwinding, whose
  `finally` then reset busy/status and the shared cancel flag. The new task now waits for the old one.
- **Esc-twice thread crash**: a RECORD failure killed the hotkey thread with a traceback; it now logs a warning
  and the stop button / hotkey keep working.
- **X connection lock**: python-xlib `Display` is not thread-safe, but the pointer was queried (video track,
  engine) concurrently with input injection; all access now goes through one lock.
- **Unbounded transcript growth** in long sessions; the transcript buffer is now capped (20k chars).
- **Duplicate failed actions**: when executing a `computer_call` failed, its output/call could be queued twice
  for the next request; each `call_id` now gets exactly one `computer_call_output`, plus a
  "re-check the screen" note for the model.
- **Unread audio buffering**: an unread aiortc remote audio track buffers without limit; the track is always
  drained (and dropped when replies are silent).
- **Black full-screen box when the compositor is off**: the overlay window is now cut to its opaque shapes, and
  `doctor` explains how to enable compositing.

## 0.1.0 — 2026-12

- First release: GPT-Live-1.2 over WebRTC (voice + live screen video, client delegation), GPT-6.1 Terra action
  engine with the Responses `computer` tool, XTest input, calibration, AT-SPI snapping, zoom-refine,
  post-click verification, GTK/cairo click-through overlay with orb and pills, annotations, cost pill,
  Esc-twice / hotkeys / voice stop.
