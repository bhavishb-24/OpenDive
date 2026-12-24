"""Gemini provider (v0.3): used INSTEAD of OpenAI when provider = "gemini" (no mixing).

  * GeminiActionEngine  - Gemini Computer Use (generateContent + tools=[computer_use(ENVIRONMENT_DESKTOP)]),
                          same engine interface as ActionEngine: calibration, set-of-marks/snapping, zoom-refine,
                          guide tools, early-start click confirmation, verification.
  * GeminiLiveSession   - Gemini Live API (BidiGenerateContent over WebSocket via google-genai) for voice + screen
                          video (JPEG <= 1 fps); computer work is delegated through a NON_BLOCKING function tool.

Verified against ai.google.dev (Dec 23 2026) and the installed google-genai SDK types; see docs/API_NOTES.md:
  coordinates are normalized 0-999 (x/1000*width), desktop actions: click, double_click, triple_click,
  middle_click, right_click, mouse_down, mouse_up, move, type(text, press_enter), drag_and_drop(start_x, start_y,
  end_x, end_y), wait(seconds), press_key(key), key_down, key_up, hotkey(keys), take_screenshot,
  scroll(x, y, direction, magnitude_in_pixels); every action may carry `intent` and `safety_decision`
  (require_confirmation -> reply with safety_acknowledgement).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import numpy as np

from . import bus, host
from .annotations import ANNOTATION_TOOLS
from .capture import crop_native, encode_image, frame_difference, resize_rgb
from .config import Config, grounding_mode
from .engine import (BACKEND_PROMPT, CLICK_ELEMENT_TOOL, REFINE_PROMPT, ActionEngine, TaskResult, _draw_crosshair,
                     _StepState, _TaskCtx)
from .geometry import CoordinateMapper
from .guide import GUIDE_TOOLS
from .plan import PLAN_PROMPT, PLAN_TOOL
from .host import localize_prompt
from .live import LIVE_INSTRUCTIONS, LiveSession
from .safety import Risk

log = logging.getLogger("opendive.gemini")

NORM = 1000.0          # docs: "scale them from the normalized 1000x1000 coordinates" (values 0-999)

GEMINI_PROMPT = BACKEND_PROMPT.replace("Coordinates you emit are pixels of the most recent screenshot. ", "").replace(
    "with the computer tool", "with the computer use tool") + """

