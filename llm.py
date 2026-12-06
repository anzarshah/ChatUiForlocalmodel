"""Talking to the OpenAI-compatible model server (llama-server, LM Studio, vLLM, Ollama…)."""
from __future__ import annotations

import json
import os
import re
import time
from contextlib import closing
from pathlib import Path

import requests

import tools as tool_mod

HERE = Path(__file__).resolve().parent
CONNECT_TIMEOUT = 15
MAX_TOOL_ROUNDS = 8

# Last /props + /models answer, so the chat route knows the context size and vision support.
SERVER_INFO: dict = {}


class UpstreamError(Exception):
    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


# --------------------------------------------------------------------------- config

def read_text_file(name: str) -> str:
    """Read a one-line text file; copes with UTF-8 BOM and UTF-16 (PowerShell's Out-File)."""
    if not name:
        return ""
    path = Path(name).expanduser()
    if not path.is_absolute():
        path = HERE / path
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="ignore").strip()
    return raw.decode("utf-8-sig", errors="ignore").strip()


def normalize_base_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if url.endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
    return url


def env_defaults() -> dict:
    return {
        "base_url": os.getenv("LLM_BASE_URL") or read_text_file(os.getenv("LLM_URL_FILE", "public-url.txt")),
        "api_key": os.getenv("LLM_API_KEY") or read_text_file(os.getenv("LLM_KEY_FILE", "api-key.txt")),
        "model": os.getenv("LLM_MODEL", "qwen3.6"),
        "timeout": float(os.getenv("LLM_TIMEOUT", "600")),
    }


def effective_config(saved: dict, draft: dict | None = None) -> dict:
    """Draft (unsaved form values) > saved settings > .env / .txt files."""
    env, draft = env_defaults(), draft or {}

    def pick(key):
        return (draft.get(key) or saved.get(key) or env.get(key) or "").strip()

    return {
        "base_url": normalize_base_url(pick("base_url")),
        "api_key": pick("api_key"),
        "model": pick("model") or "qwen3.6",
        "timeout": env["timeout"],
    }


def headers(cfg: dict) -> dict:
    h = {"Content-Type": "application/json", "ngrok-skip-browser-warning": "true"}
    if cfg.get("api_key"):
        h["Authorization"] = f"Bearer {cfg['api_key']}"
    return h


def root_url(base_url: str) -> str:
    return re.sub(r"/v1$", "", base_url)


def describe_http_error(resp: requests.Response, base_url: str) -> str:
    code = resp.status_code
    try:
        data = resp.json()
        err = data.get("error", data)
        detail = err.get("message") if isinstance(err, dict) else str(err)
    except ValueError:
        detail = (resp.text or "").strip()
    detail = re.sub(r"<[^>]+>", " ", detail or "")
    detail = re.sub(r"\s+", " ", detail).strip()[:300]

    if "ERR_NGROK" in detail or (resp.headers.get("ngrok-error-code") or ""):
        hint = ("The ngrok tunnel is offline. On the PC, run start-public.bat again and keep both "
                "windows open.")
    elif code in (401, 403):
        hint = "The API key was rejected. Check it in Settings → Connection."
    elif code == 404:
        hint = "Endpoint not found. Check the server URL — it usually ends in /v1."
        if not base_url.endswith("/v1"):
            hint += f" Try {base_url}/v1"
    elif code in (502, 503, 504, 520, 521, 522, 523, 524, 530):
        hint = ("The tunnel answered but the model server behind it didn't. Is the model running on your "
                "other machine, and are both windows still open?")
    elif code == 400 and "context" in detail.lower():
        hint = "The conversation is longer than the model's context window. Start a new chat or remove attachments."
    else:
        hint = "The model server returned an error."
    return f"{hint} (HTTP {code}{': ' + detail if detail else ''})"


def unreachable(cfg: dict, exc: Exception) -> str:
    return (f"Can't reach {cfg['base_url']} ({type(exc).__name__}). "
            "Is the other machine on and the tunnel running?")


# --------------------------------------------------------------------------- server info

