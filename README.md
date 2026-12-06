# Local Chat v2

A chat app for the model running on your PC (llama-server behind ngrok). It runs on your Mac and
talks to the model over its OpenAI-compatible API.

## What's new in v2

- **Chat history.** Chats are saved in `data/chats.db` and listed in a searchable sidebar. You can
  rename, delete and download any chat as Markdown, and it opens the same on any browser or device.
- **Model status panel** (bottom left). Shows the model file actually loaded, its context size,
  whether it reads images, and live tokens per second. Click it to check again.
- **Tools** (switch next to the message box). The model can search the web, read pages and PDFs,
  use a calculator, check the time and, if you allow it, run Python. Each step shows up in the reply.
- **Attachments.** Drop in a PDF, Word file, CSV, code or text file and the model reads it. Images
  work when the model has vision. You can also drag files onto the window or paste screenshots.
- **Personas.** Saved system prompts (General, Coder, Researcher, Data scientist, Summarizer,
  Writing editor). Pick one per chat at the top and edit them in Settings.
- **Better editing.** Edit a sent message and resend it, regenerate the last answer, or press Stop.
  Stop now also stops generation on the PC instead of leaving it running.
- **Context gauge.** Shows how full the model's context window is, so you know when to start a new chat.
- **Also:** math rendering, dictation (mic button), light and dark mode, a phone layout, and
  "Add to Home Screen" support.

## Update from v1

```bash
cd ~/RSH/LLM_local
source .venv/bin/activate
pip install -r requirements.txt      # adds ddgs (search), pypdf (PDFs), beautifulsoup4 (web pages)
python app.py
```

Open **http://127.0.0.1:5050**. Your `.env` still works: URL, key and model are read from it unless
you override them in Settings. The v1 files are kept in `backup_v1/`.

## Tools need `--jinja`

llama-server only accepts tools when it's started with `--jinja`. If your start script doesn't pass
it, replies come back without tools and say so. In that case, add `--jinja` to the llama-server
command in `start-server.ps1` on the PC.

## Use it from your phone

Set these in `.env`, restart the app, then open `http://<your-Mac's-IP>:5050` on the phone (same Wi-Fi):

```
HOST=0.0.0.0
APP_PASSWORD=pick-something
```

The browser asks for a username and password; any username works.

## Keyboard

| Key | Action |
|---|---|
| Enter / Shift+Enter | Send / new line |
| Esc | Stop the reply |
| ⌘K (Ctrl K) | New chat |
| / | Focus the message box |
| ⌘Enter in an edit box | Send the edited message |

## Files

```
app.py        Routes: chats, settings, personas, file reading, the streaming chat
llm.py        Talks to llama-server: streaming, thinking, tool-call loop, /props server info
tools.py      Web search, read web page, calculator, time, Python
store.py      SQLite storage (data/chats.db)
files.py      Text extraction from PDF, Word, CSV, code
templates/    Page
static/       app.js, style.css, fonts, icons, bundled libraries (works offline)
```

## Notes

- Your API key stays on the Mac. The browser only talks to this app.
- Web pages on private network addresses (localhost, 192.168.x.x, …) are blocked from the reader tool.
- Run Python is off by default. When on, scripts run on your Mac in a temporary folder with a
  30-second limit.
