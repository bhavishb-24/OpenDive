# API notes: what is verified vs. assumed (Dec 23 2026)

Sources: developers.openai.com guides `live`, `voice-webrtc?api=live`, `live-delegation` (client mode),
`voice-websockets?api=live`, `tools-computer-use`, `tools-computer-use-integration`, `pricing`, model pages
(`gpt-6.1-terra`, `gpt-6-luna`, `models/all`), and the type definitions in openai-python 3.76 (`openai/types/live/*`).

## Verified against docs / SDK types
- `POST /v1/live/sessions` body `{"session": {...}, "transport": {"type": "webrtc", "sdp": offer}}` →
  201 `{"session": {"id"}, "transport": {"type": "webrtc", "sdp": answer}}` (SDK: `client.live.create`).
- Data channel label `oai-events`; don't send `session.start` on WebRTC; wait for `session.started`;
  no `audio.format` for WebRTC; video = send-only transceiver negotiated before the offer, H.264;
  `session.close` → `session.closed` with final usage.
- Client delegation `{"type": "client", "acknowledgement_delay_ms"}`; `session.delegation.created`
  (metadata only, `delegation.id`, `target`), `session.input_transcript.delta` / `session.output_transcript.delta`,
  `session.commentary.append` / `session.thinking.append` / `session.instructions.append` with `event_id`,
  `delegation_id`, plain-string `content` (≤ 500 tokens), `session.input_audio.mute|unmute`,
  `session.usage.updated` (cumulative `seconds`, `active_seconds`, `paused_seconds`), `session.paused|resumed`.
- `wake_policy: {"type": "speech"}` + `idle_timeout_s` (standby) — from SDK `MediaSessionConfigParam`.
- GPT-Live does not forward video frames to a client-delegation backend → we feed the engine our own frames.
- Responses computer tool: `tools=[{"type": "computer"}]`, `computer_call.actions[]` (click, double_click,
  drag(path[{x,y}]), move, scroll(scroll_x, scroll_y), keypress(keys), type(text), wait, screenshot),
  `keys` on mouse actions = held modifiers, `computer_call_output` with
  `{"type": "computer_screenshot", "image_url": data-url, "detail": "original"}`, `previous_response_id`,
  `pending_safety_checks` / `acknowledged_safety_checks`, xdotool key/button/scroll mappings.
- Prices: gpt-live-1.2 $0.05/min audio, +$0.02 video, $0.02 standby; terra $1/$5; luna $0.10/$0.50.

## Assumed (isolated, easy to change)
- `engine.py` mixes the `computer` tool with our function tools (annotations) in one request and passes
  `parallel_tool_calls=True`. Docs show both tool kinds but not together in one sample. If the API rejects
  it, drop `parallel_tool_calls` first.
