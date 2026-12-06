"""Tools the model can call: web search, read a web page, calculator, clock, and (opt-in) Python."""
from __future__ import annotations

import ast
import datetime as dt
import ipaddress
import math
import operator
import os
import re
import socket
import subprocess
import sys
import tempfile
from urllib.parse import urljoin, urlparse

import requests

USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MAX_RESULT_CHARS = 14_000
PAGE_CHARS = 12_000
PYTHON_TIMEOUT = 30

ORDER = ["web_search", "read_webpage", "calculator", "get_current_time", "run_python"]

LABELS = {
    "web_search": "Web search",
    "read_webpage": "Read web pages",
    "calculator": "Calculator",
    "get_current_time": "Date & time",
    "run_python": "Run Python",
}

SPECS = {
    "web_search": {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web. Returns titles, URLs and snippets. Use it for current events, "
                           "facts you are unsure about, prices, documentation, people and companies.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The search query"},
                    "max_results": {"type": "integer", "description": "How many results, 1-10 (default 5)"},
                },
                "required": ["query"],
            },
        },
    },
    "read_webpage": {
        "type": "function",
        "function": {
            "name": "read_webpage",
            "description": "Open a public web page (or PDF) by URL and return its main text. "
                           "Use it after web_search to read the most relevant results.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Full http(s) URL"}},
                "required": ["url"],
            },
        },
    },
    "calculator": {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "Evaluate a math expression exactly, e.g. '(17*23)/4', 'sqrt(2)*pi', '1.07**10 * 5000'. "
                           "Supports + - * / // % ** and sqrt, log, log10, exp, sin, cos, tan, floor, ceil, "
                           "factorial, abs, round, min, max, pi, e.",
            "parameters": {
                "type": "object",
                "properties": {"expression": {"type": "string"}},
                "required": ["expression"],
            },
        },
    },
    "get_current_time": {
        "type": "function",
        "function": {
            "name": "get_current_time",
            "description": "Get the current date and time, optionally in an IANA time zone like 'Asia/Kolkata'.",
            "parameters": {
                "type": "object",
                "properties": {"timezone": {"type": "string", "description": "IANA time zone (optional)"}},
            },
        },
    },
    "run_python": {
        "type": "function",
        "function": {
            "name": "run_python",
            "description": "Run a short Python 3 script and return what it prints (stdout and stderr). "
                           "Use for data processing, precise calculations, simulations and checking code. "
                           f"Print every result you need. No input(); {PYTHON_TIMEOUT}s time limit; "
                           "files do not persist between runs.",
            "parameters": {
                "type": "object",
                "properties": {"code": {"type": "string", "description": "Complete Python script"}},
                "required": ["code"],
            },
        },
    },
}


class ToolError(Exception):
    pass


def specs(names) -> list[dict]:
    return [SPECS[n] for n in ORDER if n in names]


# --------------------------------------------------------------------------- web search

def web_search(query: str, max_results: int = 5) -> dict:
    query = (query or "").strip()
    if not query:
        raise ToolError("Empty search query.")
    try:
        from ddgs import DDGS
    except ImportError as exc:
        raise ToolError("Web search needs the ddgs package: pip install ddgs") from exc
    try:
        n = max(1, min(10, int(max_results or 5)))
    except (TypeError, ValueError):
        n = 5
    try:
        raw = DDGS(timeout=15).text(query, max_results=n) or []
    except Exception as exc:
        raise ToolError(f"Search failed ({type(exc).__name__}: {str(exc)[:120]})") from exc
    results = [{"title": (r.get("title") or "").strip(), "url": r.get("href") or r.get("url") or "",
                "snippet": (r.get("body") or "").strip()} for r in raw]
    results = [r for r in results if r["url"]][:n]
    if not results:
        text = f"No results for: {query}"
    else:
        text = "\n\n".join(f"[{i}] {r['title']}\nURL: {r['url']}\n{r['snippet']}" for i, r in enumerate(results, 1))
    return {
        "text": text,
        "summary": f"Searched “{query}”, {len(results)} result{'s' if len(results) != 1 else ''}",
        "display": {"query": query, "results": results},
    }


