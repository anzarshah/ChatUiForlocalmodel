"""
Flask chat UI for an OpenAI-compatible LLM server running on another machine
(e.g. qwen3.6 behind a public tunnel URL with a Bearer API key).

Config (first match wins):
  1. Settings panel in the browser (stored in that browser only)
  2. Environment / .env:  LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
  3. public-url.txt / api-key.txt sitting next to this file
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import requests
from flask import Flask, Response, jsonify, render_template, request, stream_with_context

HERE = Path(__file__).resolve().parent

try:  # optional: python-dotenv
    from dotenv import load_dotenv

    load_dotenv(HERE / ".env")
except ImportError:
    pass

TIMEOUT = float(os.getenv("LLM_TIMEOUT", "600"))  # seconds to wait between bytes
CONNECT_TIMEOUT = 15

app = Flask(__name__)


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
        text = raw.decode("utf-16", errors="ignore")
    else:
        text = raw.decode("utf-8-sig", errors="ignore")
    return text.strip()


def normalize_base_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if url.endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
    return url


def resolve_config(overrides: dict | None = None) -> dict:
    """Server defaults, re-read on every request so edits to .txt files apply without restart."""
    overrides = overrides or {}
    base_url = (
        overrides.get("base_url")
        or os.getenv("LLM_BASE_URL")
        or read_text_file(os.getenv("LLM_URL_FILE", "public-url.txt"))
    )
    api_key = (
        overrides.get("api_key")
        or os.getenv("LLM_API_KEY")
        or read_text_file(os.getenv("LLM_KEY_FILE", "api-key.txt"))
    )
    model = overrides.get("model") or os.getenv("LLM_MODEL", "qwen3.6")
    return {
        "base_url": normalize_base_url(base_url),
        "api_key": (api_key or "").strip(),
        "model": model.strip(),
    }


def upstream_headers(cfg: dict) -> dict:
    headers = {
        "Content-Type": "application/json",
        "ngrok-skip-browser-warning": "true",  # harmless elsewhere; skips ngrok's interstitial
    }
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    return headers


def describe_http_error(resp: requests.Response, base_url: str) -> str:
    code = resp.status_code
    detail = ""
    try:
        data = resp.json()
        err = data.get("error", data)
        detail = err.get("message") if isinstance(err, dict) else str(err)
    except ValueError:
        detail = (resp.text or "").strip()
    detail = (detail or "")[:300]

    if code in (401, 403):
        hint = "The API key was rejected. Check the key in Settings / .env."
    elif code == 404:
        hint = "Endpoint not found. Check the URL — it usually ends in /v1."
        if not base_url.endswith("/v1"):
            hint += f" Try {base_url}/v1"
    elif code in (502, 503, 504, 520, 521, 522, 523, 524, 530):
        hint = ("The tunnel answered but the model server behind it didn't. Is the model running "
                "on your other machine, and is the public URL still current?")
    else:
        hint = "The model server returned an error."
    return f"{hint} (HTTP {code}{': ' + detail if detail else ''})"


def clean_messages(messages, system: str | None) -> list[dict]:
    out = []
    if system and system.strip():
        out.append({"role": "system", "content": system.strip()})
    for m in messages or []:
        role, content = m.get("role"), m.get("content")
        if role in ("user", "assistant", "system") and isinstance(content, str) and content.strip():
            out.append({"role": role, "content": content})
    return out


def ndjson(kind: str, **data) -> str:
    return json.dumps({"type": kind, **data}, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------- routes

@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/config")
def config():
    cfg = resolve_config()
    return jsonify(base_url=cfg["base_url"], model=cfg["model"], has_key=bool(cfg["api_key"]))


@app.post("/api/health")
def health():
    body = request.get_json(silent=True) or {}
    cfg = resolve_config(body.get("settings"))
    if not cfg["base_url"]:
        return jsonify(ok=False, error="No server URL yet. Open Settings and paste your public URL.")
    try:
        r = requests.get(f"{cfg['base_url']}/models", headers=upstream_headers(cfg),
                         timeout=(CONNECT_TIMEOUT, 20))
    except requests.RequestException as exc:
        return jsonify(ok=False, error=f"Can't reach {cfg['base_url']} — {type(exc).__name__}. "
                                       "Is the other machine on and the tunnel running?")
    if r.status_code != 200:
        return jsonify(ok=False, error=describe_http_error(r, cfg["base_url"]))
    try:
        models = [m.get("id") for m in r.json().get("data", []) if isinstance(m, dict) and m.get("id")]
    except (ValueError, AttributeError):
        models = []
    return jsonify(ok=True, model=cfg["model"], models=models,
                   model_listed=(not models) or cfg["model"] in models)


@app.post("/api/chat")
def chat():
    body = request.get_json(silent=True) or {}
    cfg = resolve_config(body.get("settings"))
    if not cfg["base_url"]:
        return jsonify(error="No server URL yet. Open Settings and paste your public URL."), 400

    messages = clean_messages(body.get("messages"), body.get("system"))
    if not messages:
        return jsonify(error="Nothing to send."), 400

    payload = {
        "model": cfg["model"],
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    temperature = body.get("temperature")
    if isinstance(temperature, (int, float)):
        payload["temperature"] = float(temperature)
    if body.get("think") is False:
        # Qwen3 chat templates honour this on llama.cpp / vLLM / SGLang; others ignore it.
        payload["chat_template_kwargs"] = {"enable_thinking": False}

    url = f"{cfg['base_url']}/chat/completions"

    def generate():
        started = time.time()
        try:
            upstream = requests.post(url, json=payload, headers=upstream_headers(cfg),
                                     stream=True, timeout=(CONNECT_TIMEOUT, TIMEOUT))
        except requests.RequestException as exc:
            yield ndjson("error", message=f"Can't reach {cfg['base_url']} — {type(exc).__name__}. "
                                          "Is the other machine on and the tunnel running?")
            return

        try:
            if upstream.status_code != 200:
                yield ndjson("error", message=describe_http_error(upstream, cfg["base_url"]))
                return

            usage = None
            ctype = upstream.headers.get("Content-Type", "")

            if "text/event-stream" not in ctype:
                # Server ignored stream=true and sent one JSON reply.
                data = upstream.json()
                msg = (data.get("choices") or [{}])[0].get("message") or {}
                reasoning = msg.get("reasoning_content") or msg.get("reasoning")
                if reasoning:
                    yield ndjson("reasoning", text=reasoning)
                if msg.get("content"):
                    yield ndjson("content", text=msg["content"])
                usage = data.get("usage")
            else:
                # Small chunk size so tokens are forwarded as soon as they arrive.
                for raw in upstream.iter_lines(chunk_size=64):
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
                        yield ndjson("error", message=err.get("message", str(err)) if isinstance(err, dict) else str(err))
                        return
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                        if reasoning:
                            yield ndjson("reasoning", text=reasoning)
                        if delta.get("content"):
                            yield ndjson("content", text=delta["content"])

            yield ndjson("done", usage=usage, elapsed=round(time.time() - started, 2))
        except requests.RequestException as exc:
            yield ndjson("error", message=f"Connection to the model dropped ({type(exc).__name__}).")
        except ValueError:
            yield ndjson("error", message="The model server sent a reply this app couldn't parse.")
        finally:
            upstream.close()  # also runs when the browser presses Stop

    return Response(
        stream_with_context(generate()),
        mimetype="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5050"))  # 5000 is taken by AirPlay on macOS
    cfg = resolve_config()
    print(f"\n  Chat UI  ->  http://{host}:{port}")
    print(f"  Model    ->  {cfg['model']} @ {cfg['base_url'] or '(set the URL in Settings)'}\n")
    app.run(host=host, port=port, debug=os.getenv("FLASK_DEBUG") == "1", threaded=True)