- `wait` action has no duration field in the SDK type; we wait 1 s (docs' samples use 2 s).
- Computer actions are not streamed as deltas in the public API (no such event type in the SDK); we execute
  each `computer_call` on `response.output_item.done`, before `response.completed`.
- Zoom-refine uses Structured Outputs (`text.format` json_schema) with `reasoning.effort = "none"`.
- Cost pill numbers are estimates computed locally from usage events.

## v0.2 additions (Dec 23 2026)

### Computer tool fields we rely on
- Request: `tools=[{"type": "computer"}, ...function tools]` — no display size / environment fields; the model
  reads coordinates off the screenshot we send, and we map them back to the screen (downscale factor +
  calibration affine).
- `computer_call`: `call_id`, `actions[]` (each with `type` plus `x`, `y`, `button`, `keys`, `path`,
  `scroll_x`/`scroll_y`, `text` as applicable), `pending_safety_checks[]` (`id`, `code`, `message`).
- `computer_call_output`: `call_id`, `output = {"type": "computer_screenshot", "image_url": "data:image/...",
  "detail": "original"}`, plus `acknowledged_safety_checks` when we accepted a check.
- Set-of-marks adds a strict function tool `click_element {id, button, double}` (all fields required,
  `additionalProperties: false`); the marks are drawn into the screenshot image itself, the legend is text.

### `previous_response_id`
- Each step sends only the new `computer_call_output` / `function_call_output` items with
  `previous_response_id` of the last response; the server keeps the rest of the chain.
- A chain is pinned to one model, tool list and instructions (`_TaskCtx`). A mid-task model switch starts a new
  chain with a short hand-over of the actions done so far instead of reusing the old id.

### Prompt caching
- The cacheable prefix is everything that does not change between steps of a task: instructions, then the tool
  list, then the earlier turns of the chain. We keep instructions and tools byte-identical within a task
  (fixed per `_TaskCtx`, tools in a fixed order) so later steps hit the cache; the newest screenshot is always
  the uncached tail.
- Cached input is billed at the model's cached price (Terra $0.05/M, Luna $0.01/M). Read from
  `usage.input_tokens_details.cached_tokens`.
- **Cache writes cost 1.25× input** (prompt-caching guide, 30-min cache, GPT-5.6+ models).
  `usage.input_tokens_details.cache_write_tokens` is read "when available"; when the API does not report it, the
  cost pill under-counts by up to 0.25× of those tokens. `CACHE_WRITE_MULTIPLIER` in `config.py`.

### GPT-Live: no text-only output
- GPT-Live always produces audio; there is no text-only output modality. In `reply_mode = "bubbles"` (default)
  the remote audio track is still received and read (an unread aiortc track buffers without limit) but the
  frames are dropped and no output stream is opened; the reply comes from `session.output_transcript.delta` and
  is shown as a bubble. Audio minutes are billed the same either way.

### Guide tools — untested against the live API
- `point_to`, `show_bubble`, `draw_shape`, `write_text`, `move_annotation`, `remove_annotation` are strict
  function tools whose optional fields are declared **nullable** (`"type": ["integer", "null"]`,
  `["string", "null"]`, `["array", "null"]`) and listed in `required`, as Structured Outputs requires.
  This passes our schema checks and mock tests but has **not been run against the live Responses API**. If the
  API rejects a schema, set `"strict": false` on that tool first.
- Mixing these with the `computer` tool and `parallel_tool_calls=True` is the same assumption as v0.1 (above).

## v0.3 additions (Dec 23 2026)

### OpenAI path (unchanged contracts)
- Terra/Luna requests are byte-identical to v0.2 for normal tasks. New: the HTTP client keeps connections alive for
  300 s (`httpx.Limits(keepalive_expiry=300)`; httpx's default is 5 s) and a `models.retrieve(action_model)` GET is
  sent once per 15 s while the user speaks, to have a warm TLS connection ready (assumed harmless; a failure is ignored).
- Early-started tasks add no API fields; the click guard is local (compares the screenshot the model saw with a fresh
  grab around the target before clicking).

### Gemini - verified (ai.google.dev/gemini-api/docs/computer-use, .../live-api, release notes; google-genai 3.12 types)
- Computer Use models listed in the docs (Dec 2026): Gemini 4 family and `gemini-helium` (GA Dec 18 2026 on free and
  paid tiers, "succeeding gemini-4-hydrogen ... computer use"); the docs' samples call `gemini-4-hydrogen`;
  `gemini-4-argon` is deprecated (routes to Carbon). Default here: `gemini-helium`; offered: hydrogen, 3.8-flash.
- Coordinates: normalized grid, integers 0-999; samples scale with `x / 1000 * width`. We do the same against the
  screenshot we sent, then apply OpenDive's calibration affine + snapping exactly like the OpenAI path.
- Desktop environment (`ENVIRONMENT_DESKTOP`) actions and args: click, double_click, triple_click, middle_click,
  right_click, mouse_down, mouse_up, move (x, y); type(text, press_enter); drag_and_drop(start_x, start_y, end_x, end_y);
  wait(seconds); press_key(key); key_down/key_up(key); hotkey(keys[]); take_screenshot;
  scroll(x, y, direction, magnitude_in_pixels). Every action may carry `intent` and `safety_decision`
  (`require_confirmation` -> reply with `safety_acknowledgement`). Custom function declarations may be added next to
  the computer_use tool (we add the guide/annotation tools and click_element).
- SDK types: `types.Tool(computer_use=types.ComputerUse(environment=ENVIRONMENT_DESKTOP, excluded_predefined_functions,
  enable_prompt_injection_detection, disabled_safety_policies))`; `FunctionResponse(id, name, response, parts=[
  FunctionResponsePart(inline_data=FunctionResponseBlob(mime_type, data))])`; `ThinkingConfig(thinking_level)`.
- Live: `gemini-live-1` (GA, free + paid tiers) supports BidiGenerateContent over WebSocket (google-genai
  `client.aio.live.connect`). Input audio 16-bit PCM 16 kHz, video JPEG <= 1 fps, output audio 24 kHz PCM, text
  transcripts. SDK `LiveConnectConfig` fields used: response_modalities, system_instruction, tools (function
  declarations with `behavior=NON_BLOCKING`), input/output_audio_transcription, context_window_compression
  (sliding window), session_resumption(handle); server messages: server_content (input/output_transcription,
  model_turn audio, interrupted, turn_complete), tool_call, session_resumption_update, go_away, usage_metadata.
  `send_realtime_input(audio=Blob, video=Blob)`, `send_tool_response(function_responses=[...])`,
  `FunctionResponseScheduling.WHEN_IDLE`.

### Gemini - assumed (not run against the live API from here)
- We use `generateContent` (streaming) with the computer_use tool rather than the newer Interactions API the docs'
  samples use. Google Cloud's page shows `generate_content(... computer_use ...)` and the SDK types support it; if a model
  rejects it, switching `_gemini_step` to `client.interactions.create` is isolated to `gemini.py`.
- The screenshot is returned inside the LAST function response's `parts` (inline_data); older screenshots are
  dropped from the history (keep 3).
- `thinking_level` "low" (default speed) / "minimal" (fastest) is accepted by the Computer Use models.
- `scroll.magnitude_in_pixels` is read on the same 0-999 scale as coordinates (converted to screenshot pixels).
- Key names in press_key/hotkey ("Enter", "control", "Control+L") map through OpenDive's xdotool-style keymap.
- Input transcription arrives incrementally while the user speaks (used for early start); `interim_input_transcription`
  is ignored.
- Free tier: the Live model is documented on the free tier; one third-party guide states Computer Use is NOT in the free
  tier (unverified). 429/RESOURCE_EXHAUSTED and 5xx are retried with the server's retryDelay or exponential backoff
  (`gemini_max_retries`, default 4) and a toast; Live reconnects with the session-resumption handle.
- Prices: no Gemini prices are built in (they change); the pill shows tokens unless `price_gemini_in_per_m` /
  `price_gemini_out_per_m` are set.

### X11 pieces (verified on Xvfb here, not on the user's Xubuntu)
- MPX: `xinput create-master opendive`, XI2 `XISetClientPointer` (opcode 44) on our injection connection so XTest
  pointer events drive the new master; `XIDefineCursor` (opcode 46) blanks its sprite on the windows it visits.
  Verified on Xvfb: the second pointer moves independently, the core pointer stays put, the master is removed.
- XDamage on the root (BoundingBox level) gates capture; if a compositor hides window damage from the root, the
  periodic verification grab notices and gating switches itself off.
- VAAPI: `ffmpeg -vaapi_device /dev/dri/renderD128 ... -c:v h264_vaapi -bf 0 -aud 1 [-async_depth 1]`; not testable
  here (no GPU) - covered by a fake-ffmpeg test and an automatic fallback to x264 ultrafast.

## Gemini on macOS / element engine (checked live, Dec 23 2026)

- google-genai 3.12 builds the Live URL with API `v1` by default and gets HTTP 404; `v1beta` and `v1alpha` connect. Live
  models do not appear in `models.list()`.
- `session.receive()` ends after every completed turn. That is not a disconnect: call it again.
- Live video input is individual images, at most 1 per second. Audio is a continuous 16 kHz stream.
- The OpenAI-compatible endpoint (`/v1beta/openai/`) accepts images, tools, `tool_choice = "required"` and
  `reasoning_effort`. On generated test screens with numbered elements, `gemini-3.5-flash-lite` and
  `gemini-3.1-flash-lite` clicked the right target 10 out of 10 times; most answers took 1-3 s, some stalled for 12 s or
  more, hence the 8 s limit and the fallback list.
- Computer Use on the same day: `gemini-4-hydrogen` 4-8 s per action, `gemini-helium` 5 s, a timeout or HTTP 503.

## v0.4 additions (Dec 23 2026)

### `update_plan` (our function tool, not an OpenAI/Gemini built-in)
- Strict function tool `{steps: [{label, status: pending|active|done|failed}]}` appended last to the tool list so
  earlier cached prefixes stay byte-identical; the instructions gain a short "Live plan" section only when
  `live_plan = true`. Assumed: models call it unprompted for 3+ step tasks as instructed. If a model never calls it,
  nothing breaks (no plan is shown).

### xdg-desktop-portal (Wayland)
- Followed the portal docs (flatpak.github.io/xdg-desktop-portal): Request/Response pattern with predicted request
  paths; `ScreenCast` v4+ `persist_mode`/`restore_token`; `RemoteDesktop` v2 `SelectDevices` persistence (when input
  is shared, persistence goes on SelectDevices, not SelectSources); `NotifyPointerMotionAbsolute(o a{sv} u d d)`,
  `NotifyPointerButton(o a{sv} i u)` with evdev codes, `NotifyPointerAxisDiscrete(o a{sv} u i)`,
  `NotifyKeyboardKeysym(o a{sv} i u)`; `OpenPipeWireRemote` returns an fd (Gio unix fd list); `GlobalShortcuts`
  `CreateSession` / `BindShortcuts(o a(sa{sv}) s a{sv})` / `Activated(o s t a{sv})`.
- Assumed / untested on real hardware: stream coordinates equal screen pixels (no fractional scaling); a single
  monitor stream (`multiple = false`); GStreamer `pipewiresrc fd=… path=<node>` caps negotiation to BGRx.