# --------------------------------------------------------------------------- read web page

def _check_public(url: str) -> None:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ToolError("Only full http(s) URLs can be opened.")
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise ToolError(f"Couldn't resolve {p.hostname}.") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ToolError("That address is on a private network, so it was blocked.")


def _clean_lines(text: str) -> str:
    lines, prev = [], None
    for line in text.splitlines():
        line = re.sub(r"[ \t ]+", " ", line).strip()
        if not line or line == prev:
            continue
        lines.append(line)
        prev = line
    return "\n".join(lines)


def read_webpage(url: str) -> dict:
    url = (url or "").strip()
    if url and "://" not in url:
        url = "https://" + url
    resp = None
    for _ in range(6):  # follow redirects ourselves so each hop is checked
        _check_public(url)
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.8"},
                                timeout=(10, 25), stream=True, allow_redirects=False)
        except requests.RequestException as exc:
            raise ToolError(f"Couldn't open the page ({type(exc).__name__}).") from exc
        if resp.is_redirect and resp.headers.get("location"):
            url = urljoin(url, resp.headers["location"])
            resp.close()
            continue
        break
    if resp is None or resp.is_redirect:
        raise ToolError("Too many redirects.")
    if resp.status_code >= 400:
        resp.close()
        raise ToolError(f"The site answered HTTP {resp.status_code}.")
    data = b""
    for chunk in resp.iter_content(65536):
        data += chunk
        if len(data) > 4_000_000:
            break
    resp.close()

    ctype = (resp.headers.get("Content-Type") or "").lower()
    title = ""
    if "pdf" in ctype or data[:5] == b"%PDF-":
        from files import ExtractError, _pdf
        try:
            text = _pdf(data)
        except ExtractError as exc:
            raise ToolError(str(exc)) from exc
    elif "html" in ctype or data.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(data, "html.parser")
        title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "aside",
                         "form", "iframe", "button"]):
            tag.decompose()
        main = soup.find("article") or soup.find("main") or soup.body or soup
        text = main.get_text("\n")
        if len(text.strip()) < 400 and main is not soup:
            text = soup.get_text("\n")
    elif ctype.startswith("text/") or "json" in ctype or "xml" in ctype:
        text = data.decode(resp.encoding or "utf-8", errors="replace")
    else:
        raise ToolError(f"Can't read this kind of file ({ctype or 'unknown type'}).")

    text = _clean_lines(text)
    truncated = len(text) > PAGE_CHARS
    text = text[:PAGE_CHARS]
    host = urlparse(url).hostname or url
    header = f"Title: {title}\nURL: {url}\n\n" if title else f"URL: {url}\n\n"
    return {
        "text": header + text + ("\n\n[…page truncated]" if truncated else ""),
        "summary": f"Read {title[:70] or host}",
        "display": {"url": url, "title": title, "host": host, "chars": len(text)},
    }


# --------------------------------------------------------------------------- calculator

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {name: getattr(math, name) for name in (
    "sqrt", "log", "log10", "log2", "exp", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sinh",
    "cosh", "tanh", "floor", "ceil", "fabs", "factorial", "gcd", "degrees", "radians", "hypot", "comb", "perm")}
