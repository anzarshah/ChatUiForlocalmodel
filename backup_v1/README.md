# Local Chat

A small Flask chatbot that talks to the `qwen3.6` model running on your other machine,
through its OpenAI-compatible `/chat/completions` endpoint, the same one your PowerShell
test calls. Replies stream in token by token. Qwen's thinking is shown in a collapsible panel,
and the conversation is kept in your browser between refreshes.

## Run it (macOS)

```bash
cd ~/RSH/LLM_local
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open **http://127.0.0.1:5050**. Port 5000 is avoided because AirPlay Receiver uses it on macOS.

## Point it at the model

Pick one of these:

1. **Settings panel (easiest):** paste the URL and key, press *Test connection*, then *Save*.
2. **`.env` file:** `cp .env.example .env`, then fill in `LLM_BASE_URL` and `LLM_API_KEY`.
3. **Copy the two files:** put `public-url.txt` and `api-key.txt` from `D:\shaha\llm\` next to
   `app.py`. The app reads them on every request, so a new tunnel URL takes effect without a restart.

The URL is exactly what `$u` holds in your PowerShell snippet, i.e. the part before `/chat/completions`
(usually ending in `/v1`). To print the values on the Windows machine:

```powershell
Get-Content D:\shaha\llm\public-url.txt
Get-Content D:\shaha\llm\api-key.txt
```

## Features

- Streams tokens as they arrive, with a Stop button (Esc also stops)
- **Thinking toggle.** Off sends `chat_template_kwargs: {enable_thinking: false}`, which Qwen3
  honours on llama.cpp, vLLM and SGLang, so simple questions come back much faster. Servers that
  don't support this setting ignore it.
- Thinking is read from `reasoning_content` / `reasoning` fields or from `<think>` tags. It is
  never sent back to the model in the history.
- Markdown, syntax-highlighted code blocks with copy buttons, plus Regenerate and Retry
- Connection indicator in the top bar with plain-English errors (bad key, tunnel down, wrong path)
- System prompt and temperature in Settings
- Timing and token speed under each reply, when the server reports usage

## Files

```
app.py               Flask backend: /api/chat (streaming proxy), /api/health, /api/config
templates/index.html Chat page
static/app.js        Chat logic (streaming reader, rendering, settings)
static/style.css     Styles (light + dark)
static/vendor/       marked, DOMPurify, highlight.js, bundled so it works offline
```

## Notes

- The API key stays on your Mac. The browser talks only to Flask, and Flask calls the model.
- `HOST=0.0.0.0` in `.env` lets your phone on the same Wi-Fi use the app. Anyone on that network
  could then use your model too, so leave it at `127.0.0.1` unless you need it.
- Long thinking runs are fine: the app waits up to `LLM_TIMEOUT` (600s) between tokens.
