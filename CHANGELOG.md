# Changelog

## Unreleased

### Windows 10 / 11
- **More AI companies**: Claude, Grok, Mistral, Groq, DeepSeek, OpenRouter, Ollama (on your PC, free) and any server that speaks
  OpenAI's format. Window → AI, or in the first setup: choose one, paste its key, Check. The check shows the model a small picture, so a
  model that cannot see the screen or use tools is noticed there and not in the middle of a task. They get everything that works
  without clicking too (files, web pages, connected apps, routines, ...).
- These companies cannot listen. If there is also an OpenAI or Gemini key, that one holds the conversation and passes your requests
  on; with a Groq or Mistral key you press, speak, and it is written down. Window → AI → "Who understands your voice".
- **Languages**: Window → Voice → "Languages I speak" takes several of about 70, and you can mix them. OpenDive answers in the
  language of your request, or always in one you choose, on the screen and aloud. Yes, no and stop are understood in about 40. Replies are
  read by a Windows voice of that language, else by OpenAI if there is a key. Instant commands and the window itself are in English.
- Before a message is sent, Claude and the others show it and wait for a yes.
- Everything of 0.5 also on Windows: the live plan, replies that sound human, searching inside Spotify, and the shared daily limit
  (off until you set one; `daily_limit_usd` from an older download still counts).
- **Watch me** (its own page in the window, or say "watch me"): do a task once, later say "do" and its name. Passwords, private
  apps and OpenDive's own windows are left out. Esc Esc or "Done" in the text box ends a recording.
- The text box (Ctrl+Alt+Space) offers recent requests and learned tasks. Window → Privacy clears the list.
- "Switch to Slack" works for every installed app.
- **More that is instant**, without the model: timers and reminders ("set a timer for 10 minutes"), "close Spotify", "put Chrome on the
  left and Slack on the right", "turn on dark mode", brightness, folders, settings pages, screenshots, the time, the battery, and
  typing into the text field that is active. "Pause" no longer starts the music when nothing plays. These work even when the daily limit is used up.
- **What to say**: a page in the window with examples to try.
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

### All platforms
- "Remind me at five to call Mom and send the report" and other requests about later stay one request: the early start no
  longer runs the second half at once.
- Speech recorded during a short hang of the program is kept (5 s instead of 1 s).
- Optional platform function `open_microphone`; `FastExecutor._host_op` also serves Windows.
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
## 0.5.1 — 2026-12-24

Faster with Gemini's quick models, with the same checks on where it clicks, and many everyday requests that need no model.

### Added (macOS)
- **Music on macOS**: "play some drake" and "play any song by sabrina carpenter" look for the artist, not for those words. Spotify's own
  play button is pressed, without the model or the mouse, and OpenDive checks that the music starts. "Put on" and "search up" work too.
- "Quit OpenDive", said or typed, also works on macOS.
- Instant: pause, next song, quit or close an app, open Downloads and other folders, open a settings page, screenshot, lock, dark
  mode, brightness, the time, date and battery, reopen a tab, and "type ..." when a text field has the keyboard.
- Timers ("set a timer for 5 minutes") and reminders in Apple's Reminders ("remind me to call mom at 5").
- "Text mom i'm on my way" finds the person in Contacts, shows the exact words and sends only after a yes. "Email ..." opens the
  finished draft. When the model writes a message in another app it has to ask first, too.
- Backup voice: when the live voice is out of free requests or offline, the Mac turns speech into text itself, on the Mac.
- When the chosen model is slow, OpenDive says so once; "use the faster model" switches.

### Faster

- "Click view history" and other plain clicks need no model when exactly one control on screen has that name. Two
  matches, or the same words anywhere else on screen, still go to the model.
- After a plain click on the named control that visibly worked, it no longer asks the model whether it is done.
- After a click it carries on once the new page is readable, instead of waiting for the last advert.
- Opening an app or page waits until it shows up rather than a fixed 1.2 seconds.
- Text is read while the buttons are being collected, and not read again when nothing on screen moved.

### Changed
- Replies sound like a person: lowercase, plain words, no em dashes and no decorative emoji. Links, file names, codes and quoted
  text keep their capitals.

### Fixed
- "Um open uh spotify" is understood like "open spotify", and "open the, uh ..." no longer starts before you finish.
- "Open spotify" opened the website although the app is installed (also ChatGPT, Maps, WhatsApp and others). The app wins now,
  unless you say website or browser.
