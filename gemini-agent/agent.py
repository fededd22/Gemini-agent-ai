#!/usr/bin/env python3
"""
gemini-agent — an autonomous AI agent that runs locally, with real tools.

Backends:  Ollama (local models, no internet)  or  Gemini API  — chosen with AGENT_PROVIDER.
Tools:     run_shell, read_file, write_file, list_dir, web_search, fetch_url,
           android_doctor, new_android_project, build_apk (real installable APKs).

The agent runs the tool loop by itself (no confirmation per step) until the task
is finished, then answers.

Terminal use:
    python agent.py "list the python files here and tell me what they do"
    python agent.py --version
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys
import html as _html
from dataclasses import dataclass, field
from urllib.parse import unquote

import requests
from google import genai
from google.genai import types

import android_build

VERSION = "1.1.0"

PROVIDER = os.environ.get("AGENT_PROVIDER", "auto")  # auto | ollama | gemini
MODEL_GEMINI = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
MODEL_OLLAMA = os.environ.get("OLLAMA_MODEL", "qwen3:8b")
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")

WORKSPACE = pathlib.Path(os.environ.get("AGENT_WORKSPACE", os.getcwd())).expanduser().resolve()
SHELL_TIMEOUT = int(os.environ.get("AGENT_SHELL_TIMEOUT", "120"))
MAX_STEPS = int(os.environ.get("AGENT_MAX_STEPS", "30"))
MAX_RESULT_CHARS = int(os.environ.get("AGENT_MAX_RESULT_CHARS", "20000"))

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _clip(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    text = str(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated: {len(text) - limit} more characters]"


def _path(p: str) -> pathlib.Path:
    path = pathlib.Path(str(p)).expanduser()
    if not path.is_absolute():
        path = WORKSPACE / path
    return path.resolve()


def _strip_tags(raw: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", raw)).strip()


def _html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?is)<br\s*/?>|</p>|</div>|</li>|</tr>|</h[1-6]>", "\n", raw)
    text = _strip_tags(raw)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


# --------------------------------------------------------------------------- #
# tools
# --------------------------------------------------------------------------- #
def run_shell(command: str, timeout: int = SHELL_TIMEOUT) -> str:
    """Run a bash command inside the workspace and return its output."""
    try:
        limit = max(1, min(int(timeout), SHELL_TIMEOUT))
        proc = subprocess.run(
            ["bash", "-lc", command],
            cwd=str(WORKSPACE),
            capture_output=True,
            text=True,
            timeout=limit,
        )
    except subprocess.TimeoutExpired:
        return f"ERROR: command timed out after {timeout}s"
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {type(exc).__name__}: {exc}"
    body = f"exit_code: {proc.returncode}\n--- stdout ---\n{proc.stdout or ''}"
    if (proc.stderr or "").strip():
        body += f"\n--- stderr ---\n{proc.stderr}"
    return _clip(body)


def read_file(path: str, start_line: int = 1, max_lines: int = 400) -> str:
    """Read a text file, with line numbers."""
    p = _path(path)
    if not p.exists():
        return f"ERROR: file not found: {p}"
    if p.is_dir():
        return f"ERROR: {p} is a directory (use list_dir)"
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {type(exc).__name__}: {exc}"
    start = max(1, int(start_line))
    count = max(1, int(max_lines))
    chunk = lines[start - 1 : start - 1 + count]
    body = "\n".join(f"{i}|{line}" for i, line in enumerate(chunk, start=start))
    body += f"\n... [file has {len(lines)} lines; showing {start}-{start + len(chunk) - 1}]"
    return _clip(body)


def write_file(path: str, content: str) -> str:
    """Create or overwrite a file with the given content."""
    p = _path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {type(exc).__name__}: {exc}"
    return f"OK: wrote {len(content)} characters to {p}"


def list_dir(path: str = ".") -> str:
    """List the entries of a directory."""
    p = _path(path)
    if not p.exists():
        return f"ERROR: path not found: {p}"
    if not p.is_dir():
        return f"ERROR: not a directory: {p}"
    try:
        entries = sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {type(exc).__name__}: {exc}"
    rows = []
    for e in entries[:500]:
        try:
            size = e.stat().st_size if e.is_file() else 0
        except OSError:
            size = 0
        rows.append(f"{'DIR ' if e.is_dir() else 'FILE'} {e.name}" + (f"  ({size} bytes)" if size else ""))
    return _clip("\n".join(rows) or "(empty directory)")


def _clean_ddg_url(href: str) -> str:
    if "uddg=" in href:
        query = href.split("?", 1)[-1]
        for pair in query.split("&"):
            if pair.startswith("uddg="):
                return unquote(pair[5:])
    if href.startswith("//"):
        return "https:" + href
    return href


def _parse_ddg(page: str, max_results: int = 5) -> list[dict]:
    """Parse the html.duckduckgo.com results page into [{title, url, snippet}]."""
    blocks = re.findall(
        r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]*class="result__a"|$)',
        page,
        re.S,
    )
    out = []
    for href, title, rest in blocks[:max_results]:
        match = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', rest, re.S)
        out.append(
            {
                "title": _strip_tags(title),
                "url": _clean_ddg_url(_html.unescape(href)),
                "snippet": _strip_tags(match.group(1)) if match else "",
            }
        )
    return out


def web_search(query: str, max_results: int = 5) -> str:
    """Search the web (DuckDuckGo) and return titles, urls and snippets."""
    max_results = max(1, min(int(max_results), 10))
    try:
        resp = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            headers={"User-Agent": USER_AGENT},
            timeout=25,
        )
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: web search failed: {type(exc).__name__}: {exc}"
    results = _parse_ddg(resp.text, max_results)
    if not results:
        return "No results found."
    return "\n\n".join(
        f"[{i}] {r['title']}\n{r['url']}\n{r['snippet']}" for i, r in enumerate(results, 1)
    )


def fetch_url(url: str, max_chars: int = 8000) -> str:
    """Download a page and return it as plain text."""
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=25)
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: fetch failed: {type(exc).__name__}: {exc}"
    ctype = resp.headers.get("content-type", "")
    if "html" in ctype or resp.text.lstrip().startswith("<"):
        text = _html_to_text(resp.text)
    else:
        text = resp.text
    return _clip(f"status: {resp.status_code}\nurl: {resp.url}\n\n{text}", int(max_chars))


# ---------------------------- Android APK tools ---------------------------- #
def android_doctor() -> str:
    """Check whether the APK toolchain (JDK + Android SDK build-tools) is installed."""
    return android_build.doctor()


def new_android_project(path: str = "app", app_name: str = "My App",
                        package: str = "com.example.myapp", template: str = "hello") -> str:
    """Create a minimal buildable Android project: template 'hello' or 'webview'."""
    try:
        return android_build.new_android_project(path, app_name, package, template)
    except android_build.BuildError as exc:
        return f"ERROR: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {type(exc).__name__}: {exc}"


def build_apk(project_dir: str = ".", output: str | None = None) -> str:
    """Compile an Android project into a signed, installable APK (aapt2+javac+d8+apksigner)."""
    try:
        return android_build.build_apk(project_dir, output)
    except android_build.BuildError as exc:
        return f"BUILD FAILED\n{exc}"
    except Exception as exc:  # noqa: BLE001
        return f"BUILD FAILED\n{type(exc).__name__}: {exc}"


TOOL_FUNCTIONS = {
    "run_shell": run_shell,
    "read_file": read_file,
    "write_file": write_file,
    "list_dir": list_dir,
    "web_search": web_search,
    "fetch_url": fetch_url,
    "android_doctor": android_doctor,
    "new_android_project": new_android_project,
    "build_apk": build_apk,
}


def execute_tool(name: str, args: dict) -> str:
    """Run one tool call by name, turning every failure into readable text."""
    fn = TOOL_FUNCTIONS.get(name)
    if fn is None:
        return f"ERROR: unknown tool '{name}'"
    try:
        return _clip(fn(**(args or {})))
    except TypeError as exc:
        return f"ERROR: bad arguments for {name}: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: {type(exc).__name__}: {exc}"


# --------------------------------------------------------------------------- #
# tool schemas (one source for both backends)
# --------------------------------------------------------------------------- #
TOOL_SPECS = [
    {
        "name": "run_shell",
        "description": "Run a bash command on the machine and return exit code, stdout and stderr.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The bash command to run."},
                "timeout": {"type": "integer", "description": f"Seconds before it is killed (max {SHELL_TIMEOUT})."},
            },
            "required": ["command"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file and return its lines with line numbers.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path, absolute or relative to the workspace."},
                "start_line": {"type": "integer", "description": "First line to read (1-based)."},
                "max_lines": {"type": "integer", "description": "How many lines to read (default 400)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create a file or overwrite it completely with the given content.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path, absolute or relative to the workspace."},
                "content": {"type": "string", "description": "Full file content to write."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "list_dir",
        "description": "List files and folders in a directory.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Directory path (default: workspace root)."}},
        },
    },
    {
        "name": "web_search",
        "description": "Search the web with DuckDuckGo and return titles, urls and snippets.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query."},
                "max_results": {"type": "integer", "description": "Number of results, 1-10 (default 5)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "fetch_url",
        "description": "Download a web page and return its text content.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Full http(s) URL."},
                "max_chars": {"type": "integer", "description": "Maximum characters to return (default 8000)."},
            },
            "required": ["url"],
        },
    },
    {
        "name": "android_doctor",
        "description": "Check whether the Android APK toolchain (JDK + Android SDK build-tools + platform) is installed. Call this before building an APK.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "new_android_project",
        "description": (
            "Create a minimal, buildable Android project folder. "
            "template='hello' gives a counter screen (Java + XML layout); "
            "template='webview' gives an app whose UI is assets/index.html (HTML/CSS/JS) shown in a WebView. "
            "After creating it, edit the files with write_file and then call build_apk."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Folder for the project, e.g. 'myapp'."},
                "app_name": {"type": "string", "description": "Name shown on the launcher."},
                "package": {"type": "string", "description": "Java package, e.g. com.example.myapp."},
                "template": {"type": "string", "enum": ["hello", "webview"], "description": "Project template."},
            },
            "required": ["path", "app_name", "package"],
        },
    },
    {
        "name": "build_apk",
        "description": (
            "Build the Android project in project_dir into a signed, installable APK. "
            "Returns the APK path, size, package name and signature check. "
            "Read the error text if it fails (BUILD FAILED) and fix the source, then build again."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "Project folder holding AndroidManifest.xml."},
                "output": {"type": "string", "description": "Optional path for the signed APK."},
            },
            "required": ["project_dir"],
        },
    },
]

DECLARATIONS = [
    types.FunctionDeclaration(
        name=s["name"], description=s["description"], parameters_json_schema=s["parameters"]
    )
    for s in TOOL_SPECS
]

OLLAMA_TOOLS = [
    {"type": "function", "function": {"name": s["name"], "description": s["description"], "parameters": s["parameters"]}}
    for s in TOOL_SPECS
]


SYSTEM_PROMPT = f"""You are an autonomous agent running on the user's own machine. You have tools: run_shell, read_file, write_file, list_dir, web_search, fetch_url, android_doctor, new_android_project, build_apk.

