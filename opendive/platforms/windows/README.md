# OpenDive on Windows 10/11

Needs Windows 10 version 2004 (build 19041) or newer, 64-bit. Install: double-click `Install OpenDive.cmd` in the
repository root. Check an installation with `.venv\Scripts\python -m opendive doctor`, or in the app under
Settings → Help → Run check.

| File | What it does |
|---|---|
| `win32.py` | ctypes bindings, monitors, window helpers. The only place with raw structures. |
| `capture.py` | GDI screen capture. Returns the *same* array while nothing changes, so later stages can skip their work. |
| `inputs.py` | `SendInput`: exact physical pixels on all monitors, Unicode typing. |
| `pointer.py`, `cursor_helper.py` | Sharing the one mouse pointer: hidden while OpenDive works, back afterwards, and the user can take it any time. The helper is a tiny process that shows the pointer again even if OpenDive is killed. |
| `hotkeys.py` | `RegisterHotKey` and, for Esc Esc, Raw Input (no keyboard hook). |
| `overlay.py`, `entry.py` | One small layered window per sprite, never focused, click-through except for its buttons; the text box with recent requests and learned tasks. |
| `accessibility.py` | Exact button positions from UI Automation. |
| `launcher.py` | Instant commands, volume, `open_target`. Starts only installed apps and web links. |
| `video.py` | Software H.264 by default; `video_encoder = "hardware"` tries NVENC, Quick Sync, AMF and Media Foundation. |
| `tray.py`, `app.py` | Icon and menu next to the clock; start-up, settings reload, monitor changes, `doctor`. |
| `settings_ui.py`, `home.py` | The window: Home, settings and first-run setup (PySide6), in its own process. |
| `teach_source.py` | "Watch me": clicks and keys from Raw Input, without passwords, private apps and OpenDive's own windows. |
| `pages.py` | The Apps, Routines, Watch me, Cost and Privacy pages. |
| `connections.py` | Connected apps: MCP over HTTPS, OAuth sign-in in the browser, keys encrypted with DPAPI. |
| `quick.py` | Everyday commands without the model: timers, windows, music, brightness, folders, settings pages. |
| `planner.py` | Routines and reminders (`planner.json`). |
| `files.py` | Finds files (Windows Search, else the usual folders) and opens documents, never programs. |
| `desktop.py` | Work without clicking: windows, clipboard, reading and writing documents, web pages, PowerShell, speech. |
| `app_icon.py`, `shortcuts.py` | Draws `opendive.ico`; desktop, Start menu and taskbar shortcuts. |
| `theme.py` | Dark colours of the window. |
| `speech.py` | The microphone in voice mode, volume, languages and names, yes / no / stop in many languages. |
| `dictation.py` | Press, speak, done: records one request until you pause. |
| `providers.py` | Claude, Grok, Mistral, Groq, DeepSeek, OpenRouter, Ollama, own address: addresses, prices, the check, errors in plain words. |
| `more_engine.py` | Doing tasks with them: the shared element engine with the tools and the wording of Windows. |
| `voices.py` | Who listens when the provider cannot, and which voice reads a reply. |
| `spend.py` | Estimated cost per day and month (`spending.json`). The daily limit is `opendive/spend.py`. |
| `privacy.py` | Blacks out private windows in every picture. |
| `toolbox.py` | Offers all of the above to the action model. |
| `link.py` | Connection between the app and its window: JSON over a named pipe with a random key. |
| `process.py` | Log file, single instance, start with Windows. |
| `prompts.py` | Windows wording for the shared model instructions. |

Files on the PC: settings and API key in `%APPDATA%\opendive\config.toml`, log in `%LOCALAPPDATA%\OpenDive\opendive.log`.
Connected apps are in the first folder too: `connections.json`, `connections.key` and `sign-ins`; only your Windows account can
decrypt them.

## Other AI companies

`provider` in `[opendive]` is `openai`, `gemini`, `anthropic`, `xai`, `mistral`, `groq`, `deepseek`, `openrouter`, `ollama` or `custom`.
The last eight have a table of their own; the environment variables `ANTHROPIC_API_KEY`, `XAI_API_KEY`, ... work as well.

    [opendive]
    provider = "anthropic"
    voice_service = ""             # who listens: openai, groq, mistral, gemini; "" = whichever has a key
    speech_language = "de,en"      # "" = the languages set up in Windows
    reply_language = ""            # "" = the language of the request

    [anthropic]
    api_key = "..."
    model = "claude-opus-5-6"

    [custom]
    base_url = "http://localhost:1234/v1"
    model = "..."
    price_in = 0.5                 # optional, USD per 1M tokens; without it OpenDive counts tokens
    price_out = 1.5

* The model has to see pictures and call tools. The lists come from the provider, because the names change often.
* Prices are built in for Claude and Grok, and OpenRouter reports them. For the rest `daily_token_cap` is the limit, not the one in dollars.
* Claude Opus 5.6 needs an account with the normal 30 days of data retention. If a Claude model declines a harmless request by mistake,
  the API lets another Claude model answer (`fallbacks`, see `providers.py`).

## Good to know

* The overlay asks Windows to leave it out of screenshots (`SetWindowDisplayAffinity`), so the model sees what is under
  it and your own screenshot tool does not show it either. The log says whether Windows agreed.
* Windows blocks input to programs that run as administrator and to permission prompts. OpenDive says so when it happens.
* What OpenDive reads from a connected app goes to the AI model, like a screenshot does. Text from there is treated as
  untrusted, and changes are asked for unless you switch that off.
* The model can read documents on this PC, except in folders for settings and keys (`AppData`, `.ssh`, ...), and public web
  pages, not addresses in your own network. PowerShell commands run as you, after a click on Yes; a spoken yes does not count.
* If your microphone sounds worse with the filters of Windows, switch off "Reduce noise and echo" under Voice.
* `process.VERSION` goes up with every download: a newer copy ends an older one that is still running.
* "Watch me" keeps clicks, typing and small pictures in `%APPDATA%\opendive\skills`, on this PC only. Typing is kept only when
  Windows says that the field is not a password field. A password typed into a terminal or a game cannot be recognised.
* Private windows are matched by program name or by words in the window title. Where another window lies over a private one,
  a little more than necessary is black. Taskbar and Alt+Tab previews are not covered.
* Text recognition is optional: `winget install UB-Mannheim.TesseractOCR` helps the Luna and Gemini models.
* Click calibration is not needed; it is in the menu if clicks are ever off.

## Working on it

`pytest` runs the logic tests on any OS and the desktop tests (`tests/test_windows_port.py`) on Windows. Render every
setup and settings screen, on any OS:

    QT_QPA_PLATFORM=offscreen python -c "from opendive.platforms.windows.settings_ui import render_previews as r; from pathlib import Path; r('out', Path('test.toml'))"
