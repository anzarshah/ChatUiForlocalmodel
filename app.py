"""
Local Chat: a Flask chat app for an OpenAI-compatible model running on another machine
(llama-server behind an ngrok tunnel, with a Bearer API key).

Run:  python app.py   then open http://127.0.0.1:5050
"""
from __future__ import annotations

import datetime as dt
import hmac
import json
import os
import re
import threading
import time
import traceback
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request, stream_with_context

HERE = Path(__file__).resolve().parent

try:  # optional: python-dotenv
    from dotenv import load_dotenv

    load_dotenv(HERE / ".env")
except ImportError:
    pass

import files  # noqa: E402
import llm  # noqa: E402
import tools  # noqa: E402
from store import Store  # noqa: E402

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 40 * 1024 * 1024  # uploads and image attachments
IS_VERCEL = bool(os.getenv("VERCEL"))
DB = Store.from_env(HERE)
APP_PASSWORD = os.getenv("APP_PASSWORD", "")
MAX_ATTACHMENTS = 10
ACTIVE: dict[str, dict] = {}  # chat_id -> {"cancel": Event, "resp": upstream response}
ACTIVE_LOCK = threading.Lock()


def cancel_stream(chat_id: str) -> bool:
    with ACTIVE_LOCK:
        ctl = ACTIVE.get(chat_id)
    if not ctl:
        return False
    ctl["cancel"].set()
    resp = ctl.get("resp")
    if resp is not None:
        try:
            resp.close()  # unblocks the reader and tells llama-server to stop generating
        except Exception:
            pass
    return True


# --------------------------------------------------------------------------- helpers

