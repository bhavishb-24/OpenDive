# OpenDive on Linux

The full manual for Ubuntu / Xubuntu on X11. For macOS and a short overview see the [readme](../README.md).

**Talk to your Ubuntu desktop and watch it work.** OpenDive is an open-source, from-scratch take on
OpenAI's Skydive (launched Dec 14 2026) for **Ubuntu on X11**, running on **your own OpenAI API key** (or, since
v0.3, your own **Gemini** key).
You speak (or type); a live voice model sees your whole screen as video; an action model clicks, types,
scrolls and draws on screen for you, with a breathing orb and a "Listening" pill at the top of the screen.

![overlay preview](../assets/overlay-preview.png)

More renders (state cluster, guide pointer, bubbles, drawings, animation strips): `assets/previews/`,
regenerated with `opendive preview assets/previews`.

## What's new in v0.4

* **Live plan in the pill.** Multi-step tasks grow a tiny checklist under the Working pill (up to 4 rows, Ember
  accents): the current step has a soft pulsing dot, finished steps get a check and fade, a failed step gets a small
  red mark, and it folds away when the task ends. Steps come from the action model's new `update_plan` tool (labels
  of six words or fewer) or from a skill's own step names during replay. Instant commands never show a plan. It only
  animates during transitions (the active dot pulses at ≤ 10 fps), so it costs almost no CPU.

  ![live plan](../assets/previews-v04/pill-live-plan.png)

* **Teach mode.** Say or type **"watch me"** (or **"teach: export invoice"**), do the task once, then say
  **"done, call it export invoice"**. The pill shows **Recording…** in Ember. OpenDive records your clicks, keys
  and scrolls, a screenshot every 2 s, and for every click *what* you clicked: the AT-SPI name and role, nearby
  OCR text, a small image of the target and the window it was in. Later, **"do export invoice"** (or pick it in
  the command palette) replays it. Each click is found again on the current screen: AT-SPI name/role first, then
  OCR text, then an image match. If none of those finds it, the action model does that one step from its recorded
  description. **Recorded coordinates are never clicked blind.** Skills are saved as
  `~/.config/opendive/skills/<name>.json`. You can list and delete them under Settings → Skills, or say
  "list my skills" / "delete skill …". Recording needs X11; replaying also works on Wayland.
* **Command palette.** **Super+Space** (`palette_hotkey`; also in the tray and pill menus) opens a Spotlight-style
  box in the middle of the screen, in the same Ember glass style. It shows your recent commands and saved skills:
  ↑↓ to choose, Enter to send, Esc to close. It takes keyboard focus only while it's open and gives focus back to
  the window you were in before it sends your request, so typing carries on where it was. If you click somewhere
  else instead, it just closes and doesn't grab focus back. Replies are the usual silent bubbles.

  ![command palette](../assets/previews-v04/command-palette.png)

* **Daily spend cap.** `daily_spend_cap_usd = 2.00` (0 turns it off). Spending is tracked across sessions in
  `~/.config/opendive/usage.json` and resets at local midnight. At 80% you get a quiet bubble. At 100% the live
  session stops and new tasks are refused (with a bubble pointing to Settings) until midnight or until you raise
  the cap. Gemini has no prices configured, so for Gemini the cap counts tokens instead (`daily_token_cap`).
  Settings → General shows today's spend with a progress bar.

  ![teach mode and spend cap](../assets/previews-v04/teach-recording-and-spend-cap.png)

* **Settings in Light and Dark.** Pick **System / Light / Dark** in Settings → General. "System" follows GTK's
  prefer-dark setting, a `*-dark` GTK/XFCE theme (for example Greybird-dark) or GNOME's colour scheme. Every text
  colour on every page now passes WCAG AA (≥ 4.5:1 for body text, ≥ 3:1 for large text, icons, switches and field
  borders); a test checks all of them. Ember itself (2.9:1 on white) is no longer used for small text, and
  selected items and primary buttons use a deeper Ember. Title-only rows are now aligned with their controls.
  **GPT-6.1 Terra is marked "Recommended"** in every model picker (settings, tray, pill menu).

  | Light | Dark |
  |---|---|
  | ![settings light](../assets/previews-v04/settings-light-general.png) | ![settings dark](../assets/previews-v04/settings-dark-general.png) |

