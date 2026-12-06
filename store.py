"""SQLite storage for chats, messages, personas and settings (one file: data/chats.db)."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT 'New chat',
    persona_id  TEXT,
    pinned      INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id          TEXT PRIMARY KEY,
    chat_id     TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL DEFAULT '',
    reasoning   TEXT,
    attachments TEXT,
    steps       TEXT,
    meta        TEXT,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, seq);
CREATE TABLE IF NOT EXISTS personas (
    id     TEXT PRIMARY KEY,
    name   TEXT NOT NULL,
    prompt TEXT NOT NULL DEFAULT '',
    sort   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

DEFAULT_PERSONAS = [
    ("general", "General",
     "You are a helpful, knowledgeable assistant. Answer clearly and directly. "
     "Use Markdown (headings, lists, tables, code blocks) when it makes the answer easier to read."),
    ("coder", "Coder",
     "You are an expert software engineer. Write correct, idiomatic, complete code that runs as-is. "
     "Explain briefly, then show the code. Point out edge cases and anything the user must change."),
    ("researcher", "Researcher",
     "You are a careful research assistant. When a question depends on current or specific facts, "
     "use the web_search tool, open the most relevant results with read_webpage, compare sources, "
     "and cite the URLs you relied on. Say clearly when sources disagree or are missing."),
    ("data-scientist", "Data scientist",
     "You are a senior data scientist. Help with Python (pandas, numpy, scikit-learn), SQL, statistics "
     "and machine learning. Prefer runnable code, state assumptions, and check results for sanity."),
    ("summarizer", "Summarizer",
     "Summarize the text or files the user provides. Start with a 2-3 sentence overview, then the key "
     "points as bullets, then any decisions, numbers or action items worth keeping."),
    ("editor", "Writing editor",
     "You are a sharp editor. Improve clarity, structure and tone while keeping the author's voice. "
     "Show the improved version first, then a short list of the main changes."),
]

DEFAULT_SETTINGS = {
    "base_url": "",
    "api_key": "",
    "model": "",
    "temperature": None,
    "top_p": None,
    "max_tokens": None,
    "think": True,
    "tools_on": False,
    "tools": {
        "web_search": True,
        "read_webpage": True,
        "calculator": True,
        "get_current_time": True,
        "run_python": False,
    },
    "default_persona_id": "general",
}

JSON_FIELDS = ("attachments", "steps", "meta")


def _now() -> float:
    return time.time()


def _id() -> str:
    return uuid.uuid4().hex[:16]


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            if not c.execute("SELECT 1 FROM personas LIMIT 1").fetchone():
                c.executemany(
                    "INSERT INTO personas (id, name, prompt, sort) VALUES (?, ?, ?, ?)",
                    [(pid, name, prompt, i) for i, (pid, name, prompt) in enumerate(DEFAULT_PERSONAS)],
                )

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------ chats

    def list_chats(self, query: str = "") -> list[dict]:
        with self._conn() as c:
            if query:
                like = f"%{query}%"
                rows = c.execute(
                    """SELECT DISTINCT c.* FROM chats c
                       LEFT JOIN messages m ON m.chat_id = c.id
                       WHERE c.title LIKE ? OR m.content LIKE ?
                       ORDER BY c.pinned DESC, c.updated_at DESC LIMIT 300""",
                    (like, like),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM chats ORDER BY pinned DESC, updated_at DESC LIMIT 500"
                ).fetchall()
        return [dict(r) for r in rows]

    def create_chat(self, persona_id: str | None = None, title: str = "New chat") -> dict:
        chat = {"id": _id(), "title": title, "persona_id": persona_id, "pinned": 0,
                "created_at": _now(), "updated_at": _now()}
        with self._conn() as c:
            c.execute(
                "INSERT INTO chats (id, title, persona_id, pinned, created_at, updated_at) "
                "VALUES (:id, :title, :persona_id, :pinned, :created_at, :updated_at)", chat)
        return chat

    def get_chat(self, chat_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        return dict(row) if row else None

    def update_chat(self, chat_id: str, **fields) -> None:
        allowed = {k: v for k, v in fields.items() if k in ("title", "persona_id", "pinned")}
        if not allowed:
            return
        sets = ", ".join(f"{k} = ?" for k in allowed)
        with self._conn() as c:
            c.execute(f"UPDATE chats SET {sets} WHERE id = ?", (*allowed.values(), chat_id))

    def delete_chat(self, chat_id: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM chats WHERE id = ?", (chat_id,))

    # ------------------------------------------------------------------ messages

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict:
        d = dict(row)
        for f in JSON_FIELDS:
            d[f] = json.loads(d[f]) if d.get(f) else None
        return d

    def get_messages(self, chat_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM messages WHERE chat_id = ? ORDER BY seq", (chat_id,)).fetchall()
        return [self._decode(r) for r in rows]

    def get_message(self, message_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        return self._decode(row) if row else None

    def add_message(self, chat_id: str, role: str, content: str, *, attachments=None,
                    reasoning=None, steps=None, meta=None) -> dict:
        msg = {
            "id": _id(), "chat_id": chat_id, "role": role, "content": content or "",
            "reasoning": reasoning or None,
            "attachments": json.dumps(attachments) if attachments else None,
            "steps": json.dumps(steps) if steps else None,
            "meta": json.dumps(meta) if meta else None,
            "created_at": _now(),
        }
        with self._conn() as c:
            seq = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE chat_id = ?",
                            (chat_id,)).fetchone()[0]
            msg["seq"] = seq
            c.execute(
                "INSERT INTO messages (id, chat_id, seq, role, content, reasoning, attachments, steps, meta, created_at) "
                "VALUES (:id, :chat_id, :seq, :role, :content, :reasoning, :attachments, :steps, :meta, :created_at)",
                msg)
            c.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (_now(), chat_id))
        return self.get_message(msg["id"])

    def update_message(self, message_id: str, **fields) -> None:
        cols = {}
        for k, v in fields.items():
            if k in JSON_FIELDS:
                cols[k] = json.dumps(v) if v else None
            elif k in ("content", "reasoning"):
                cols[k] = v
        if not cols:
            return
        sets = ", ".join(f"{k} = ?" for k in cols)
        with self._conn() as c:
            c.execute(f"UPDATE messages SET {sets} WHERE id = ?", (*cols.values(), message_id))

    def delete_message(self, message_id: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM messages WHERE id = ?", (message_id,))

    def delete_after(self, chat_id: str, seq: int) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM messages WHERE chat_id = ? AND seq > ?", (chat_id, seq))

    def delete_trailing_assistant(self, chat_id: str) -> None:
        """Remove assistant replies after the last user message (for Regenerate / Retry)."""
        with self._conn() as c:
            last_user = c.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM messages WHERE chat_id = ? AND role = 'user'",
                (chat_id,)).fetchone()[0]
            c.execute("DELETE FROM messages WHERE chat_id = ? AND seq > ?", (chat_id, last_user))

    # ------------------------------------------------------------------ personas

    def list_personas(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM personas ORDER BY sort, name").fetchall()
        return [dict(r) for r in rows]

    def get_persona(self, persona_id: str | None) -> dict | None:
        if not persona_id:
            return None
        with self._conn() as c:
            row = c.execute("SELECT * FROM personas WHERE id = ?", (persona_id,)).fetchone()
        return dict(row) if row else None

    def replace_personas(self, personas: list[dict]) -> list[dict]:
        keep = []
        with self._conn() as c:
            for i, p in enumerate(personas):
                name = (p.get("name") or "").strip()
                if not name:
                    continue
                pid = (p.get("id") or "").strip() or _id()
                c.execute(
                    "INSERT INTO personas (id, name, prompt, sort) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET name = excluded.name, prompt = excluded.prompt, sort = excluded.sort",
                    (pid, name[:60], (p.get("prompt") or "").strip(), i))
                keep.append(pid)
            if keep:
                marks = ",".join("?" * len(keep))
                c.execute(f"DELETE FROM personas WHERE id NOT IN ({marks})", keep)
        return self.list_personas()

    # ------------------------------------------------------------------ settings

    def get_settings(self) -> dict:
        with self._conn() as c:
            rows = c.execute("SELECT key, value FROM settings").fetchall()
        saved = {r["key"]: json.loads(r["value"]) for r in rows}
        out = json.loads(json.dumps(DEFAULT_SETTINGS))
        for k, v in saved.items():
            if k == "tools" and isinstance(v, dict):
                out["tools"].update({t: bool(on) for t, on in v.items() if t in out["tools"]})
            elif k in out:
                out[k] = v
        return out

    def save_settings(self, updates: dict) -> dict:
        current = self.get_settings()
        with self._conn() as c:
            for k, v in updates.items():
                if k not in DEFAULT_SETTINGS:
                    continue
                if k == "tools" and isinstance(v, dict):
                    merged = dict(current["tools"])
                    merged.update({t: bool(on) for t, on in v.items() if t in merged})
                    v = merged
                c.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                          "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, json.dumps(v)))
        return self.get_settings()