def server_info(cfg: dict) -> dict:
    if not cfg["base_url"]:
        return {"ok": False, "error": "No server URL yet. Open Settings → Connection and paste your public URL."}
    try:
        r = requests.get(f"{cfg['base_url']}/models", headers=headers(cfg), timeout=(CONNECT_TIMEOUT, 20))
    except requests.RequestException as exc:
        return {"ok": False, "error": unreachable(cfg, exc)}
    if r.status_code != 200:
        return {"ok": False, "error": describe_http_error(r, cfg["base_url"])}
    try:
        data = [m for m in r.json().get("data", []) if isinstance(m, dict)]
    except (ValueError, AttributeError):
        data = []
    ids = [m.get("id") for m in data if m.get("id")]
    meta = (data[0].get("meta") or {}) if data else {}
    info = {
        "ok": True,
        "model": cfg["model"],
        "models": ids,
        "model_listed": (not ids) or cfg["model"] in ids,
        "n_params": meta.get("n_params"),
        "n_ctx_train": meta.get("n_ctx_train"),
        "model_file": None, "alias": None, "n_ctx": None, "vision": None, "build": None, "slots": None,
        "defaults": {},
    }
    try:  # llama-server extras; other servers simply don't have /props
        p = requests.get(f"{root_url(cfg['base_url'])}/props", headers=headers(cfg), timeout=(CONNECT_TIMEOUT, 15))
        if p.status_code == 200:
            props = p.json()
            path = props.get("model_path") or ""
            gen = props.get("default_generation_settings") or {}
            params = gen.get("params") or {}
            info.update({
                "model_file": re.split(r"[\\/]", path)[-1] or None,
                "alias": props.get("model_alias"),
                "n_ctx": gen.get("n_ctx"),
                "vision": (props.get("modalities") or {}).get("vision"),
                "build": props.get("build_info"),
                "slots": props.get("total_slots"),
                "defaults": {k: params.get(k) for k in ("temperature", "top_p", "top_k", "min_p") if k in params},
            })
    except (requests.RequestException, ValueError, AttributeError):
        pass
    SERVER_INFO.clear()
    SERVER_INFO.update(info)
    return info


# --------------------------------------------------------------------------- messages

def build_messages(system: str, history: list[dict]) -> list[dict]:
    """DB messages → OpenAI chat messages. Attachments are inlined; reasoning is never sent back."""
    out = [{"role": "system", "content": system}] if system else []
    vision_ok = SERVER_INFO.get("vision") is not False
    for m in history:
        if m["role"] == "user":
            text = m.get("content") or ""
            images = []
            for a in m.get("attachments") or []:
                if a.get("kind") == "text":
                    note = " (truncated)" if a.get("truncated") else ""
                    text += f"\n\n<file name=\"{a.get('name', 'file')}\"{note}>\n{a.get('text', '')}\n</file>"
                elif a.get("kind") == "image" and a.get("data_url"):
                    if vision_ok:
                        images.append(a["data_url"])
                    else:
                        text += f"\n\n[Image “{a.get('name', 'image')}” attached, but this model can't see images.]"
            if images:
                parts = [{"type": "text", "text": text.strip() or "(see image)"}]
                parts += [{"type": "image_url", "image_url": {"url": u}} for u in images]
                out.append({"role": "user", "content": parts})
            else:
                out.append({"role": "user", "content": text.strip()})
        elif m["role"] == "assistant" and (m.get("content") or "").strip():
            out.append({"role": "assistant", "content": m["content"]})
    return out


# --------------------------------------------------------------------------- streaming

class ThinkSplitter:
    """Routes <think>…</think> text inside `content` to reasoning (servers without a reasoning parser)."""
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.state = "start"
        self.buf = ""
        self.emitted = 0          # content chars emitted this round
        self.closed_once = False
        self.reasoning_field = False

    def feed(self, text: str) -> list[tuple[str, object]]:
        out: list[tuple[str, object]] = []
        self.buf += text
        while True:
            if self.state == "start":
                s = self.buf.lstrip()
                if not s:
                    return out
                if s.startswith(self.OPEN):
                    self.state, self.buf = "think", s[len(self.OPEN):]
                    continue
                if self.OPEN.startswith(s):
                    return out  # might still become "<think>"
                self.state = "content"
                continue
            keep = len(self.CLOSE) - 1
            if self.state == "think":
                i = self.buf.find(self.CLOSE)
                if i >= 0:
                    if self.buf[:i]:
                        out.append(("reasoning", self.buf[:i]))
                    self.buf = self.buf[i + len(self.CLOSE):].lstrip("\n")
                    self.state, self.closed_once = "content", True
                    continue
                if len(self.buf) > keep:
                    out.append(("reasoning", self.buf[:-keep]))
                    self.buf = self.buf[-keep:]
                return out
            # content
            if not self.closed_once and not self.reasoning_field:
                i = self.buf.find(self.CLOSE)
                if i >= 0:  # template opened <think> in the prompt: everything so far was reasoning
                    if self.emitted:
                        out.append(("reclassify", self.emitted))
                    if self.buf[:i]:
                        out.append(("reasoning", self.buf[:i]))
                    self.buf = self.buf[i + len(self.CLOSE):].lstrip("\n")
                    self.closed_once, self.emitted = True, 0
                    continue
                if len(self.buf) > keep:
                    chunk, self.buf = self.buf[:-keep], self.buf[-keep:]
                    self.emitted += len(chunk)
                    out.append(("content", chunk))
                return out
            if self.buf:
                self.emitted += len(self.buf)
                out.append(("content", self.buf))
                self.buf = ""
            return out

    def flush(self) -> list[tuple[str, object]]:
        if not self.buf:
            return []
        kind = "reasoning" if self.state == "think" else "content"
        text, self.buf = self.buf, ""
        return [(kind, text)]