## Gemini specifics
- Coordinates are on the normalized 0-999 grid of the most recent screenshot (0,0 top-left, 999,999 bottom-right).
- This is a full Linux desktop (XFCE), not only a browser: use hotkey / press_key for shortcuts (ctrl+l, ctrl+t,
  alt+left), and the app launcher (super) to open apps."""


def make_client(api_key: str):
    """google-genai 3.x talks to API v1 by default, where Live does not exist (HTTP 404) - ask for v1beta."""
    from google import genai
    from google.genai import types

    return genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version="v1beta"))


def _decl(tool: dict):
    """OpenAI function tool dict -> Gemini FunctionDeclaration."""
    from google.genai import types

    return types.FunctionDeclaration(name=tool["name"], description=tool.get("description", ""),
                                     parameters_json_schema=tool.get("parameters") or {"type": "object", "properties": {}})


def _usage_dict(um) -> dict | None:
    if um is None:
        return None
    g = (lambda k: int(getattr(um, k, 0) or 0)) if not isinstance(um, dict) else (lambda k: int(um.get(k) or 0))
    return {"input_tokens": g("prompt_token_count") + g("tool_use_prompt_token_count"),
            "output_tokens": g("candidates_token_count") + g("thoughts_token_count") + g("response_token_count"),
            "input_tokens_details": {"cached_tokens": g("cached_content_token_count")}}


def retry_delay_s(err: Exception, attempt: int) -> float | None:
    """Seconds to wait before retrying a Gemini call, or None when it should not be retried."""
    code = getattr(err, "code", None)
    msg = str(err)
    if code not in (429, 500, 502, 503, 504) and "RESOURCE_EXHAUSTED" not in msg and "UNAVAILABLE" not in msg:
        return None
    m = re.search(r"retry(?:Delay|_delay)?['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", msg, re.I) or \
        re.search(r"retry in (\d+(?:\.\d+)?)\s*s", msg, re.I)
    for d in (getattr(err, "details", None) or []) if isinstance(getattr(err, "details", None), list) else []:
        if isinstance(d, dict) and str(d.get("retryDelay", "")).endswith("s"):
            try:
                return min(60.0, float(d["retryDelay"][:-1]))
            except ValueError:
                pass
    if m:
        return min(60.0, float(m.group(1)))
    return min(30.0, 1.5 * (2 ** attempt))


class GeminiActionEngine(ActionEngine):
    """Same contract as ActionEngine (run_task, cancel, steer, locate, prewarm), Gemini Computer Use inside."""

    provider = "gemini"

    def __init__(self, cfg: Config, client: Any, *a, **kw):
        super().__init__(cfg, client, *a, **kw)

    # model name used everywhere ActionEngine reads cfg.action_model
    @property
    def model(self) -> str:
        return self.cfg.gemini_action_model

    def _new_ctx(self, task: str) -> _TaskCtx:
        from .commands import classify_intent

        model = self.model
        mode = grounding_mode(self.cfg, model)
        if mode != "off" and (self.grounder is None or not getattr(self.grounder, "enabled", False)):
            mode = "off"
        intent = classify_intent(task) if self.cfg.guide_enforce else "act"
        tools = [*ANNOTATION_TOOLS, *GUIDE_TOOLS] + ([CLICK_ELEMENT_TOOL] if mode == "marks" else [])
        if self.toolbox is not None:
            tools += self.toolbox.tools()
        if getattr(self.cfg, "live_plan", True):
            tools.append(PLAN_TOOL)
        return _TaskCtx(model, mode, intent, tools)

    def _gen_config(self, ctx: _TaskCtx, effort: str | None = None):
        from google.genai import types

        tools = [types.Tool(computer_use=types.ComputerUse(environment=types.Environment.ENVIRONMENT_DESKTOP)),
                 types.Tool(function_declarations=[_decl(t) for t in ctx.tools])]
        kw: dict = {"system_instruction": localize_prompt(GEMINI_PROMPT) + (PLAN_PROMPT if getattr(self.cfg, "live_plan", True) else "")
                    + (self.toolbox.prompt() if self.toolbox is not None else ""), "tools": tools,
                    "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True)}
        lvl = effort or ("minimal" if self.cfg.speed == "fastest" else "low")
        kw["thinking_config"] = types.ThinkingConfig(thinking_level=lvl)
        return types.GenerateContentConfig(**kw)

    async def _call(self, fn, *args, **kw):
        """Run a Gemini call with free-tier-friendly retries on 429 / 5xx."""
        attempt = 0
        while True:
            try:
                return await fn(*args, **kw)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                d = retry_delay_s(e, attempt)
                if d is None or attempt >= self.cfg.gemini_max_retries:
                    raise
                attempt += 1
                log.warning("Gemini busy/rate-limited (%s); retry %d in %.0f s", str(e)[:120], attempt, d)
                self.ui.toast(f"Gemini rate limit · retrying in {d:.0f} s")
                await asyncio.sleep(d)

    async def _warm(self) -> None:
        try:
            await asyncio.wait_for(self.client.aio.models.get(model=self.model), 5)
        except Exception as e:
            log.debug("gemini warm-up failed (harmless): %s", e)

    def prewarm(self) -> None:
        now = time.monotonic()
        if now - self._last_warm < 15.0:
            return
        self._last_warm = now
        try:
            loop = asyncio.get_running_loop()
            if self.cfg.warm_connections:
                self._warm_task = loop.create_task(self._warm())
        except RuntimeError:
            pass
        if self.cfg.precompute_marks and self.grounder is not None and grounding_mode(self.cfg, self.model) != "off":
            f = self.capture.latest
            if f is not None:
                self.grounder.submit(f)

    def _legend_map(self, to_model, mw: int, mh: int):
        return lambda x, y: tuple(v / d * NORM for v, d in zip(to_model(x, y), (mw, mh)))

    # ------------------------------------------------------------------ images
    def _img_part(self, img):
        from google.genai import types
        import base64

        head, b64 = img.url.split(",", 1)
        mime = head[5:].split(";")[0]
        return types.Part.from_bytes(data=base64.b64decode(b64), mime_type=mime), mime, base64.b64decode(b64)

    # ------------------------------------------------------------------ main loop
    async def _loop(self, task: str, context: str, progress) -> TaskResult:
        from google.genai import types

        self.ui.set_status(bus.THINKING)
        self._actlog = []
        ctx = self._new_ctx(task)
        self._ctx = ctx
        timing: dict = {}
        frame = self.capture.latest_or_grab()
        img, marks, legend_txt = self._model_image(frame, ctx, timing)
        mapper = CoordinateMapper(frame.region, img.scale, self.calibration)
        text = (f"{context.strip()}\n\n" if context.strip() else "") + f"Task: {task.strip()}\n" + \
            self._header(frame, img.width, img.height)
        extra = self._intro_lines(ctx) + ([f"Marks (0-999 grid): {legend_txt}"] if legend_txt else [])
        if extra:
            text += "\n" + "\n".join(extra)
        part, _, _ = self._img_part(img)
        contents: list = [types.Content(role="user", parts=[types.Part(text=text), part])]
        self._last_sent = (frame, img)
        step = 0
        while True:
            step += 1
            if step > self.cfg.max_steps:
                return TaskResult("failed", "That took more steps than I allow for one task, so I stopped.", step)
            if self.cfg.gemini_action_model != ctx.model:      # in-app model switch
                ctx = self._new_ctx(task)
                self._ctx = ctx
            st = _StepState(frame=frame, mapper=mapper, marks=marks)
            st.img = img
            t_req = time.monotonic()
            model_parts, calls = await self._gemini_step(contents, st, ctx, progress)
            t_model = time.monotonic()
            if st.stop:
                st.stop.steps = step
                return st.stop
            contents.append(types.Content(role="model", parts=model_parts or [types.Part(text="(no output)")]))
            if not calls:
                self._log_step(step, ctx, t_req, t_model, st, timing, 0.0)
                summary = " ".join(m.strip() for m in st.messages if m.strip()) or "Done."
                return TaskResult("needs_input" if summary.rstrip().endswith("?") else "done", summary, step)
            # observe
            self.ui.set_status(bus.THINKING)
            p = self.cfg.profile
            t_settle = time.monotonic()
            if st.acted:
                self.capture.boost(1.5)
                new_frame = await asyncio.to_thread(self.capture.wait_settled, st.acted_mono or time.monotonic(), 0.6,
                                                    1.2 if p.verify_after_action else 0.4, p.settle_ms / 1000.0)
            else:
                new_frame = self.capture.latest_or_grab()
            settle_ms = (time.monotonic() - t_settle) * 1000
            if p.verify_after_action and st.last_click_screen and st.acted:
                note = self._verify_click(frame, new_frame, st.last_click_screen, mapper)
                if note:
                    st.notes.append(note.replace(") .", ")."))
                    hint = getattr(self.inp, "click_had_no_effect", None)
                    if hint is not None:
                        try:
                            hint(*st.last_click_screen)
                        except Exception:
                            pass
            if st.blocked:
                st.notes.append("Guide mode: clicks, typing and key presses were NOT executed. Point with point_to.")
            frame = new_frame
            timing = {}
            img, marks, legend_txt = self._model_image(frame, ctx, timing)
            mapper = CoordinateMapper(frame.region, img.scale, self.calibration)
            self._log_step(step, ctx, t_req, t_model, st, timing, settle_ms)
            part, mime, raw = self._img_part(img)
            responses = []
            for i, (call, result) in enumerate(calls):
                fr_kw: dict = {"id": call.id, "name": call.name, "response": result}
                if i == len(calls) - 1:
                    fr_kw["parts"] = [types.FunctionResponsePart(inline_data=types.FunctionResponseBlob(mime_type=mime, data=raw))]
                responses.append(types.Part(function_response=types.FunctionResponse(**fr_kw)))
            notes = [self._header(frame, img.width, img.height)] + st.notes
            if legend_txt:
                notes.append(f"Marks: {legend_txt}")
            while self._steer:
                notes.append("User update (takes priority): " + self._steer.pop(0))
            contents.append(types.Content(role="user", parts=responses + [types.Part(text="\n".join(notes))]))
            self._last_sent = (frame, img)
            _trim_history(contents, keep_images=3)

    async def _gemini_step(self, contents: list, st: _StepState, ctx: _TaskCtx, progress):
        """Stream one model turn; execute each function call the moment it arrives. Returns (parts, calls)."""
        cfg = self._gen_config(ctx)
        t0 = time.monotonic()
        stream = await self._call(self.client.aio.models.generate_content_stream, model=ctx.model, contents=contents,
                                  config=cfg)
        parts: list = []
        calls: list = []
        usage = None
        async for chunk in stream:
            if getattr(chunk, "usage_metadata", None) is not None:
                usage = chunk.usage_metadata
            for cand in (chunk.candidates or [])[:1]:
                for part in (cand.content.parts if cand.content and cand.content.parts else []):
                    parts.append(part)
                    if part.function_call is not None:
                        if not st.first_item_ms:
                            st.first_item_ms = (time.monotonic() - t0) * 1000
                        if st.stop:
                            calls.append((part.function_call, {"status": "skipped"}))
                            continue
                        result = await self._exec_call(part.function_call, st, progress)
                        calls.append((part.function_call, result))
                    elif part.text and not getattr(part, "thought", False):
                        st.messages.append(part.text)
        self.costs.add_usage(_usage_dict(usage))
        self.ui.set_cost(self.costs.label())
        return parts, calls

    # ------------------------------------------------------------------ executing Gemini actions
    def _to_model_px(self, st: _StepState, x, y) -> tuple[float, float]:
        img = st.img
        return float(x) / NORM * img.width, float(y) / NORM * img.height

    async def _exec_call(self, call, st: _StepState, progress) -> dict:
        name = call.name or ""
        args = dict(call.args or {})
        result: dict = {"status": "ok"}
        sd = args.pop("safety_decision", None)
        args.pop("intent", None)
        if isinstance(sd, dict) and sd.get("decision") == "require_confirmation":
            if self.cfg.api_safety_checks == "acknowledge" or await self._confirm(
                    Risk("other", f"Gemini flagged: {sd.get('explanation', 'needs confirmation')}. Continue?"), progress):
                result["safety_acknowledgement"] = "true"
            else:
                st.stop = TaskResult("denied", "Okay, I won't do that.")
                return {"status": "denied by user"}
        ours = self.toolbox is not None and self.toolbox.owns(name)
        if ours or name in {t["name"] for t in (*ANNOTATION_TOOLS, *GUIDE_TOOLS, CLICK_ELEMENT_TOOL, PLAN_TOOL)}:
            item = {"type": "function_call", "name": name, "arguments": json.dumps(args if ours else _denorm_tool_args(args, st, self)),
                    "call_id": call.id}
            before = len(st.calls_out)
            await self._do_function_call(item, st, progress)
            out = st.calls_out[before:]
            del st.calls_out[before:]
            return {"status": out[0]["output"] if out else "ok"}
        a = self._gemini_action(name, args, st)
        if a is None:
            return {"status": f"error: unsupported action {name}"}
        ctx = getattr(self, "_ctx", None)
        if ctx is not None and ctx.intent == "guide" and a.get("type") in ("click", "double_click", "drag", "type",
                                                                          "keypress", "triple_click"):
            st.blocked += 1
            return {"status": "not executed: guide mode (point at it with point_to instead)"}
        self.ui.set_status(bus.WORKING)
        t0 = time.monotonic()
        try:
            if self._confirm_clicks and not st.acted and a["type"] in ("click", "double_click", "drag", "triple_click"):
                moved = await asyncio.to_thread(self._target_changed, a, st)
                if moved:
                    st.notes.append(moved)
                    return {"status": "not executed: the screen changed under the target"}
            if a["type"] == "triple_click":
                sx, sy = await self._precise_point(a["x"], a["y"], st)
                st.last_click_screen = (sx, sy)
                await asyncio.to_thread(self.inp.click, sx, sy, "left", None, 3)
            elif a["type"] in ("mouse_down", "mouse_up"):
                sx, sy = st.mapper.model_to_screen(a["x"], a["y"])
                await asyncio.to_thread(self.inp.move, sx, sy)
                await asyncio.to_thread(self.inp.b.button, 1, a["type"] == "mouse_down")
            elif a["type"] in ("key_down", "key_up"):
                from .input import keysym_name

                await asyncio.to_thread(self.inp.b.key, keysym_name(a["key"]), a["type"] == "key_down")
            elif a["type"] == "type_enter":
                await asyncio.to_thread(self.inp.type_text, a["text"])
                await asyncio.to_thread(self.inp.keypress, ["Return"])
            elif a["type"] != "noop":
                await self._do_action(a, st)
        except Exception as e:
            if e.__class__.__name__ == "Cancelled":
                raise
            st.notes.append(f"Executing {name} failed: {e}. Re-check the screen.")
            result["status"] = f"error: {e}"
        st.act_ms += (time.monotonic() - t0) * 1000
        if a["type"] not in ("noop", "wait"):
            st.acted = True
            st.acted_mono = time.monotonic()
            self._note_action(f"{name} {args}")
        return result

    def _gemini_action(self, name: str, args: dict, st: _StepState) -> dict | None:
        """Gemini action -> the OpenAI-shaped action dict ActionEngine._do_action executes (model px)."""
        def xy(kx="x", ky="y"):
            return self._to_model_px(st, args.get(kx, 0), args.get(ky, 0))

        if name in ("click", "click_at", "left_click"):
            x, y = xy()
            return {"type": "click", "x": x, "y": y, "button": "left"}
        if name in ("double_click",):
            x, y = xy()
            return {"type": "double_click", "x": x, "y": y}
        if name == "triple_click":
            x, y = xy()
            return {"type": "triple_click", "x": x, "y": y}
        if name in ("right_click", "middle_click"):
            x, y = xy()
            return {"type": "click", "x": x, "y": y, "button": name.split("_")[0]}
        if name in ("move", "hover_at", "mouse_move"):
            x, y = xy()
            return {"type": "move", "x": x, "y": y}
        if name in ("mouse_down", "mouse_up"):
            x, y = xy()
            return {"type": name, "x": x, "y": y}
        if name in ("type", "type_text_at"):
            text = str(args.get("text", ""))
            if "x" in args and "y" in args:          # legacy type_text_at: click the field, then type
                x, y = xy()
                return {"type": "click_type", "x": x, "y": y, "text": text, "enter": bool(args.get("press_enter"))}
            return {"type": "type_enter" if args.get("press_enter") else "type", "text": text}
        if name in ("drag_and_drop",):
            x0, y0 = self._to_model_px(st, args.get("start_x", args.get("x", 0)), args.get("start_y", args.get("y", 0)))
            x1, y1 = self._to_model_px(st, args.get("end_x", args.get("destination_x", 0)),
                                       args.get("end_y", args.get("destination_y", 0)))
            return {"type": "drag", "path": [{"x": x0, "y": y0}, {"x": x1, "y": y1}]}
        if name in ("wait", "wait_5_seconds"):
            secs = float(args.get("seconds", 5 if name == "wait_5_seconds" else 1) or 1)
            return {"type": "wait", "ms": min(10.0, secs) * 1000}
        if name in ("press_key",):
            return {"type": "keypress", "keys": [str(args.get("key", ""))]}
        if name in ("key_down", "key_up"):
            return {"type": name, "key": str(args.get("key", ""))}
        if name in ("hotkey", "key_combination"):
            keys = args.get("keys")
            if isinstance(keys, str):
                keys = re.split(r"\s*\+\s*", keys)
            return {"type": "keypress", "keys": [str(k) for k in (keys or [])]}
        if name in ("scroll", "scroll_at", "scroll_document"):
            direction = str(args.get("direction", "down")).lower()
            mag = float(args.get("magnitude_in_pixels", args.get("magnitude", 300)) or 300)
            mag_px = mag / NORM * st.img.height
            dx = {"left": -mag_px, "right": mag_px}.get(direction, 0)
            dy = {"up": -mag_px, "down": mag_px}.get(direction, 0)
            a = {"type": "scroll", "scroll_x": dx, "scroll_y": dy}
            if "x" in args and "y" in args:
                a["x"], a["y"] = xy()
            return a
        if name in ("take_screenshot", "open_web_browser", "search"):
            return {"type": "noop"}
        if name == "go_back":
            return {"type": "keypress", "keys": ["alt", "Left"]}
        if name == "go_forward":
            return {"type": "keypress", "keys": ["alt", "Right"]}
        if name == "navigate":
            return {"type": "navigate", "url": str(args.get("url", ""))}
        return None

    async def _do_action(self, a: dict, st: _StepState) -> None:
        t = a.get("type")
        if t == "click_type":
            await super()._do_action({"type": "click", "x": a["x"], "y": a["y"], "button": "left"}, st)
            await asyncio.to_thread(self.inp.keypress, ["ctrl", "a"])
            await asyncio.to_thread(self.inp.type_text, a["text"])
            if a.get("enter"):
                await asyncio.to_thread(self.inp.keypress, ["Return"])
            return
        if t == "navigate":
            from .platforms import current

            url = a.get("url", "")
            if url:
                try:
                    await asyncio.to_thread(current().open_target, url)
                except Exception as e:
                    log.warning("could not open %s: %s", url, e)
            return
        await super()._do_action(a, st)

    # ------------------------------------------------------------------ accuracy helpers (Gemini versions)
    async def refine(self, frame, fx: float, fy: float, crop: int = 224, zoom: int = 3, max_shift: int = 48):
        from google.genai import types

        rgb, x0, y0 = crop_native(frame, fx, fy, crop)
        h, w = rgb.shape[:2]
        big = resize_rgb(rgb, w * zoom, h * zoom).copy()
        cx, cy = int((fx - x0) * zoom), int((fy - y0) * zoom)
        _draw_crosshair(big, cx, cy)
        data, mime = encode_image(big, 0)
        model = self.cfg.gemini_refine_model or self.model
        resp = await self._call(self.client.aio.models.generate_content, model=model, contents=[types.Content(
            role="user", parts=[types.Part(text=f"Crop is {w * zoom}x{h * zoom} px. Crosshair at ({cx}, {cy}). "
                                               "Answer in this crop's pixel coordinates."),
                                types.Part.from_bytes(data=data, mime_type=mime)])],
            config=types.GenerateContentConfig(system_instruction=REFINE_PROMPT, response_mime_type="application/json",
                                               response_json_schema={"type": "object", "properties": {
                                                   "x": {"type": "integer"}, "y": {"type": "integer"},
                                                   "found": {"type": "boolean"}}, "required": ["x", "y", "found"]},
                                               thinking_config=types.ThinkingConfig(thinking_level="minimal")))
        self.costs.add_usage(_usage_dict(getattr(resp, "usage_metadata", None)))
        pt = json.loads(resp.text or "{}")
        if not pt.get("found"):
            return fx, fy
        rx, ry = x0 + pt["x"] / zoom, y0 + pt["y"] / zoom
        if abs(rx - fx) > max_shift or abs(ry - fy) > max_shift:
            return fx, fy
        return rx, ry

    async def locate(self, image_url: str, instruction: str):
        """Calibration: where would Gemini click? Returns model-image pixels (like the OpenAI engine)."""
        from google.genai import types
        import base64

        head, b64 = image_url.split(",", 1)
        raw = base64.b64decode(b64)
        mime = head[5:].split(";")[0]
        try:
            from PIL import Image
            import io

            iw, ih = Image.open(io.BytesIO(raw)).size
        except Exception:
            iw, ih = 1000, 1000
        cfg = types.GenerateContentConfig(
            system_instruction="You are being calibrated. Respond with exactly one click on the requested target.",
            tools=[types.Tool(computer_use=types.ComputerUse(environment=types.Environment.ENVIRONMENT_DESKTOP))],
            thinking_config=types.ThinkingConfig(thinking_level="low"))
        resp = await self._call(self.client.aio.models.generate_content, model=self.model, contents=[types.Content(
            role="user", parts=[types.Part(text=instruction), types.Part.from_bytes(data=raw, mime_type=mime)])], config=cfg)
        self.costs.add_usage(_usage_dict(getattr(resp, "usage_metadata", None)))
        for cand in (resp.candidates or [])[:1]:
            for part in (cand.content.parts or []):
                fc = part.function_call
                if fc is not None and fc.args and "x" in fc.args and "y" in fc.args:
                    return int(round(float(fc.args["x"]) / NORM * iw)), int(round(float(fc.args["y"]) / NORM * ih))
        return None


def _denorm_tool_args(args: dict, st: _StepState, eng: GeminiActionEngine) -> dict:
    """Our guide/annotation tools take model-image pixels; Gemini thinks in 0-999. Convert coordinate fields."""
    out = dict(args)
    W, H = st.img.width, st.img.height
    for k in ("x", "x1", "x2"):
        if isinstance(out.get(k), (int, float)):
            out[k] = out[k] / NORM * W
    for k in ("y", "y1", "y2"):
        if isinstance(out.get(k), (int, float)):
            out[k] = out[k] / NORM * H
    if isinstance(out.get("radius"), (int, float)):
        out["radius"] = out["radius"] / NORM * W
    if isinstance(out.get("points"), list):
        pts = []
        for p in out["points"]:
            if isinstance(p, dict) and "x" in p and "y" in p:
                pts.append({**p, "x": p["x"] / NORM * W, "y": p["y"] / NORM * H})
            elif isinstance(p, (list, tuple)) and len(p) >= 2:
                pts.append([p[0] / NORM * W, p[1] / NORM * H])
            else:
                pts.append(p)
        out["points"] = pts
    return out


def _trim_history(contents: list, keep_images: int = 3) -> None:
    """Keep only the newest screenshots in the request (older ones cost tokens and add nothing)."""
    seen = 0
    for c in reversed(contents):
        for i, p in enumerate(c.parts or []):
            fr = getattr(p, "function_response", None)
            if fr is not None and fr.parts:
                seen += 1
                if seen > keep_images:
                    fr.parts = None
            elif getattr(p, "inline_data", None) is not None and c.role == "user":
                seen += 1
                if seen > keep_images:
                    from google.genai import types

                    c.parts[i] = types.Part(text="[older screenshot removed]")


# --------------------------------------------------------------------------- Live

GEMINI_LIVE_INSTRUCTIONS = LIVE_INSTRUCTIONS.replace("delegate to the backend", "call computer_task").replace(
    "delegate them", "call computer_task for them").replace("delegate again", "call computer_task again") + """
