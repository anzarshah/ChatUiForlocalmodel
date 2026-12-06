"""Turn uploaded files into text the model can read."""
from __future__ import annotations

import io
import re
import zipfile

MAX_CHARS = 60_000  # roughly 15k tokens; keeps room in the context window

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini",
    ".cfg", ".log", ".xml", ".sql", ".py", ".ipynb", ".js", ".ts", ".tsx", ".jsx", ".java", ".kt",
    ".swift", ".go", ".rs", ".rb", ".php", ".c", ".h", ".cpp", ".hpp", ".cs", ".sh", ".bash", ".zsh",
    ".ps1", ".bat", ".r", ".m", ".scala", ".lua", ".pl", ".css", ".scss", ".vue", ".svelte", ".tex",
    ".env.example", ".gitignore", ".dockerfile",
}


class ExtractError(ValueError):
    pass


def _clip(text: str) -> tuple[str, bool]:
    text = text.replace("\x00", "")
    text = re.sub(r"\n{4,}", "\n\n\n", text).strip()
    if len(text) > MAX_CHARS:
        return text[:MAX_CHARS], True
    return text, False


def _pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise ExtractError("Reading PDFs needs the pypdf package (pip install pypdf).") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as exc:
                raise ExtractError("This PDF is password-protected.") from exc
        parts = []
        for i, page in enumerate(reader.pages[:300], 1):
            text = (page.extract_text() or "").strip()
            if text:
                parts.append(f"[page {i}]\n{text}")
    except ExtractError:
        raise
    except Exception as exc:
        raise ExtractError(f"Couldn't read this PDF ({type(exc).__name__}).") from exc
    if not parts:
        raise ExtractError("This PDF has no selectable text (it may be a scan).")
    return "\n\n".join(parts)


def _docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
    except Exception as exc:
        raise ExtractError("Couldn't open this Word file.") from exc
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    for a, b in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'")):
        text = text.replace(a, b)
    return text


def _html(data: bytes) -> str:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(data, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    return soup.get_text("\n")


def _plain(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    text = data.decode("utf-8", errors="replace")
    if text.count("�") > max(20, len(text) // 50):
        raise ExtractError("This looks like a binary file. Supported: text, code, CSV/JSON, PDF, Word (.docx), HTML.")
    return text


def extract(filename: str, data: bytes) -> dict:
    name = (filename or "file").rsplit("/", 1)[-1]
    lower = name.lower()
    ext = "." + lower.rsplit(".", 1)[-1] if "." in lower else ""
    if not data:
        raise ExtractError("The file is empty.")
    if ext == ".pdf" or data[:5] == b"%PDF-":
        text = _pdf(data)
    elif ext == ".docx":
        text = _docx(data)
    elif ext in (".html", ".htm"):
        text = _html(data)
    elif ext in (".xlsx", ".xls", ".pptx", ".ppt", ".doc", ".zip", ".png", ".jpg", ".jpeg", ".gif", ".webp"):
        raise ExtractError(f"{ext} files aren't supported here. Export to CSV/PDF/text first"
                           + (", or attach the image with the image button." if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp") else "."))
    else:
        text = _plain(data)
    text, truncated = _clip(text)
    if not text:
        raise ExtractError("No readable text found in this file.")
    return {"name": name, "kind": "text", "text": text, "chars": len(text), "truncated": truncated}