def _merge_tool_delta(calls: dict, tc: dict, fallback_index: int) -> None:
    idx = tc.get("index", fallback_index)
    slot = calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
    if tc.get("id"):
        slot["id"] = tc["id"]
    fn = tc.get("function") or {}
    if fn.get("name"):
        slot["name"] = fn["name"]
    if fn.get("arguments"):
        args = fn["arguments"]
        slot["arguments"] += args if isinstance(args, str) else json.dumps(args)


def cancelled(ctl: dict | None) -> bool:
    return bool(ctl and ctl["cancel"].is_set())


def _round(cfg: dict, payload: dict, ctl: dict | None = None):
    """One request. Yields (kind, value) events; returns {tool_calls, usage, finish}."""
    try:
        resp = requests.post(f"{cfg['base_url']}/chat/completions", json=payload, headers=headers(cfg),
                             stream=True, timeout=(CONNECT_TIMEOUT, cfg["timeout"]))
    except requests.RequestException as exc:
        raise UpstreamError(unreachable(cfg, exc)) from exc
    if ctl is not None:
        ctl["resp"] = resp  # lets the Stop endpoint close it from another thread
        if cancelled(ctl):
            resp.close()
            return {"tool_calls": [], "usage": None, "finish": "cancelled"}

    try:
        result = yield from _read_round(cfg, resp, ctl)
    except UpstreamError:
        raise
    except Exception as exc:  # socket closed under us (Stop) or a dropped connection
        if cancelled(ctl):
            return {"tool_calls": [], "usage": None, "finish": "cancelled"}
        raise UpstreamError(f"The connection to the model dropped ({type(exc).__name__}).") from exc
    finally:
        resp.close()
        if ctl is not None:
            ctl["resp"] = None
    return result


def _read_round(cfg: dict, resp, ctl: dict | None):
    with closing(resp):
        if resp.status_code != 200:
            body = resp.text[:2000]
            raise UpstreamError(describe_http_error(resp, cfg["base_url"]), resp.status_code, body)

        splitter = ThinkSplitter()
        calls: dict = {}
        usage, finish = None, None

        if "text/event-stream" not in resp.headers.get("Content-Type", ""):
            data = resp.json()  # server ignored stream=true
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            r = msg.get("reasoning_content") or msg.get("reasoning")
            if r:
                splitter.reasoning_field = True
                yield ("reasoning", r)
            if msg.get("content"):
                yield from splitter.feed(msg["content"])
            for i, tc in enumerate(msg.get("tool_calls") or []):
                _merge_tool_delta(calls, tc, i)
            usage, finish = data.get("usage"), choice.get("finish_reason")
        else:
            for raw in resp.iter_lines(chunk_size=64):
                if cancelled(ctl):
                    finish = "cancelled"
                    break
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace")
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if chunk.get("error"):
                    err = chunk["error"]
                    raise UpstreamError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    r = delta.get("reasoning_content") or delta.get("reasoning")
                    if r:
                        splitter.reasoning_field = True
                        yield ("reasoning", r)
                    if delta.get("content"):
                        yield from splitter.feed(delta["content"])
                    for i, tc in enumerate(delta.get("tool_calls") or []):
                        _merge_tool_delta(calls, tc, i)
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]
        yield from splitter.flush()

    tool_calls = [calls[k] for k in sorted(calls) if calls[k]["name"]]
    return {"tool_calls": tool_calls, "usage": usage, "finish": finish}


def _tools_unsupported(err: UpstreamError) -> bool:
    text = (str(err) + " " + err.body).lower()
    return err.status is not None and err.status >= 400 and ("jinja" in text or "tool" in text)


def new_summary() -> dict:
    return {"content": "", "reasoning": "", "steps": [], "usage": None, "notices": []}