_FUNCS.update({"abs": abs, "round": round, "min": min, "max": max})
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau, "inf": math.inf}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 1000 or (abs(left) > 1e6 and right > 60)):
            raise ToolError("That power is too large to compute here.")
        return _BIN[type(node.op)](left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
        args = [_eval(a) for a in node.args]
        if node.func.id in ("factorial", "comb", "perm") and any(abs(a) > 2000 for a in args):
            raise ToolError("Number too large for factorial here.")
        return _FUNCS[node.func.id](*args)
    raise ToolError("Unsupported expression. Use numbers, + - * / // % **, and math functions.")


def calculator(expression: str) -> dict:
    expr = (expression or "").strip()
    cleaned = expr.replace("^", "**").replace("×", "*").replace("÷", "/").replace(",", "")
    try:
        tree = ast.parse(cleaned, mode="eval")
        value = _eval(tree)
    except ToolError:
        raise
    except ZeroDivisionError as exc:
        raise ToolError("Division by zero.") from exc
    except (SyntaxError, ValueError, TypeError, OverflowError) as exc:
        raise ToolError(f"Couldn't evaluate: {exc}") from exc
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        shown = str(int(value))
    elif isinstance(value, float):
        shown = f"{value:.12g}"
    else:
        shown = str(value)
    return {"text": f"{expr} = {shown}", "summary": f"{expr} = {shown}", "display": {"expression": expr, "result": shown}}


# --------------------------------------------------------------------------- time

def get_current_time(timezone: str | None = None) -> dict:
    if timezone:
        try:
            from zoneinfo import ZoneInfo
            now = dt.datetime.now(ZoneInfo(timezone))
        except Exception as exc:
            raise ToolError(f"Unknown time zone: {timezone}") from exc
    else:
        now = dt.datetime.now().astimezone()
    text = now.strftime("%A, %B %d, %Y, %I:%M %p %Z").replace(" 0", " ") + f" (ISO {now.isoformat(timespec='seconds')})"
    return {"text": text, "summary": "Checked the date and time", "display": {"now": text}}


# --------------------------------------------------------------------------- python

def run_python(code: str) -> dict:
    code = code or ""
    if not code.strip():
        raise ToolError("No code given.")
    with tempfile.TemporaryDirectory(prefix="llmchat-py-") as work:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": work, "TMPDIR": work,
               "PYTHONIOENCODING": "utf-8", "MPLBACKEND": "Agg", "LANG": "en_US.UTF-8"}
        try:
            p = subprocess.run([sys.executable, "-I", "-c", code], cwd=work, env=env, capture_output=True,
                               text=True, timeout=PYTHON_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            raise ToolError(f"Stopped after {PYTHON_TIMEOUT} seconds.") from exc
    out, err = (p.stdout or "")[-8000:], (p.stderr or "")[-4000:]
    text = f"exit code: {p.returncode}\n"
    if out:
        text += f"--- stdout ---\n{out}\n"
    if err:
        text += f"--- stderr ---\n{err}\n"
    if not out and not err:
        text += "(no output — use print() to show results)"
    outcome = "finished" if p.returncode == 0 else f"exited with code {p.returncode}"
    return {"text": text, "summary": f"Ran Python, {outcome}",
            "display": {"code": code, "stdout": out, "stderr": err, "exit_code": p.returncode}}


# --------------------------------------------------------------------------- dispatch

FUNCS = {
    "web_search": lambda a: web_search(a.get("query", ""), a.get("max_results", 5)),
    "read_webpage": lambda a: read_webpage(a.get("url", "")),
    "calculator": lambda a: calculator(a.get("expression", "")),
    "get_current_time": lambda a: get_current_time(a.get("timezone")),
    "run_python": lambda a: run_python(a.get("code", "")),
}


def run(name: str, args: dict, allowed: set) -> dict:
    """Run one tool call. Never raises: errors come back as text the model can read."""
    if name not in FUNCS or name not in allowed:
        return {"ok": False, "text": f"Error: the tool '{name}' is not available.",
                "summary": f"Unknown tool: {name}", "display": {}}
    try:
        result = FUNCS[name](args if isinstance(args, dict) else {})
        result["ok"] = True
    except ToolError as exc:
        result = {"ok": False, "text": f"Error: {exc}", "summary": f"{LABELS.get(name, name)} failed: {exc}",
                  "display": {}}
    except Exception as exc:  # a tool bug should never kill the chat
        result = {"ok": False, "text": f"Error: {type(exc).__name__}: {exc}",
                  "summary": f"{LABELS.get(name, name)} failed", "display": {}}
    result["text"] = result["text"][:MAX_RESULT_CHARS]
    return result