* **Wayland** (see the Wayland section), plus `opendive ctl toggle|palette|text|stop`, a command you can bind to a key in any desktop.

## Wayland (v0.4)

OpenDive switches to its Wayland path by itself when `XDG_SESSION_TYPE=wayland`. X11 sessions (like Xubuntu /
XFCE) behave exactly as before.

| Piece | How on Wayland | Fallback |
|---|---|---|
| Screen capture | xdg-desktop-portal **ScreenCast** + PipeWire (GStreamer `pipewiresrc`). You're asked once; the portal's restore token is saved in `~/.config/opendive/portal.json` | – |
| Mouse / keyboard | **RemoteDesktop** portal (GNOME, KDE) | `/dev/uinput` via python-evdev (wlroots); `opendive doctor` prints the udev rule / group fix |
| Overlay | **gtk-layer-shell** overlay layer, click-through (sway, Hyprland, KDE, …) | **XWayland** (`GDK_BACKEND=x11` for the overlay only), used on GNOME |
| Global hotkeys | **GlobalShortcuts** portal (KDE, GNOME 48+) | bind `opendive ctl toggle` / `opendive ctl palette` as custom shortcuts |
| Click snapping | AT-SPI (unchanged; it runs over D-Bus) | – |

Honest limits:
* **GNOME** has no layer-shell, so the overlay runs under XWayland. It stays above normal windows and lets clicks
  through, but not above full-screen apps, and it can look soft with fractional scaling. A GNOME Shell extension
  would fix this, but it isn't included: it would have to be maintained for every GNOME release.
* Wayland doesn't let apps watch global keys, so **double-Esc stop** and **teach-mode recording** are X11-only.
  Say "stop" or use the pill's stop button; replaying skills works.