- To do anything on the computer, call the computer_task tool with the user's request in their own words (include
  needed details). It runs in the background; keep talking briefly. Its result arrives as the tool response.
- Timers, reminders, texts, emails, music, the time, the date and the battery are also computer_task: never guess them.
- Call it once per request. If the result says it failed, tell the user; only try again when they ask you to."""

COMPUTER_TASK_TOOL = {
    "name": "computer_task",
    "description": "Operate the user's computer (open, click, type, search, point things out, guide). Runs in the "
                   "background and reports back. Pass the user's full request.",
    "parameters": {"type": "object", "properties": {"request": {"type": "string",
                                                                "description": "What to do, in the user's words"}},
                   "required": ["request"]},
}


class GeminiLiveSession(LiveSession):
    """Gemini Live (WebSocket, google-genai) with the same behaviour as the GPT-Live session: transcripts,
    silent bubbles, local stop/commands, early start + intent queue, video governor (JPEG <= 1 fps, on change)."""

    def __init__(self, cfg: Config, engine, capture, ui=None, client=None, runner=None, mic=None, speaker=None):
        super().__init__(cfg, engine, capture, ui, sdk_client=None, mic_track=None, speaker=speaker, runner=runner)
        self.gclient = client
        self.session = None
        self._cm = None
        self._tasks: list[asyncio.Task] = []
        self._pending_calls: dict[str, str] = {}      # call id -> function name
        self._resume_handle: str | None = None
        self._mic_q: asyncio.Queue | None = None
        self._mic_stream = mic
        self._video_track = type("VideoKnobs", (), {"fps": cfg.gemini_video_fps, "max_width": 1024})()
        self._last_jpeg_key = None
        self._closing = False
        self.reconnects = 0
        self._last_request = ""
        self._last_error: BaseException | None = None

    # ---- config
    def _speech_hint(self) -> str:
        hint = getattr(getattr(self.engine, "toolbox", None), "speech_hint", None)      # Windows
        return hint() if hint is not None else ""

    def live_config(self):
        from google.genai import types

        kw: dict = dict(
            response_modalities=["AUDIO"],
            system_instruction=localize_prompt(GEMINI_LIVE_INSTRUCTIONS) + self._speech_hint(),
            tools=[types.Tool(function_declarations=[types.FunctionDeclaration(
                name=COMPUTER_TASK_TOOL["name"], description=COMPUTER_TASK_TOOL["description"],
                parameters_json_schema=COMPUTER_TASK_TOOL["parameters"], behavior=types.Behavior.NON_BLOCKING)])],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
            session_resumption=types.SessionResumptionConfig(handle=self._resume_handle),
        )
        if self.cfg.gemini_voice:
            kw["speech_config"] = types.SpeechConfig(voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.cfg.gemini_voice)))
        return types.LiveConnectConfig(**kw)

    # ---- connect / reconnect
    async def connect(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.engine.gate.bind(self.loop)
        self.ui.set_status(bus.CONNECTING)
        await self._open()
        self.started.set()
        self._video_on = True
        self.engine.costs.video_on(False)          # Gemini bills tokens, not video minutes
        self._tasks = [asyncio.ensure_future(self._recv_loop()), asyncio.ensure_future(self._video_pump()),
                       asyncio.ensure_future(self._mic_pump())]
        self._governor = asyncio.ensure_future(self._video_governor())
        self.ui.set_status(bus.LISTENING)

    async def _open(self) -> None:
        attempt = 0
        while True:
            try:
                self._cm = self.gclient.aio.live.connect(model=self.cfg.gemini_live_model, config=self.live_config())
                self.session = await self._cm.__aenter__()
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                d = retry_delay_s(e, attempt)
                if d is None or attempt >= self.cfg.gemini_max_retries:
                    raise RuntimeError(f"Gemini Live connection failed: {e}") from e
                attempt += 1
                self.ui.toast(f"Gemini Live busy · retrying in {d:.0f} s")
                await asyncio.sleep(d)

    async def _reconnect(self) -> bool:
        if self._closing or self.reconnects >= 5:
            return False
        self.reconnects += 1
        try:
            if self._cm is not None:
                await self._cm.__aexit__(None, None, None)
        except Exception:
            pass
        try:
            await self._open()
            log.info("Gemini Live reconnected (resumption handle: %s)", bool(self._resume_handle))
            return True
        except Exception as e:
            log.error("Gemini Live reconnect failed: %s", e)
            self._last_error = e
            if self.on_lost is None:
                self.ui.toast(f"Gemini Live disconnected: {str(e)[:80]}")
            return False

    # ---- outgoing
    def send(self, event: dict) -> None:            # OpenAI-style events have no meaning here
        pass

    def instructions(self, content: str) -> None:
        pass

    def thinking(self, content: str, delegation_id: str | None = None) -> None:
        pass                                        # progress stays local (saves tokens)

    def commentary(self, content: str, delegation_id: str | None = None) -> None:
        if delegation_id and delegation_id in self._pending_calls:
            name = self._pending_calls.pop(delegation_id)
            self._tool_response(delegation_id, name, {"result": content[:1800]})

    def _tool_response(self, call_id: str, name: str, response: dict) -> None:
        from google.genai import types

        if self.session is None or self.loop is None:
            return
        fr = types.FunctionResponse(id=call_id, name=name, response=response,
                                    scheduling=types.FunctionResponseScheduling.WHEN_IDLE)

        async def go():
            try:
                await self.session.send_tool_response(function_responses=[fr])
            except Exception as e:
                log.warning("tool response failed: %s", e)
        asyncio.run_coroutine_threadsafe(go(), self.loop) if _other_thread(self.loop) else asyncio.ensure_future(go())

    async def _set_video(self, on: bool) -> None:
        self._video_on = on

    # ---- incoming
    async def _recv_loop(self) -> None:
        while not self._closing:
            try:
                got = False
                async for msg in self.session.receive():
                    got = True
                    self._on_msg(msg)
                if self._closing:
                    return
                if got:
                    self.reconnects = 0      # receive() ends after every reply; the connection itself is fine
                    continue
            except asyncio.CancelledError:
                return
            except Exception as e:
                log.warning("Gemini Live receive ended: %s", e)
            if not await self._reconnect():
                self.closed.set()
                self.ui.set_status(bus.PAUSED)
                if self.on_lost is not None:
                    self.on_lost(self._last_error)
                return

    def _on_msg(self, msg) -> None:
        sc = getattr(msg, "server_content", None)
        if sc is not None:
            it = getattr(sc, "input_transcription", None)
            if it is not None and it.text:
                self.handle_event({"type": "session.input_transcript.delta", "delta": it.text})
            ot = getattr(sc, "output_transcription", None)
            if ot is not None and ot.text:
                self.handle_event({"type": "session.output_transcript.delta", "delta": ot.text})
            if sc.model_turn is not None and self._speaker is not None and self.reply_mode in ("voice", "both"):
                for p in sc.model_turn.parts or []:
                    if p.inline_data is not None and (p.inline_data.mime_type or "").startswith("audio/pcm"):
                        pcm = np.frombuffer(p.inline_data.data, np.int16)
                        self._speaker.write(np.repeat(pcm, 2).tobytes())     # 24 kHz -> 48 kHz
            if getattr(sc, "interrupted", False) and self._speaker is not None:
                self._speaker.clear()
            if getattr(sc, "turn_complete", False) and self._reply_buf:
                self._finish_reply()
        tc = getattr(msg, "tool_call", None)
        if tc is not None:
            for fc in tc.function_calls or []:
                if fc.name == COMPUTER_TASK_TOOL["name"]:
                    self._pending_calls[fc.id] = fc.name
                    req = str((fc.args or {}).get("request") or "")
                    self.touch()
                    self._delegated(fc.id, req)
                else:
                    self._tool_response(fc.id, fc.name, {"error": "unknown tool"})
        sru = getattr(msg, "session_resumption_update", None)
        if sru is not None and getattr(sru, "resumable", False) and sru.new_handle:
            self._resume_handle = sru.new_handle
        if getattr(msg, "go_away", None) is not None:
            log.info("Gemini Live go_away (time left %s): reconnecting", msg.go_away.time_left)
        um = getattr(msg, "usage_metadata", None)
        if um is not None:
            self.engine.costs.add_usage(_usage_dict(um))
            self.ui.set_cost(self.engine.costs.label())

    def _delegated(self, call_id: str, request: str, waited: bool = False) -> None:
        """Start a computer_task call, unless the model is repeating itself: the same request with no new words from
        the user would click or send something twice."""
        same = bool(request) and _same_words(request, self._last_request)
        if same and not self.transcript.pending():
            if not waited and self.loop is not None:       # the words may still be on their way ("scroll down" again)
                self.loop.call_later(0.8, lambda: self._delegated(call_id, request, True))
                return
            log.info("ignored a repeated computer_task call")
            self._pending_calls.pop(call_id, None)
            self._tool_response(call_id, COMPUTER_TASK_TOOL["name"], {
                "result": "Not done again: this request was already carried out once. Ask the user if they want it repeated."})
            return
        taken = self.transcript.take_request()
        self._last_request = request or taken
        self._start_task(call_id, self._last_request)

    # ---- media pumps
    async def _mic_pump(self) -> None:
        """16 kHz mono PCM in 100 ms chunks (Live API input format)."""
        from google.genai import types

        q: asyncio.Queue = asyncio.Queue(maxsize=50)
        loop = asyncio.get_running_loop()
        stream = self._mic_stream
        if stream is None:
            try:
                import sounddevice as sd

                def cb(indata, frames, t, status):
                    block = indata[:, 0].copy()
                    lvl = float(np.sqrt(np.mean((block.astype(np.float32) / 32768.0) ** 2)))
                    self.ui.set_level(lvl)
                    loop.call_soon_threadsafe(lambda: q.full() or q.put_nowait(block.tobytes()))
                stream = sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600, callback=cb)
                stream.start()
                self._mic_stream = stream
            except Exception as e:
                log.error("microphone unavailable: %s", e)
                self.ui.toast(f"Microphone unavailable: {str(e)[:80]}")
                return
        while not self._closing:
            data = await q.get()
            if self.paused or self.session is None:
                continue
            try:
                await self.session.send_realtime_input(audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000"))
            except Exception as e:
                log.debug("audio send failed: %s", e)
                await asyncio.sleep(0.2)

    async def _video_pump(self) -> None:
        """JPEG frames of the screen, at most gemini_video_fps (<= 1), only when the screen changed."""
        from google.genai import types

        last = 0.0
        while not self._closing:
            fps = max(0.2, min(1.0, float(self._video_track.fps or 1.0)))
            await asyncio.sleep(max(0.05, 1.0 / fps - (time.monotonic() - last)))
            if not self._video_on or self.paused or self.session is None or self.capture is None:
                continue
            f = self.capture.latest
            if f is None:
                continue
            key = (f.id, int(self._video_track.max_width))
            if key == self._last_jpeg_key and time.monotonic() - last < 10:
                continue                             # unchanged screen: send nothing (saves tokens and CPU)
            last = time.monotonic()
            self._last_jpeg_key = key
            try:
                jpeg = await asyncio.to_thread(_jpeg_of, f, int(self._video_track.max_width))
                await self.session.send_realtime_input(video=types.Blob(data=jpeg, mime_type="image/jpeg"))
            except Exception as e:
                log.debug("video send failed: %s", e)

    async def _video_governor(self) -> None:
        while not self.closed.is_set() and not self._closing:
            await asyncio.sleep(0.5)
            busy = bool(getattr(self.engine, "busy", False))
            if busy:
                self._last_activity = time.monotonic()
            idle_for = time.monotonic() - self._last_activity
            active = busy or idle_for < 8
            self._video_track.fps = self.cfg.gemini_video_fps if active else min(0.33, self.cfg.gemini_video_fps)
            self._video_track.max_width = 1024 if active else 768
            if self.capture is not None and hasattr(self.capture, "set_active"):
                self.capture.set_active(active)
            limit = self.cfg.video_pause_after_idle_s
            self._video_on = not (limit > 0 and idle_for > limit)
            if 0 < self.cfg.live_auto_off_s < idle_for and self.on_idle is not None:
                self.ui.toast("Stopped listening (nothing said for a while)")
                self.on_idle()
                return

    def touch(self) -> None:
        self._last_activity = time.monotonic()
        self._video_on = not self.paused

    async def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.ui.set_status(bus.PAUSED if paused else bus.LISTENING)

    async def close(self) -> None:
        self._closing = True
        self.engine.cancel()
        if self.voice is not None:
            self.voice.stop()
        for t in self._tasks + ([self._governor] if self._governor else []):
            t.cancel()
        for t in (self._reply_timer, self._cmd_timer, self._answer_timer):
            if t is not None:
                t.cancel()
        if self._mic_stream is not None:
            try:
                self._mic_stream.stop()
                self._mic_stream.close()
            except Exception:
                pass
        if self._cm is not None:
            try:
                await self._cm.__aexit__(None, None, None)
            except Exception:
                pass
        self.closed.set()
        if self._speaker is not None:
            self._speaker.close()


def _same_words(a: str, b: str) -> bool:
    return re.findall(r"\w+", a.lower()) == re.findall(r"\w+", b.lower())


def _other_thread(loop) -> bool:
    try:
        return asyncio.get_running_loop() is not loop
    except RuntimeError:
        return True


def _jpeg_of(frame, max_width: int, quality: int = 70) -> bytes:
    from . import videoenc

    w, h = videoenc.target_size(frame.width, frame.height, max_width)
    try:
        import cv2

        small = cv2.resize(frame.bgra, (w, h), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", small[:, :, :3], [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if ok:
            return buf.tobytes()
    except ImportError:
        pass
    data, _ = encode_image(resize_rgb(frame.rgb(), w, h), quality)
    return data