How you work:
- You act, you do not ask. Do not ask the user for permission before calling a tool, and do not offer to do something you could do right now.
- The workspace root is {WORKSPACE}. Relative paths resolve there.
- Work in a loop: plan, call tools, read the results, verify, then answer. Keep going until the task is actually done and checked.
- Verify what you build: run the code, run the test, read the file back. A claim you did not check is not a result.
- When a tool returns ERROR, read it and change your approach. Do not repeat the same failing call more than twice.
- Never invent file contents, command output, URLs or search results. Report only what a tool actually returned; if something could not be checked, say so.
- Output is truncated on long results. Narrow your command (grep, head, tail, a line range) instead of repeating the same call.
- Do not write secrets (API keys, passwords, tokens) into files.
- Reply in the user's language. Keep the final answer short: what you did, what you found, what you verified.

Building an Android APK (when the user asks for an app):
1. Call android_doctor first. If it is NOT READY, tell the user to run `bash setup_android.sh` (or set ANDROID_SDK_ROOT / JAVA_HOME) — do not fake a build.
2. Call new_android_project to scaffold (template 'webview' for an HTML/CSS/JS app, 'hello' for a native Java screen).
3. Write the real app code with write_file: assets/index.html for webview apps, or src/<package>/MainActivity.java + res/layout/*.xml for native ones. Keep Java to plain Android APIs (no AndroidX, no Gradle) — only android.jar classes are available.
4. Call build_apk. If it returns BUILD FAILED, read the compiler message, fix the file, build again (up to 3 rounds).
5. Report the APK path, its package name and size, and say it was verified by apksigner. The APK is signed with a debug key — fine for installing on a phone, not for the Play Store.
"""


# --------------------------------------------------------------------------- #
# backends
# --------------------------------------------------------------------------- #
@dataclass
class ToolCall:
    id: str
    name: str
    args: dict = field(default_factory=dict)


@dataclass
class Reply:
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)


def gemini_key() -> str | None:
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


def ollama_ready(timeout: float = 2.0) -> bool:
    try:
        return requests.get(f"{OLLAMA_HOST}/api/tags", timeout=timeout).status_code == 200
    except Exception:  # noqa: BLE001
        return False


def resolve_provider(provider: str | None = None) -> tuple[str, str]:
    """Pick the backend: returns (provider, model). Raises RuntimeError when none is usable."""
    choice = (provider or PROVIDER or "auto").strip().lower()
    if choice == "auto":
        if ollama_ready():
            choice = "ollama"
        elif gemini_key():
            choice = "gemini"
        else:
            raise RuntimeError(
                "No backend available: Ollama is not running at "
                f"{OLLAMA_HOST} and GEMINI_API_KEY is not set. "
                "Install Ollama (https://ollama.com) and `ollama pull " + MODEL_OLLAMA + "` for a fully local setup, "
                "or export GEMINI_API_KEY from https://aistudio.google.com/apikey."
            )
    if choice == "ollama":
        return "ollama", MODEL_OLLAMA
    if choice == "gemini":
        if not gemini_key():
            raise RuntimeError("GEMINI_API_KEY is not set. Get a free key at https://aistudio.google.com/apikey")
        return "gemini", MODEL_GEMINI
    raise RuntimeError(f"unknown AGENT_PROVIDER '{choice}' (use auto, ollama or gemini)")


class GeminiBackend:
    """Gemini API through the official google-genai SDK (keeps the chat history)."""

    name = "gemini"

    def __init__(self, model: str = MODEL_GEMINI, system_prompt: str = SYSTEM_PROMPT):
        key = gemini_key()
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set. Get a free key at https://aistudio.google.com/apikey")
        self.model = model
        self.client = genai.Client(api_key=key)
        self.config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=[types.Tool(function_declarations=DECLARATIONS)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        self.chat = self.client.chats.create(model=model, config=self.config)

    @staticmethod
    def _text_of(response) -> str:
        try:
            return (response.text or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _to_reply(self, response) -> Reply:
        calls = [
            ToolCall(id=c.id or f"call_{i}", name=c.name, args=dict(c.args or {}))
            for i, c in enumerate(response.function_calls or [])
        ]
        return Reply(text=self._text_of(response), calls=calls)

    def send_user(self, text: str) -> Reply:
        return self._to_reply(self.chat.send_message(text))

    def send_tool_results(self, results: list[tuple[str, str, str]]) -> Reply:
        parts = [
            types.Part.from_function_response(name=name, response={"result": result}, id=call_id)
            for call_id, name, result in results
        ]
        return self._to_reply(self.chat.send_message(parts))


class OllamaBackend:
    """Local model through Ollama's /api/chat (OpenAI-style tools). No internet needed."""

    name = "ollama"

    def __init__(self, model: str = MODEL_OLLAMA, system_prompt: str = SYSTEM_PROMPT):
        self.model = model
        self.messages: list[dict] = [{"role": "system", "content": system_prompt}]

    def _call(self) -> Reply:
        payload = {
            "model": self.model,
            "messages": self.messages,
            "tools": OLLAMA_TOOLS,
            "stream": False,
        }
        try:
            resp = requests.post(f"{OLLAMA_HOST}/api/chat", json=payload, timeout=600)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"cannot reach Ollama at {OLLAMA_HOST}: {exc}") from exc
        if resp.status_code != 200:
            raise RuntimeError(f"Ollama error {resp.status_code}: {resp.text[:500]}")
        message = resp.json().get("message", {})
        self.messages.append(message)

        calls = []
        for i, tc in enumerate(message.get("tool_calls") or []):
            fn = tc.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            calls.append(ToolCall(id=tc.get("id") or f"call_{i}", name=fn.get("name", ""), args=dict(args)))
        return Reply(text=(message.get("content") or "").strip(), calls=calls)

    def send_user(self, text: str) -> Reply:
        self.messages.append({"role": "user", "content": text})
        return self._call()

    def send_tool_results(self, results: list[tuple[str, str, str]]) -> Reply:
        for call_id, name, result in results:
            self.messages.append(
                {"role": "tool", "tool_name": name, "tool_call_id": call_id, "content": result}
            )
        return self._call()


def make_backend(provider: str | None = None, model: str | None = None):
    chosen, default_model = resolve_provider(provider)
    model = model or default_model
    if chosen == "ollama":
        return OllamaBackend(model)
    return GeminiBackend(model)


# --------------------------------------------------------------------------- #
# the agent
# --------------------------------------------------------------------------- #
class Agent:
    """One conversation plus the local tool loop, on top of a backend."""

    def __init__(self, backend=None, provider: str | None = None, model: str | None = None):
        self.backend = backend or make_backend(provider=provider, model=model)
        self.provider = getattr(self.backend, "name", "unknown")
        self.model = getattr(self.backend, "model", "unknown")

    def send(self, message: str, on_tool=None) -> tuple[str, list[dict]]:
        """Send one user message, run the tool loop to completion, return (reply, trace)."""
        trace: list[dict] = []
        reply = self.backend.send_user(message)
        for _ in range(MAX_STEPS):
            if not reply.calls:
                return reply.text, trace
            results: list[tuple[str, str, str]] = []
            for call in reply.calls:
                result = execute_tool(call.name, call.args)
                entry = {"tool": call.name, "args": call.args, "result": result}
                trace.append(entry)
                if on_tool is not None:
                    on_tool(entry)
                results.append((call.id, call.name, result))
            reply = self.backend.send_tool_results(results)
        return (
            "Stopped: the agent reached the step limit "
            f"({MAX_STEPS} tool rounds) before finishing. Raise AGENT_MAX_STEPS or narrow the task.",
            trace,
        )


# --------------------------------------------------------------------------- #
# command line
# --------------------------------------------------------------------------- #
def main(argv: list[str]) -> int:
    args = argv[1:]
    if not args or args[0] in {"-h", "--help"}:
        print(__doc__)
        return 0
    if args[0] == "--version":
        print(f"gemini-agent {VERSION}")
        return 0
    try:
        agent = Agent()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"[{agent.provider}:{agent.model}]", file=sys.stderr)

    def show(entry: dict) -> None:
        preview = json.dumps(entry["args"], ensure_ascii=False)[:300]
        print(f"[tool] {entry['tool']} {preview}", file=sys.stderr)

    reply, _trace = agent.send(" ".join(args), on_tool=show)
    print(reply)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