def generate(cfg: dict, convo: list[dict], params: dict, tool_names: list[str], summary: dict,
             ctl: dict | None = None):
    """Run the chat, calling tools as the model asks. Yields UI events; fills `summary` as it goes."""
    specs = tool_mod.specs(tool_names)
    allowed = set(tool_names)
    need_sep = False
    prompt_tokens, completion_tokens = None, 0

    def add_reasoning(text):
        if summary.get("_t_reason") is None:
            summary["_t_reason"] = time.monotonic()
        summary["reasoning"] += text
        steps = summary["steps"]
        if steps and steps[-1]["kind"] == "think":
            steps[-1]["text"] += text
        else:
            steps.append({"kind": "think", "text": text})

    rnd = 0
    while rnd < MAX_TOOL_ROUNDS:
        payload = {"model": cfg["model"], "messages": convo, "stream": True,
                   "stream_options": {"include_usage": True}}
        for key in ("temperature", "top_p"):
            if isinstance(params.get(key), (int, float)):
                payload[key] = float(params[key])
        if isinstance(params.get("max_tokens"), int) and params["max_tokens"] > 0:
            payload["max_tokens"] = params["max_tokens"]
        if params.get("think") is False:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        use_tools = bool(specs) and rnd < MAX_TOOL_ROUNDS - 1
        if use_tools:
            payload["tools"] = specs

        round_content, round_reasoning = "", ""
        if cancelled(ctl):
            break
        gen = _round(cfg, payload, ctl)
        try:
            while True:
                try:
                    kind, value = next(gen)
                except StopIteration as stop:
                    result = stop.value
                    break
                if kind == "reasoning":
                    round_reasoning += value
                    add_reasoning(value)
                    yield {"type": "reasoning", "text": value}
                elif kind == "content":
                    if need_sep and summary["content"].strip():
                        value = "\n\n" + value
                    need_sep = False
                    if summary.get("_t_reason") is not None and summary.get("think_ms") is None and value.strip():
                        summary["think_ms"] = int((time.monotonic() - summary["_t_reason"]) * 1000)
                    round_content += value
                    summary["content"] += value
                    yield {"type": "content", "text": value}
                elif kind == "reclassify":
                    n = min(value, len(round_content))
                    moved = round_content[-n:] if n else ""
                    round_content = round_content[:-n] if n else round_content
                    summary["content"] = summary["content"][:-n] if n else summary["content"]
                    round_reasoning += moved
                    add_reasoning(moved)
                    yield {"type": "reclassify", "chars": n}
        except UpstreamError as err:
            if use_tools and not round_content and not round_reasoning and _tools_unsupported(err):
                specs, allowed = [], set()
                note = ("The model server didn't accept tools, so this answer is without them. "
                        "Start llama-server with --jinja to enable tools.")
                summary["notices"].append(note)
                yield {"type": "notice", "message": note}
                continue  # same round again, without tools
            raise
        finally:
            gen.close()
        rnd += 1

        usage = result.get("usage") or {}
        if usage.get("prompt_tokens") is not None:
            prompt_tokens = usage["prompt_tokens"]
        completion_tokens += usage.get("completion_tokens") or 0
        summary["usage"] = {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens}

        if result.get("finish") == "length":
            note = "Stopped at the max-tokens limit (Settings → Generation)."
            summary["notices"].append(note)
            yield {"type": "notice", "message": note}

        calls = result.get("tool_calls") or []
        if not (calls and use_tools) or cancelled(ctl):
            break

        assistant_msg = {"role": "assistant", "content": round_content, "tool_calls": []}
        if round_reasoning:
            assistant_msg["reasoning_content"] = round_reasoning
        for i, call in enumerate(calls):
            call["id"] = call["id"] or f"call_{rnd}_{i}"
            assistant_msg["tool_calls"].append({"id": call["id"], "type": "function",
                                                "function": {"name": call["name"], "arguments": call["arguments"] or "{}"}})
        convo.append(assistant_msg)

        for call in calls:
            try:
                args = json.loads(call["arguments"] or "{}")
            except ValueError:
                args = {"_raw": call["arguments"]}
            step = {"kind": "tool", "id": call["id"], "name": call["name"], "args": args, "status": "running"}
            summary["steps"].append(step)
            yield {"type": "tool_start", "id": call["id"], "name": call["name"], "args": args}
            t0 = time.monotonic()
            res = tool_mod.run(call["name"], args, allowed)
            ms = int((time.monotonic() - t0) * 1000)
            step.update({"status": "done", "ok": res["ok"], "summary": res["summary"],
                         "display": res.get("display") or {}, "ms": ms})
            yield {"type": "tool_end", "id": call["id"], "name": call["name"], "ok": res["ok"],
                   "summary": res["summary"], "display": res.get("display") or {}, "ms": ms}
            convo.append({"role": "tool", "tool_call_id": call["id"], "name": call["name"], "content": res["text"]})
        need_sep = True