SETUP_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Local Chat: set a password</title>
<body style="font:16px/1.6 system-ui,sans-serif;max-width:620px;margin:12vh auto;padding:0 20px;color:#15202B;background:#EEF1F4">
<h1 style="font-size:24px">Set a password before using this deployment</h1>
<p>This app sends messages to the model on your PC with your API key, so it won't run on a public
Vercel address without a password.</p>
<p>In Vercel, open <b>Settings → Environment Variables</b>, add <code>APP_PASSWORD</code>, then redeploy.
When the browser asks to sign in, any username works with that password.</p></body>"""


@app.before_request
def require_password():
    """HTTP Basic auth when APP_PASSWORD is set. Required on Vercel (the URL is public)."""
    if not APP_PASSWORD:
        if IS_VERCEL:
            return Response(SETUP_PAGE, 503, mimetype="text/html")
        return None
    auth = request.authorization
    if auth and auth.password and hmac.compare_digest(auth.password, APP_PASSWORD):
        return None
    return Response("Password required", 401, {"WWW-Authenticate": 'Basic realm="Local Chat"'})


def public_settings(s: dict) -> dict:
    env = llm.env_defaults()
    out = dict(s)
    out["has_key"] = bool(s.get("api_key") or env.get("api_key"))
    out["key_source"] = "settings" if s.get("api_key") else ("env" if env.get("api_key") else "none")
    out["api_key"] = ""
    out["env"] = {"base_url": llm.normalize_base_url(env.get("base_url") or ""), "model": env.get("model")}
    return out


def tool_available(name: str) -> bool:
    # Running model-written code inside a public serverless function isn't something to allow.
    return not (IS_VERCEL and name == "run_python")


def tool_catalog() -> list[dict]:
    return [{"name": n, "label": tools.LABELS[n], "description": tools.SPECS[n]["function"]["description"],
             "available": tool_available(n)} for n in tools.ORDER]


def make_title(text: str) -> str:
    text = re.sub(r"^[\s#>\-]+", "", (text or "").replace("`", "")).strip()
    first = text.splitlines()[0] if text else "New chat"
    if len(first) <= 48:
        return first or "New chat"
    cut = first[:48].rsplit(" ", 1)[0]
    return (cut or first[:48]) + "…"


def clean_attachments(raw) -> list[dict]:
    out = []
    for a in (raw or [])[:MAX_ATTACHMENTS]:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "file")[:120]
        if a.get("kind") == "text" and isinstance(a.get("text"), str):
            text = a["text"][: files.MAX_CHARS]
            out.append({"name": name, "kind": "text", "text": text, "chars": len(text),
                        "truncated": bool(a.get("truncated"))})
        elif a.get("kind") == "image" and str(a.get("data_url", "")).startswith("data:image/"):
            if len(a["data_url"]) <= 12_000_000:
                out.append({"name": name, "kind": "image", "data_url": a["data_url"]})
    return out


def system_prompt(persona: dict | None, tool_names: list[str]) -> str:
    parts = []
    if persona and (persona.get("prompt") or "").strip():
        parts.append(persona["prompt"].strip())
    now = dt.datetime.now().astimezone()
    parts.append(f"Current date and time: {now:%A, %B} {now.day}, {now:%Y, %I:%M %p %Z}.")
    if tool_names:
        lines = ["You can call tools. Use them when they help instead of guessing."]
        if "web_search" in tool_names:
            lines.append("For anything recent, specific or uncertain, search with web_search"
                         + (", open the best results with read_webpage," if "read_webpage" in tool_names else ",")
                         + " and cite the URLs you used.")
        if "calculator" in tool_names:
            lines.append("Use calculator for arithmetic.")
        if "run_python" in tool_names:
            lines.append("Use run_python for data processing, longer calculations or testing code; print results.")
        parts.append(" ".join(lines))
    return "\n\n".join(parts)


def ndjson(kind: str, **data) -> str:
    return json.dumps({"type": kind, **data}, ensure_ascii=False) + "\n"


def num(value, cast=float):
    if value is None or value == "":
        return None
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- pages

@app.get("/")
def index():
    return render_template("index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return app.send_static_file("manifest.webmanifest")


# --------------------------------------------------------------------------- settings & personas

@app.get("/api/bootstrap")
def bootstrap():
    return jsonify(settings=public_settings(DB.get_settings()), personas=DB.list_personas(),
                   tools=tool_catalog(), server=llm.SERVER_INFO or None,
                   password_protected=bool(APP_PASSWORD), storage=DB.kind, hosted=IS_VERCEL)


@app.put("/api/settings")
def save_settings():
    body = request.get_json(silent=True) or {}
    updates = {}
    for key in ("base_url", "model", "default_persona_id"):
        if key in body:
            updates[key] = str(body[key] or "").strip()
    if body.get("api_key"):
        updates["api_key"] = str(body["api_key"]).strip()
    if body.get("clear_api_key"):
        updates["api_key"] = ""
    if "temperature" in body:
        updates["temperature"] = num(body["temperature"])
    if "top_p" in body:
        updates["top_p"] = num(body["top_p"])
    if "max_tokens" in body:
        updates["max_tokens"] = num(body["max_tokens"], int)
    for key in ("think", "tools_on"):
        if key in body:
            updates[key] = bool(body[key])
    if isinstance(body.get("tools"), dict):
        updates["tools"] = body["tools"]
    return jsonify(settings=public_settings(DB.save_settings(updates)))


@app.put("/api/personas")
def save_personas():
    body = request.get_json(silent=True) or {}
    personas = body.get("personas")
    if not isinstance(personas, list) or not any((p or {}).get("name") for p in personas):
        return jsonify(error="Keep at least one persona."), 400
    return jsonify(personas=DB.replace_personas(personas))


@app.post("/api/health")
def health():
    body = request.get_json(silent=True) or {}
    cfg = llm.effective_config(DB.get_settings(), body.get("draft"))
    return jsonify(llm.server_info(cfg))


# --------------------------------------------------------------------------- chats

@app.get("/api/chats")
def list_chats():
    return jsonify(chats=DB.list_chats((request.args.get("q") or "").strip()))


@app.post("/api/chats")
def create_chat():
    body = request.get_json(silent=True) or {}
    persona = body.get("persona_id") or DB.get_settings().get("default_persona_id")
    return jsonify(chat=DB.create_chat(persona_id=persona))


@app.get("/api/chats/<chat_id>")
def get_chat(chat_id):
    chat = DB.get_chat(chat_id)
    if not chat:
        return jsonify(error="Chat not found."), 404
    return jsonify(chat=chat, messages=DB.get_messages(chat_id))


@app.patch("/api/chats/<chat_id>")
def update_chat(chat_id):
    if not DB.get_chat(chat_id):
        return jsonify(error="Chat not found."), 404
    body = request.get_json(silent=True) or {}
    fields = {}
    if "title" in body:
        fields["title"] = (str(body["title"]).strip() or "New chat")[:120]
    if "persona_id" in body:
        fields["persona_id"] = body["persona_id"] or None
    if "pinned" in body:
        fields["pinned"] = 1 if body["pinned"] else 0
    DB.update_chat(chat_id, **fields)
    return jsonify(chat=DB.get_chat(chat_id))


@app.delete("/api/chats/<chat_id>")
def delete_chat(chat_id):
    DB.delete_chat(chat_id)
    return jsonify(ok=True)


@app.get("/api/chats/<chat_id>/export")
def export_chat(chat_id):
    chat = DB.get_chat(chat_id)
    if not chat:
        return jsonify(error="Chat not found."), 404
    msgs = DB.get_messages(chat_id)
    safe = re.sub(r"[^\w\- ]+", "", chat["title"]).strip().replace(" ", "-")[:60] or "chat"
    if request.args.get("format") == "json":
        body = json.dumps({"chat": chat, "messages": msgs}, ensure_ascii=False, indent=2)
        return Response(body, mimetype="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{safe}.json"'})
    lines = [f"# {chat['title']}", "",
             f"_Exported {dt.datetime.now():%Y-%m-%d %H:%M}_", ""]
    for m in msgs:
        who = "You" if m["role"] == "user" else "Assistant"
        lines += [f"### {who}", ""]
        for a in m.get("attachments") or []:
            lines.append(f"> 📎 {a.get('name')}")
        for s in m.get("steps") or []:
            if s.get("kind") == "tool":
                lines.append(f"> 🔧 {s.get('summary') or s.get('name')}")
        lines += ["", m.get("content") or "", ""]
    return Response("\n".join(lines), mimetype="text/markdown",
                    headers={"Content-Disposition": f'attachment; filename="{safe}.md"'})


@app.post("/api/chats/<chat_id>/stop")
def stop_chat(chat_id):
    return jsonify(stopped=cancel_stream(chat_id))


@app.post("/api/extract")
def extract_file():
    f = request.files.get("file")
    if not f:
        return jsonify(error="No file received."), 400
    try:
        return jsonify(files.extract(f.filename, f.read()))
    except files.ExtractError as exc:
        return jsonify(error=str(exc)), 400


# --------------------------------------------------------------------------- the chat stream

@app.post("/api/chat")
def chat():
    body = request.get_json(silent=True) or {}
    settings = DB.get_settings()
    cfg = llm.effective_config(settings)
    if not cfg["base_url"]:
        return jsonify(error="No server URL yet. Open Settings → Connection and paste your public URL."), 400

    opts = body.get("options") or {}
    mode = body.get("mode", "send")
    chat_id = body.get("chat_id")
    chat_row = DB.get_chat(chat_id) if chat_id else None
    if chat_id and not chat_row:
        return jsonify(error="Chat not found."), 404
    if not chat_row:
        chat_row = DB.create_chat(persona_id=opts.get("persona_id") or settings.get("default_persona_id"))
        chat_id = chat_row["id"]

    cancel_stream(chat_id)  # one reply at a time per chat
    user_msg = None
    if mode == "send":
        content = (body.get("content") or "").strip()
        attachments = clean_attachments(body.get("attachments"))
        if not content and not attachments:
            return jsonify(error="Nothing to send."), 400
        user_msg = DB.add_message(chat_id, "user", content, attachments=attachments)
        if chat_row["title"] == "New chat":
            chat_row["title"] = make_title(content or attachments[0]["name"])
            DB.update_chat(chat_id, title=chat_row["title"])
    elif mode == "edit":
        target = DB.get_message(body.get("message_id") or "")
        if not target or target["chat_id"] != chat_id or target["role"] != "user":
            return jsonify(error="Message not found."), 404
        DB.update_message(target["id"], content=(body.get("content") or "").strip())
        DB.delete_after(chat_id, target["seq"])
        user_msg = DB.get_message(target["id"])
    elif mode == "regenerate":
        DB.delete_trailing_assistant(chat_id)
    else:
        return jsonify(error=f"Unknown mode: {mode}"), 400

    history = DB.get_messages(chat_id)
    if not history or history[-1]["role"] != "user":
        return jsonify(error="There's no message to answer."), 400

    persona = DB.get_persona(chat_row.get("persona_id")) or DB.get_persona(settings.get("default_persona_id"))
    tool_names = []
    if opts.get("tools", settings.get("tools_on")):
        tool_names = [n for n in tools.ORDER if settings["tools"].get(n) and tool_available(n)]
    convo = llm.build_messages(system_prompt(persona, tool_names), history)
    params = {
        "temperature": settings.get("temperature"),
        "top_p": settings.get("top_p"),
        "max_tokens": settings.get("max_tokens"),
        "think": opts.get("think", settings.get("think", True)),
    }

    # Reserve the reply's place now, so a stopped reply can never land after a newer message.
    placeholder = DB.add_message(chat_id, "assistant", "", meta={"pending": True})
    ctl = {"cancel": threading.Event(), "resp": None}
    with ACTIVE_LOCK:
        ACTIVE[chat_id] = ctl

    def stream():
        started = time.time()
        summary = llm.new_summary()
        state = {"error": None, "stopped": True, "saved": None}

        def persist():
            if state["saved"] is not None:
                return state["saved"]
            with ACTIVE_LOCK:
                if ACTIVE.get(chat_id) is ctl:
                    del ACTIVE[chat_id]
            content = summary["content"].strip()
            if not (content or summary["steps"]):
                DB.delete_message(placeholder["id"])
                state["saved"] = False
                return False
            for s in summary["steps"]:
                if s.get("kind") == "tool" and s.get("status") == "running":
                    s.update(status="done", ok=False, summary=f"{tools.LABELS.get(s['name'], s['name'])} was interrupted")
            elapsed = time.time() - started
            tool_secs = sum(s.get("ms", 0) for s in summary["steps"] if s.get("kind") == "tool") / 1000
            usage = summary["usage"] or {}
            gen_secs = max(elapsed - tool_secs, 0.001)
            meta = {
                "elapsed": round(elapsed, 2),
                "usage": usage or None,
                "tok_s": round(usage["completion_tokens"] / gen_secs, 1) if usage.get("completion_tokens") else None,
                "model": cfg["model"],
                "model_file": llm.SERVER_INFO.get("model_file"),
                "stopped": state["stopped"],
                "error": state["error"],
                "notices": summary["notices"] or None,
                "think_secs": round(summary["think_ms"] / 1000, 1) if summary.get("think_ms") else None,
            }
            DB.update_message(placeholder["id"], content=content, steps=summary["steps"], meta=meta)
            state["saved"] = DB.get_message(placeholder["id"])
            return state["saved"]

        yield ndjson("meta", chat_id=chat_id, title=chat_row["title"], user_message=user_msg,
                     persona_id=chat_row.get("persona_id"), tools=tool_names)
        gen = llm.generate(cfg, convo, params, tool_names, summary, ctl)
        try:
            for event in gen:
                yield json.dumps(event, ensure_ascii=False) + "\n"
            state["stopped"] = ctl["cancel"].is_set()
        except llm.UpstreamError as exc:
            state.update(error=str(exc), stopped=False)
            yield ndjson("error", message=str(exc))
        except Exception as exc:  # never leave the browser hanging
            traceback.print_exc()
            state.update(error=f"Unexpected error: {type(exc).__name__}: {exc}", stopped=False)
            yield ndjson("error", message=state["error"])
        finally:
            gen.close()
            persist()  # also runs when the browser presses Stop and disconnects
        saved = state["saved"]
        yield ndjson("done", message=saved or None, chat_id=chat_id)

    return Response(stream_with_context(stream()), mimetype="application/x-ndjson",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "5050"))  # 5000 is taken by AirPlay on macOS
    cfg = llm.effective_config(DB.get_settings())
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0") else host
    print(f"\n  Local Chat  ->  http://{shown}:{port}")
    if host == "0.0.0.0":
        print("  Also on your network at http://<this-Mac's-IP>:" + str(port)
              + ("" if APP_PASSWORD else "   (tip: set APP_PASSWORD in .env)"))
    print(f"  Model       ->  {cfg['model']} @ {cfg['base_url'] or '(set the URL in Settings)'}\n")
    app.run(host=host, port=port, debug=os.getenv("FLASK_DEBUG") == "1", threaded=True)