* Portal input moves your real pointer (there's no second cursor or snap-back), so the Ember cursor is drawn by the
  overlay only. The uinput fallback types with a US layout.
* Scaled outputs: portal coordinates are assumed to be 1:1 with the captured stream (no fractional-scale mapping
  yet). Not yet tested on real GNOME/KDE/sway hardware; the selection logic and portal messages are unit-tested
  with a fake portal.

`opendive doctor` shows a Wayland section listing what was picked, what's missing and the command to fix each piece.

## Upgrading from v0.3 (non-destructive)

```bash
cd /tmp && rm -rf opendive && unzip -q ~/Downloads/opendive-v0.4.zip       # wherever you saved the zip
rsync -a --exclude .venv /tmp/opendive/ ~/Downloads/opendive/
cd ~/Downloads/opendive && ./install.sh
opendive version                # 0.4.0
opendive doctor
```

* Your config is kept (with a dated backup next to it). Only the new v0.4 keys are added: `daily_spend_cap_usd`
  (2.00), `settings_theme` ("system"), `palette_hotkey` ("<Super>space") and `live_plan` (true).
  `cursor_mode` stays `snapback` and the action model stays `gpt-6.1-terra`.
* If Super+Space is already used by your desktop (XFCE doesn't use it by default), change it under
  Settings → Shortcuts → Command palette.

## What's new in v0.3

* **Starts while you're still talking.** "open youtube, ummm…" — YouTube is already opening during the "ummm";
  whatever you say next is queued and runs right after ("…and then search for lofi"). Say "no wait, …" to change
  course. Early-started tasks never click until the target is confirmed on the current screen.
* **Instant commands, no AI round trip:** open Firefox / YouTube / any site or URL, "search YouTube for …",
  "play … on YouTube", scroll, press Enter / Ctrl+L / any key, go back, new tab, close this, volume, maximize,
  "switch to Firefox". About 1–8 ms instead of 1–3 s.
* **Your mouse stays yours.** OpenDive drives its **own Ember cursor** (an X11 MPX second pointer). It fades in only
  while a task runs and is invisible otherwise. Apps that ignore a second pointer get a "snap-back" (your pointer is
  borrowed for a click and put back instantly). The orange-cursor flicker of v0.2 is fixed.
* **Much lower CPU:** hardware H.264 on your Intel GPU (VAAPI), video only when the screen changes, change-driven
  capture (XDamage), cached idle orb. Check it with `opendive doctor --cpu`.
* **Settings app:** `opendive settings` (also in the tray / pill menu) — a proper desktop window with a first-run
  setup (key with validation, mic test, compositor check, calibration).
* **Gemini support:** `provider = "gemini"` swaps the whole stack to Gemini Live + Gemini Computer Use.
* **Accuracy gate:** a benchmark compares every v0.3 click path with v0.2 (Terra unchanged, Luna/Gemini snapping a
  little better, 0 clicks made worse). A full code audit fixed 11 older bugs (see CHANGELOG).
* New app icon rendered from the real overlay orb.

### Why it's still slower than Skydive (honestly)

Skydive runs one OpenAI-internal model path end to end; OpenDive has to glue public APIs together:

1. **Two models, not one.** The voice model (GPT-Live / Gemini Live) hears you, then *delegates* to a separate action
   model. Each action step is a full HTTPS request with a screenshot: typically 1–3 s for Terra's first action,
   plus ~0.2–1 s per follow-up step. Skydive's actions come from the same stream it is already running.
2. **No streaming of individual actions** in the public computer-use APIs: we execute each action the moment its
   item completes, but can't start before the model has finished describing it.
3. **The screenshot round trip.** The voice model sees your video, but doesn't forward frames to client delegation,
   so the action model gets its own (encoded, uploaded) screenshot every step.
4. **A 2017 dual-core laptop.** Encoding, resizing and OCR compete with your apps; OpenDive now avoids most of it
   (VAAPI, change-driven capture, marks only for Luna/Gemini), but it still costs tens of milliseconds per step.
5. **Accuracy checks cost time.** Zoom-refine (default speed) and post-click verification add a request or a frame
   wait where Skydive's model is simply trained for it. "Fastest" mode skips refine.

What v0.3 does about it: simple commands skip the model entirely, early start overlaps model latency with your
speech, warm connections save the TLS handshake, marks are computed while you talk.

## What's new in v0.2

* **Skydive-size overlay, rendered with skia.** The orb, "Listening" pill, cost pill, reply bubbles, cursor halo,
  click ripples and drawings are painted with skia-python (real blur, soft shadows, gradients, Inter/Caveat
  fonts bundled, colour emoji). Animations: appear, breathing, state morphs, pill hover/tooltip, draw-on
  strokes. Up to 60 fps during transitions, 30 fps while idle-breathing, 0 when paused; only dirty regions
  are redrawn. Without skia (`overlay_renderer = "cairo"` or skia missing) the v0.1 cairo overlay is used.
  `overlay_scale = 1.25` makes it bigger.
* **Switch models in the app.** Tray menu, **right-click the pill**, or just say/type **"switch to luna"** /
  **"use terra"**. The choice is saved to `config.toml`. Short commands only ("switch to the Luna tab in
  Firefox" is still a normal task). The same menus and phrases switch speed ("fastest mode", "default speed").
* **Guide mode.** Ask "where is the save button?" / "show me where X is" / "how do I …" and OpenDive points
  instead of clicking: `point_to` (animated pointer + ring), `show_bubble` (big black bubble, emoji OK),
  `draw_shape` (circle / rectangle / underline / arrow), `write_text` (handwriting), `move_annotation`,
  `remove_annotation`. Guide requests never click or type (`guide_enforce`); annotations fade after
  `guide_timeout_s` unless pinned.
* **Set-of-marks grounding.** Screen elements are found with AT-SPI, OCR (tesseract) and OpenCV contours,
  numbered on the screenshot, and the model can answer with `click_element(n)`. Default (`grounding = "auto"`):
  **off for Terra** (exactly the v0.1 path) and **on for Luna** (marks + snapping). Per-model overrides in
  `grounding_per_model`. Missing OCR/OpenCV just means fewer marks.
* **Silent bubble replies.** `reply_mode = "bubbles"` (new default): answers appear as on-screen bubbles and
  GPT-Live's audio is muted (no output stream is opened). `"voice"` = v0.1 spoken replies, `"both"` = both.
* **Speed changes.** Switch `fastest` ↔ `default` from the tray, pill menu or by voice, mid-session.
  `zoom_refine_policy = "smart"` skips the refine pass when a click already snapped to a known element.
* **XFCE support.** `opendive doctor` detects the desktop, window manager, compositor and tray host;
  `opendive doctor --fix` turns on xfwm4 compositing; `opendive doctor --overlay` opens the overlay for 3 s and
  measures its frame rate. Without a compositor the overlay is cut to its opaque shapes instead of a black box.

> **Name clash:** a different project called **wenfengwang/opendive** exists on GitHub (research notes and a
> full-duplex model framework). This repository is unrelated to it, apart from reading its public notes on
> how Skydive streams media. Rename this one if you publish it.

> Skydive itself has **no API**. OpenDive rebuilds the experience from two public APIs:
> **GPT-Live-1.2** (full-duplex voice + live video over WebRTC) and **GPT-6.1 Terra** (Responses API
> `computer` tool). It is not the same model path as Skydive, so expect a few seconds per step, not Skydive's speed.

## How it works

```
 mic (Opus) ──┐                                     ┌── speech back (WebRTC audio)
 desktop ─────┼─ WebRTC (aiortc, H.264) ─► GPT-Live-1.2 ─┤
 video        │   data channel "oai-events"         └── session.delegation.created
              │                                              │  (client delegation)
 X11 capture ─┴─ latest-frame slot ──► Action engine (gpt-6.1-terra + computer tool)
   (mss/XShm, 10 fps)                      │  newest frame, no screenshot round trip
                                           ▼
                 calibration affine → AT-SPI snap → zoom-refine → XTest input (smooth glide)
                                           │
                     verify next frame ◄───┘   annotations → click-through GTK overlay
```

* **Live layer** (`live.py`, `media.py`): one WebRTC connection carries your microphone, a live H.264
  video track of the whole X11 screen, and the assistant's voice. GPT-Live talks with you and *delegates*
  computer work to OpenDive (client delegation). Results go back with `session.commentary.append`.
* **Action engine** (`engine.py`): runs the task with `gpt-6.1-terra` and the `computer` tool, feeding it
  the newest locally captured frame. Each `computer_call` is executed the moment it finishes streaming.
* **Input** (`input.py`): XTest via python-xlib (xdotool fallback), human-like bezier cursor glides,
  unicode typing, modifier-aware clicks, drags and scrolls.
* **Accuracy** (on by default): first-run **calibration** (numbered targets → least-squares affine saved to
  `~/.config/opendive/calibration.json`), **AT-SPI snapping** to real button bounds, a **zoom-refine** pass
  (native-resolution crop around each click, model re-centres it), and **post-click verification** (if
  nothing changed on screen, the model is told it probably missed and re-aims).
* **Overlay** (`overlay.py`, `orb.py`): GTK3 + cairo (no WebKit). Transparent, always on top, and
  **click-through everywhere except the pill buttons**. Ember (#FF6B4A) orb that breathes while listening and
  pulses while working; "Listening / Thinking / Working… / Paused" pill with a stop button; optional
  "× Session cost · $0.42" pill.
* **Annotations** (`annotations.py`): the model can `show_text`, `draw_circle`, `draw_underline`,
  `draw_arrow`, `draw_freehand`, `clear_annotations` on the overlay.
* **Control:** Stop button, **Esc twice**, **Super+Shift+Space** (start/stop listening), **Super+Shift+T**
  (type a request), or just say "stop". You can interrupt and redirect at any time: a new request replaces the
  running one. **There is no "are you sure?" step before sending, paying or deleting** (owner's choice);
  OpenDive acts on what you ask. Keep the stop controls in mind.

## Install (Ubuntu 22.04 / 24.04)

1. Log in to an **X11 session**: on the login screen click your name, then the gear icon at the bottom right,
   and choose **"Ubuntu on Xorg"**. (Wayland blocks screen capture and fake input for normal apps.)
2. Install:

```bash
unzip opendive.zip && cd opendive
./install.sh            # add --autostart to start at login
```

`install.sh` also installs `tesseract-ocr`, `libegl1`, `fonts-noto-color-emoji` and (on XFCE only) `xfconf`, then
the optional Python packages `skia-python`, `opencv-python-headless` and `pytesseract`. Each optional package
that fails prints a warning and the install continues; OpenDive falls back (cairo overlay, fewer marks).
An existing `~/.config/opendive/config.toml` is never overwritten.

3. Add your API key, either:

```bash
export OPENAI_API_KEY=sk-...                     # e.g. in ~/.profile
# or edit ~/.config/opendive/config.toml  ->  [openai] api_key = "sk-..."   (file is chmod 600)
```

4. Check and run:

```bash
opendive doctor         # checks X11, compositor, XTEST/RECORD, audio, model access, skia/OCR/OpenCV
opendive doctor --fix   # XFCE: turn on the xfwm4 compositor if it is off
opendive doctor --overlay  # show the overlay for 3 s and report its frame rate
opendive doctor --cpu   # CPU use over 10 s (v0.3)
opendive settings       # settings / first-run setup window (v0.3)
opendive                # voice mode. First run calibrates clicks (~20 s, don't touch the mouse)
opendive --text         # overlay, no microphone/GPT-Live: type requests (Super+Shift+T or click the pill)
opendive --console      # no overlay, type requests in the terminal
opendive calibrate      # re-run calibration (also in the tray menu)
opendive --speed fastest   # or default
opendive --dry-run      # log actions instead of moving your real mouse (good first test)
```

Your API project needs access to `gpt-live-1.2` (Live WebRTC) and the action model.

## XFCE setup

XFCE works on X11 out of the box, but the overlay needs xfwm4's compositor for transparency:

```bash
opendive doctor --fix        # = xfconf-query -c xfwm4 -p /general/use_compositing -s true
opendive doctor --overlay    # should report ~30-60 fps
```

or Settings → Window Manager Tweaks → Compositor → *Enable display compositing*. The tray icon appears in the
panel's Status Tray / Notification Area plugin (add one if your panel has none); everything in the tray is also
on the pill's right-click menu and the hotkeys. If Super+Shift+Space is taken by an XFCE keyboard shortcut,
change `hotkey`.

## Upgrading from v0.2 (non-destructive)

```bash
cd /tmp && rm -rf opendive && unzip -q ~/Downloads/opendive-v0.3.zip       # wherever you saved the zip
rsync -a --exclude .venv /tmp/opendive/ ~/Downloads/opendive/
cd ~/Downloads/opendive && ./install.sh
opendive version                # 0.3.0
opendive doctor                 # XFCE: opendive doctor --fix ; CPU: opendive doctor --cpu
```

* `install.sh` keeps your `~/.config/opendive/config.toml` (and saves a dated backup next to it), then only **adds**
  the new v0.3 keys with their defaults (`opendive migrate-config`). Your key, models and values are untouched.
* If your config still has the v0.2 sample values `video_fps = 8` / `capture_fps = 10`, they keep working; Settings →
  Speed & Accuracy → *Low-CPU defaults* switches them to the lighter v0.3 values (doctor reminds you).
* Calibrations carry over. Gemini models need their own calibration (`opendive calibrate` after switching).
* New dock/tray icon not showing? `xfce4-panel -r`, restart Plank, or log out and in.

## Upgrading from v0.1

```bash
unzip opendive-v0.2.zip && cd opendive
./install.sh                  # re-creates .venv, keeps your ~/.config/opendive/config.toml untouched
opendive version              # 0.2.0
opendive doctor               # (XFCE: opendive doctor --fix)
```

* Your config, API key and calibration carry over. Calibrations are now stored per model; the v0.1 file is used
  for the model it was made with. Run `opendive calibrate --action-model gpt-6-luna` once if you plan to use Luna.
* New keys all have defaults, so nothing is required. Behaviour changes to know about: replies are now **silent
  bubbles** (set `reply_mode = "voice"` for v0.1 spoken replies), and the skia overlay is used when installed
  (`overlay_renderer = "cairo"` for the v0.1 look). With Terra, grounding stays off, i.e. v0.1 clicking.
* If you installed by hand rather than with `install.sh`: `pip install -U ".[all]"` (or without `[all]` to skip
  skia/OpenCV/OCR) and `sudo apt install tesseract-ocr libegl1 fonts-noto-color-emoji`.

## Models and cost

| Part | Model | Price (OpenAI pricing page, Dec 2026) |
|---|---|---|
| Voice + live screen | `gpt-live-1.2` | $0.05/min talking, **+$0.02/min while video is shared**, $0.02/min standby |
| Actions (default) | `gpt-6.1-terra` | $1.00 in / $5.00 out per 1M tokens, cached input $0.05 |
| Cheaper option | `gpt-6-luna` | $0.10 in / $0.50 out per 1M tokens, cached input $0.01 |
| Prompt-cache writes | both | 1.25× the input price for the written tokens |
| Fast mode (`fast_service_tier`) | action model | 2× price (`service_tier = "priority"`) |

**Why Terra is the default:** it is the cheapest model OpenAI documents for *"precise computer use"* (and the
model Skydive is based on). There is no Terra mini/nano. `gpt-6-luna` is 10× cheaper and supports the
computer tool, but OpenAI does not market it for precise clicking. Measure before switching:

```bash
opendive calibrate --action-model gpt-6-luna      # prints "raw error X px -> Y px rms"
opendive calibrate                                 # same for terra; keep whichever clicks better
```

Then switch from the tray / pill menu or say "switch to luna" (saved to `config.toml`). The cost pill uses the
built-in prices of the selected model unless you set `price_action_*` yourself. With Luna, set-of-marks grounding
is on by default to keep clicks accurate.
You can also keep Terra for actions and set `refine_model = "gpt-6-luna"` for the zoom-refine pass only.

**What keeps the bill low (all on by default):**
* GPT-Live **standby**: after 30 s of silence the session drops to the $0.02/min standby rate; speaking wakes
  it (`live_idle_timeout_s`).
* **Adaptive video**: 8 fps at 1280 px while you talk or the agent acts, 2 fps at 960 px when idle, and the
  video track is **switched off after 45 s idle** (`video_pause_after_idle_s`), which removes the $0.02/min
  video charge. It turns back on as soon as you speak. (OpenAI bills video per minute shared, not per frame.)
* Action-model reasoning effort `low` (`none` in fastest mode), prompt caching through `previous_response_id`.

**Rough estimates** (your mileage varies): a session that is mostly idle costs about $0.02–0.04 per minute
(≈ $1.20–2.40/hour); continuous talking with video is $0.07/min (≈ $4.20/hour). A typical 5–10 step task adds
roughly $0.02–0.08 of Terra tokens (estimate: about 1.5–3k image tokens per screenshot, plus a zoom-refine
crop per click). The pill shows a live estimate; check real usage on platform.openai.com.

## Configuration (`~/.config/opendive/config.toml`)

```toml
[openai]
api_key = "sk-..."

[opendive]
speed = "default"            # "default" (max accuracy) | "fastest"
action_model = "gpt-6.1-terra"
refine_model = ""            # "" = same as action_model
live_model = "gpt-live-1.2"
voice = "marin"
video_fps = 8                # while active
video_fps_idle = 2
video_pause_after_idle_s = 45
live_idle_timeout_s = 30
use_atspi = true
api_safety_checks = "ask"    # OpenAI's own prompt-injection flags: "ask" or "acknowledge"
show_cost_pill = true
hotkey = "<Super><Shift>space"
text_hotkey = "<Super><Shift>t"
monitor = 0                  # 0 = all monitors

# v0.2
models = ["gpt-6.1-terra", "gpt-6-luna"]   # offered in the tray / pill menu
grounding = "auto"           # auto (off for terra, marks for luna) | off | snap | marks
reply_mode = "bubbles"       # bubbles (silent) | voice (v0.1) | both
overlay_renderer = "auto"    # auto (skia if installed) | cairo
overlay_scale = 1.0
use_ocr = true               # tesseract text boxes for marks
use_cv = true                # OpenCV contour boxes for marks
zoom_refine_policy = "smart" # smart | always (v0.1)
guide_timeout_s = 8.0
guide_enforce = true         # guide requests never click/type

# v0.3
provider = "openai"          # "openai" | "gemini" (Gemini replaces OpenAI entirely)
early_start = true           # act on the live partial transcript, queue the rest
fast_path = true             # instant local commands (no model round trip)
browser = ""                 # "" = xdg-open default browser, or e.g. "firefox --new-tab"
warm_connections = true
precompute_marks = true
snap_rival_ratio = 3.0       # Luna/Gemini near-miss snapping (0 = v0.2 policy)
cursor_mode = "auto"         # auto (own MPX cursor, snap-back fallback) | mpx | snapback | shared (v0.2)
cursor_fallback_apps = ["Wine", "steam", "java", "VirtualBox Machine"]   # WM_CLASS names that get snap-back
video_encoder = "auto"       # auto (Intel VAAPI, else x264 ultrafast) | vaapi | software
video_on_change = true       # unchanged screen -> one tiny frame every 0.5 s
capture_damage = true        # XDamage: no screenshots while nothing changes
overlay_idle_animation = true  # false = overlay at 0 fps while idle
gemini_live_model = "gemini-live-1"
gemini_action_model = "gemini-helium"
gemini_models = ["gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash"]
gemini_max_retries = 4       # rate-limit retries (free tier)

[gemini]
api_key = "AIza..."          # or export GEMINI_API_KEY=...
```

### Gemini

Set `provider = "gemini"` (Settings → Provider & Models) and a Gemini key. Everything then runs on Google: Gemini Live
(`gemini-live-1`) hears you and gets one screen frame per second (only when it changed); Gemini Computer Use
(`gemini-helium` by default) clicks and types on the 0–999 grid, which OpenDive maps through calibration, snapping
(on by default for Gemini), zoom-refine and the same guide tools. Rate limits are retried automatically with a toast.
The cost pill shows tokens (set `price_gemini_in_per_m` / `price_gemini_out_per_m` for dollars). Verified vs assumed
API details: [`API_NOTES.md`](API_NOTES.md).

Every key can also be set as an environment variable, e.g. `OPENDIVE_ACTION_MODEL=gpt-6-luna`.

Speed modes: **default** = zoom-refine + verification + 1600 px screenshots + 220 ms cursor glides;
**fastest** = no zoom-refine, 1280 px JPEG screenshots, reasoning `none`, 70 ms glides (calibration,
AT-SPI snapping and verification stay on).

## Troubleshooting

* **Overlay looks flat / has hard edges, or is invisible** → you need a compositor. GNOME on Xorg (Ubuntu
  default) has one. On XFCE run `opendive doctor --fix`; on i3/Openbox etc. run `picom &`
  (`sudo apt install picom`). `opendive doctor` checks this. (v0.1 showed a black box here; v0.2 cuts the
  window to its shapes.)
* **Basic-looking overlay** → skia-python is missing: `.venv/bin/pip install skia-python` (needs `libegl1`).
* **Few or no numbered marks with Luna** → `sudo apt install tesseract-ocr` and
  `.venv/bin/pip install pytesseract opencv-python-headless`.
* **Nothing happens / "DISPLAY is not set"** → you're on Wayland or SSH. Use "Ubuntu on Xorg".
* **Clicks land a bit off** → `opendive calibrate`. Also run it again after changing resolution, scaling or
  monitors (OpenDive ignores a calibration made for a different screen size).
* **AT-SPI snapping does nothing** → `gsettings set org.gnome.desktop.interface toolkit-accessibility true`,
  then log out/in. Firefox and Chrome expose their UI; some apps don't.
* **No sound / no mic** → `python3 -c "import sounddevice; print(sounddevice.query_devices())"`, then set
  `input_device` / `output_device`. Use headphones to avoid echo.
* **Esc-twice doesn't stop** → your X server lacks the RECORD extension; use the stop button or the hotkey.
* **Super+Shift+Space taken** by another app → change `hotkey`.
* **`model not found` / 403** → your API project lacks access to that model; `opendive doctor` lists access.
* **OpenDive's cursor doesn't work in one app** (it clicks but nothing happens) → that app reads the core pointer;
  add its WM_CLASS (`xprop WM_CLASS`, click the window) to `cursor_fallback_apps`, or set `cursor_mode = "snapback"`.
  OpenDive also learns this by itself when a click visibly does nothing.
* **A second mouse cursor stays on screen after a crash** → `opendive cleanup` (or `xinput remove-master "opendive pointer"`).
* **High CPU** → `opendive doctor --cpu`; check `opendive doctor` says "VAAPI hardware H.264 available"
  (`sudo apt install intel-media-va-driver i965-va-driver vainfo`), use Settings → *Low-CPU defaults*, or turn off
  the idle breathing orb.
* **Something started too early** (early start misheard you) → say "stop" / Esc twice, or set `early_start = false`.
* **Gemini: "rate limit, retrying"** → free-tier quota; it retries by itself. Computer Use may need a paid tier.
* **Tray icon missing on GNOME** → install the "AppIndicator and KStatusNotifierItem Support" extension.
  Everything in the tray is also on hotkeys / CLI.

## Development

```bash
.venv/bin/pip install -e ".[all,test]"
.venv/bin/python -m pytest -q          # unit, mock Responses, calibration, WebRTC mock, grounding, visual
xvfb-run -a .venv/bin/python -m pytest -q   # also runs the real-GTK overlay tests
opendive preview assets/previews       # render the overlay previews headlessly
```

Layout: `opendive/{overlay,orb,scene,skin,guide,grounding,commands,desktop,preview,capture,live,media,engine,
input,calibration,annotations,atspi,hotkeys,safety,costs,config,geometry,bus,icon,main}.py` + v0.3
`{fastpath,intents,cursor,videoenc,cpu,gemini,settings_app}.py`; accuracy gate `python -m tests.bench.gate`; bundled fonts
(Inter, Caveat; OFL) in `opendive/data/fonts/`. See `CHANGELOG.md` and [`API_NOTES.md`](API_NOTES.md).

## License

GPL-3.0, see [`LICENSE`](../LICENSE). Copyright (C) 2026 Bhavish Ballani and OpenDive contributors. Forks and modified versions must stay open source under the GPL and keep this notice.