- "Open spotify and play drake" goes to the search inside Spotify, and "search for drake in spotify" no longer googles it.
- "Open notes and search for milk" no longer searches the web.
- "Switch to spotify", "open roblox studio", "open voice memos" and other installed apps are found.
- A search is no longer sent before you finished saying it.

## 0.5.0 — 2026-12-24

### macOS
- Updates like in an app store: OpenDive asks GitHub once a day, sends one notification per new version, puts a dot on the
  menu bar icon, and installs with one click. The download is checked (SHA-256, signature, version, does it start) before
  it replaces anything, and the old version stays if a step fails. `check_updates = false` or Settings turns it off.
- `build_dmg.sh` can sign with a self-made certificate, which lets macOS keep the permissions after an update.
- The app no longer loads Python code from the folder it was started in.

## 0.4.1 — 2026-12-24

### macOS
- A real download: `OpenDive-mac.dmg` carries its own Python, so there is nothing else to install (Apple silicon). Built with
  `packaging/macos/build_dmg.sh`.
- v0.4 on the Mac: the live plan under the pill (also with Gemini's element engine), teach mode ("watch me", or the menu),
  the command palette on Ctrl+Option+P (Command+Space is Spotlight), and the daily limit, which Settings can change.
  Keys typed while a password field is focused are never recorded.

### Fixed
- The element engine gave up halfway through tasks where each click changes little on screen, like the digits of a
  calculator.
- Teach mode saved no picture and no text for any step (it called the `latest` property of the screen capture), so a saved
  skill could only find targets by their accessibility name.

## 0.4.0 — 2026-12-23

### Live plan in the pill
- New `update_plan` function tool (strict schema, ≤ 6 steps of ≤ 6 words) for OpenAI and Gemini action models;
  the prompt asks for it only on tasks of 3+ steps. `plan.py` normalises it (one active step, capped labels).
- The pill grows a small white checklist under it (≤ 4 visible rows, keeps the active row in view, "…" for hidden
  rows): pulsing Ember dot = current, Ember check + faded label = done, red ✕ = failed; it collapses 1.3 s after
  the task ends. One cached sprite; the dot pulses on 8 quantised phases at ≤ 10 fps, with no frames otherwise.
- Teach-mode replays show the skill's step names. Fast-path commands never show a plan. `live_plan = false` removes
  the tool and the prompt section.

### Teach mode (`teach.py`)
- "watch me" / "teach: <name>" → demonstrate → "done, call it <name>" (or "done" then "call it …"); "cancel the
  recording"; "do <name>"; "list my skills"; "delete skill <name>". Typed, spoken and early-start paths all go
  through one hook (`IntentRunner.intercept` + `Backend.handle_command`) with de-duplication.
- Recording (X11 RECORD, passive): clicks (double clicks merged), typing (merged, BackSpace edits it), shortcuts,
  scrolls; per click the AT-SPI name/role, OCR text (tesseract, only when the element has no name), a 120×56 image
  crop with the click offset, and the window's app name; plus a low-res screenshot every 2 s. Ignores OpenDive's own
  overlay, palette, text box and hotkeys. Model tasks are refused while recording, so narrating doesn't trigger
  actions. Pill shows "Recording…" (Ember dot + deep-Ember text) and stays that way until you stop.
- Replay re-grounds every click: AT-SPI name (+ role) → OCR/marks text → OpenCV template match (≥ 0.85) → action
  model with the recorded description (confirm_clicks on). Recorded coordinates are used only to break ties between
  equal matches, never as a click target. Steps retry for ~1.4 s while windows load; stop/double-Esc cancel it.
- Settings → Skills page (list + delete); skills also appear in the command palette.

### Command palette (`palette.py`)
- Super+Space (configurable `palette_hotkey`), tray and pill menu item, `opendive ctl palette`. Centred, Ember glass
  card, recent commands (`~/.config/opendive/history.json`) + skills, ↑↓ / Enter / Esc.
- Focus: remembers `_NET_ACTIVE_WINDOW` before opening, takes focus only while open (server-time present for xfwm4),
  and on Enter/Esc destroys itself and re-activates that window (EWMH pager-source request) *before* the text is
  submitted. Clicking elsewhere closes it without stealing focus back. GTK test covers Esc, Enter, arrow+Enter and
  focus-out.

### Daily spend cap (`spend.py`)
- `daily_spend_cap_usd` (default 2.00, 0 = off) and `daily_token_cap` (Gemini without prices). Today's spend is stored
  in `~/.config/opendive/usage.json` (atomic writes, resets at local midnight) from the session CostMeter's growth,
  checked every 5 s. 80% → one bubble per day; 100% → running task stopped, live session ended, new sessions and model
  tasks refused with a clear bubble. A cap raised in Settings is picked up within 5 s.
- Settings → General → Daily spend: today's spend with a progress bar (amber ≥ 80%, red at the cap).

### Settings app
- Light / Dark / System themes (`settings_theme`); System follows GTK prefer-dark, a `*dark*` GTK/XFCE theme or GNOME's
  color-scheme, and live theme-name changes. CSS is generated from two palettes; `CONTRAST_PAIRS` (23 pairs × 2
  themes) are asserted ≥ WCAG AA in tests.
- Contrast fixes: muted text #8A8A90 (3.2:1) → #5E5E64 (5.9:1); white on Ember selection (2.9:1) → white on #C4401F
  (5.1:1); entry/button/switch boundaries ≥ 3:1; placeholders, disabled text, badges, segmented controls, sidebar,
  scale/levelbar/progress styled for both themes. Class selectors were losing to the label colour rule
  (specificity), so descriptions now really render muted.
- Design fixes: title-only rows aligned with their control; mic level bar no longer a tall box; doctor log has a
  hint; file paths shown with `~`; About says GPL-3.0 (was MIT); cursor picker lists Snap-back (default) first and
  calls MPX experimental.
- "Recommended" badge for gpt-6.1-terra (settings picker + badge, tray and pill menus via `config.picker_label`).
- `render_settings_previews` renders every page in both themes.

### Wayland (`platforms/linux/wayland.py`, `portal.py`)
- Auto-selected by `XDG_SESSION_TYPE=wayland`; X11 code paths are unchanged (guarded by `is_wayland()`).
- ScreenCast + RemoteDesktop portal client over Gio D-Bus (predicted Request paths, Response handling, single-use
  restore tokens persisted with mode 600), PipeWire capture through GStreamer `pipewiresrc` → appsink (BGRx, last frame
  kept), RemoteDesktop pointer/button/axis/keysym input, uinput fallback (python-evdev, US layout), GlobalShortcuts
  portal hotkeys, gtk-layer-shell overlay (wlroots/KDE), XWayland overlay on GNOME (`GDK_BACKEND=x11`).
- `opendive doctor` Wayland section with per-piece status and install/permission hints.
- `opendive ctl toggle|palette|text|stop` (Unix socket in `$XDG_RUNTIME_DIR`) for desktops without GlobalShortcuts.

### Other
- Version 0.4.0. `install.sh`: Wayland packages (`--wayland`, or automatic in a Wayland session) are optional
  (warn-and-continue); config migration adds only the v0.4 keys.
- Fixed: the cost pill sprite cache ignored its position, so it could be drawn at a stale spot when the layout
  moved (now visible with the plan).

### macOS (by contributors)
- OpenDive runs on macOS 14+: `./install-mac.sh` builds a menu bar app with the same overlay, hotkeys, guide mode and
  instant commands. ScreenCaptureKit capture, Quartz input, Accessibility and Apple's text recognition (`opendive/platforms/macos`).
- Nothing listens or streams until you press the hotkey; typed requests never open the microphone; listening stops after
  3 quiet minutes (`live_auto_off_s`).

### Gemini
- **Element engine** (`elements.py`, `gemini_actions = "elements"`, default on macOS): quick Gemini models pick numbered
  on-screen elements. About 1-3 s a step instead of 4-8 s, and it moves to another model when one is slow, overloaded or
  out of quota. Linux keeps `"computer_use"` unless you change it.

### Fixed
- Gemini Live could not connect with google-genai 3.x (HTTP 404): the SDK defaults to API v1, Live needs v1beta.
- Gemini Live reconnected after every reply and gave up after five of them.
- The live model could run the same request a second time on its own.

### Repository
- Short README; the full Linux manual is now `docs/linux.md`. Tests run on Linux and macOS for every push.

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
