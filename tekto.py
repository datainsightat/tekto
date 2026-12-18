#!/usr/bin/env python3
"""tekto (from Greek τέκτων, "builder, craftsman"): a local coding agent in the terminal (in the spirit of Claude Code / Codex), by Phantazómetha Studios.

Talks to any OpenAI-compatible server with tool calling (Strata or llama.cpp from run.sh) and gives the model
tools to read, search, edit and run things in your project, asking you before anything changes.

  tekto                         interactive session in the current folder
  tekto "fix the failing test"  start with a prompt
  tekto -p "summarize README"   print mode: answer once, no questions asked (writes/commands denied unless --yolo)
  tekto -c                      continue the last session of this folder
  tekto --logo                  show the logo
  tekto --server stop|status|logs   control the model server (tekto starts it when needed and stops it on exit)
  tekto --keep-server        leave the server running after exit (faster next start)

Python standard library only. Type /help inside.
"""
from __future__ import annotations

import argparse
import atexit
import difflib
import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

try:
    import readline
except ImportError:  # pragma: no cover
    readline = None

VERSION = "1.0"
APP = "tekto"
DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / APP
HOME_DIR = Path(__file__).resolve().parent          # the qwen4-strata folder (tekto.py, run.sh, config.env)
RUN_SH = HOME_DIR / "run.sh"
SERVER_LOG = HOME_DIR / ".state" / "server.log"
CLIENTS = HOME_DIR / ".state" / "clients"            # one file per running tekto that uses the local server
STARTED_MARK = HOME_DIR / ".state" / "started-by-tekto"
KEEP_SERVER = False


def config_value(key: str, default: str) -> str:
    """A KEY=value from config.env (the file run.sh uses), so tekto talks to the server run.sh starts."""
    try:
        for line in (HOME_DIR / "config.env").read_text().splitlines():
            m = re.match(rf"\s*{key}=([^\s#]+)", line)
            if m:
                return m.group(1).strip("\"'")
    except OSError:
        pass
    return default


DEFAULT_URL = f"http://{config_value('HOST', '127.0.0.1')}:{config_value('PORT', '8080')}"
CONF = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP

# ════════════════════════════════════════════════════════════════════════ terminal styling
COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
TRUECOLOR = COLOR and os.environ.get("COLORTERM", "") in ("truecolor", "24bit")


def sgr(code: str) -> str:
    return f"\033[{code}m" if COLOR else ""


def rgb(r: int, g: int, b: int) -> str:
    if not COLOR:
        return ""
    if TRUECOLOR:
        return f"\033[38;2;{r};{g};{b}m"
    return f"\033[38;5;{16 + 36 * round(r / 255 * 5) + 6 * round(g / 255 * 5) + round(b / 255 * 5)}m"


R, B, D, I = sgr("0"), sgr("1"), sgr("2"), sgr("3")
ACC = rgb(167, 139, 250)     # violet: the agent
CYA = rgb(103, 232, 249)     # cyan: code
GRN, RED, YEL = rgb(134, 239, 172), rgb(252, 165, 165), rgb(253, 224, 71)
GRY = rgb(140, 140, 150)

# ════════════════════════════════════════════════════════════════════════ the logo
# tekto (τέκτων, "builder"): a pixel ant. Ants build cities; tekto builds your code.
ANT_PX = """
#.........
.#........
.###......
#####.###.
###.######
...##.###.
..#..#.#..
..#..#..#.
""".strip().splitlines()
ANT_INK, ANT_PAPER = (44, 29, 22), (243, 239, 230)        # the colours of the original: dark brown on cream
PIXEL_FONT = {"T": ["#####", "..#..", "..#..", "..#..", "..#.."], "E": ["#####", "#....", "####.", "#....", "#####"],
              "K": ["#...#", "#..#.", "###..", "#..#.", "#...#"], "O": [".###.", "#...#", "#...#", "#...#", ".###."]}

TAGLINES = [
    "I build things. Sometimes on purpose.",
    "Measure twice, rm -rf never.",
    "35 billion parameters. 3 billion awake.",
    "Runs locally. Judges your code globally.",
    "It compiles! …wait, that was the wrong file.",
    "Hard hat on. Tests first. Coffee second.",
    "Your GPU called. It sounded nervous.",
    "No cloud was harmed in the making of this diff.",
    "I carry 50x my own weight in tech debt.",
    "Works on my machine. I AM your machine.",
    "Six legs, zero bugs. Okay, some bugs.",
    "Small model energy. Colony-sized output.",
    "Have you tried turning the context window off and on?",
]


def bg(r: int, g: int, b: int) -> str:
    if not COLOR:
        return ""
    if TRUECOLOR:
        return f"\033[48;2;{r};{g};{b}m"
    return f"\033[48;5;{16 + 36 * round(r / 255 * 5) + 6 * round(g / 255 * 5) + round(b / 255 * 5)}m"


def halfblocks(grid: list[str], colour) -> list[str]:
    """Pixel rows -> terminal lines. `colour(x, y, ch)` gives (r, g, b) for a pixel, None for a transparent one."""
    h, wd = len(grid), max(len(r) for r in grid)
    px = lambda x, y: colour(x, y, grid[y][x]) if y < h and x < len(grid[y]) else None
    lines = []
    for y in range(0, h, 2):
        out = []
        for x in range(wd):
            top, bot = px(x, y), px(x, y + 1)
            if top is None and bot is None:
                out.append(" ")
            elif not COLOR:
                out.append("█" if top and bot else "▀" if top else "▄")
            elif top and bot:
                out.append(rgb(*top) + bg(*bot) + "▀" + R)
            elif top:
                out.append(rgb(*top) + "▀" + R)
            else:
                out.append(rgb(*bot) + "▄" + R)
        lines.append("".join(out).rstrip())
    return lines


def wordmark(scale: int = 1) -> list[str]:
    rows = ["..".join(PIXEL_FONT[c][r] for c in "TEKTO") for r in range(5)]
    rows = ["".join(ch * scale for ch in r) for r in rows for _ in range(scale)]
    wd = len(rows[0])
    grad = lambda x, y, ch: (int(196 - 120 * x / wd), int(150 + 80 * x / wd), 250) if ch == "#" else None
    return halfblocks(rows, grad)


def ant() -> list[str]:
    """The ant on a cream tile, one pixel = two characters (square on a normal terminal font)."""
    if not COLOR:
        return [r.replace("#", "██").replace(".", "  ").rstrip() for r in ANT_PX]
    paper, ink = bg(*ANT_PAPER), rgb(*ANT_INK)
    wd = len(ANT_PX[0]) + 2
    blank = paper + "  " * wd + R
    rows = [blank]
    for r in ANT_PX:
        rows.append(paper + "  " + "".join(ink + "██" + R + paper if c == "#" else "  " for c in r) + "  " + R)
    rows.append(blank)
    return rows


def logo(subtitle: str = "", tagline: str | None = None) -> str:
    import random
    tag = tagline if tagline is not None else random.choice(TAGLINES)
    art = ant()
    bw = 2 * (len(ANT_PX[0]) + 2) + 4
    sub = subtitle or "local coding agent · Phantazómetha Studios"
    tag_line, sub_line = f"{I}{GRY}“{tag}”{R}", f"{D}{GRY}{sub}{R}"
    width = cols()
    for scale in (2, 1):
        word = wordmark(scale)
        need = bw + 2 + max(len(re.sub(r"\033\[[0-9;]*m", "", word[0])), len(tag) + 2, len(sub))
        if width >= need + 2:
            right = [""] + word + ["", tag_line, sub_line]
            right = right[: len(art)] if len(right) > len(art) else right
            top = max(0, (len(art) - len(right)) // 2)
            right = [""] * top + right
            rows = []
            for k in range(max(len(art), len(right))):
                l = art[k] if k < len(art) else ""
                vis = len(re.sub(r"\033\[[0-9;]*m", "", l))
                rows.append("  " + l + " " * (bw - vis) + (right[k] if k < len(right) else ""))
            return "\n".join(rows)
    return "\n".join(["  " + l for l in art] + [""] + ["  " + l for l in wordmark(1)] + ["", "  " + tag_line, "  " + sub_line])


# ════════════════════════════════════════════════════════════════════════ output helpers
OUT_LOCK = threading.Lock()


def w(s: str = ""):
    with OUT_LOCK:
        sys.stdout.write(s)
        sys.stdout.flush()


def cols() -> int:
    return shutil.get_terminal_size((100, 30)).columns


def short(s: str, n: int = 80) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def cut(s: str, n: int) -> str:
    """Shorten one line for display, keeping its indentation."""
    s = s.expandtabs(4).rstrip("\n")
    return s if len(s) <= n else s[: n - 1] + "…"


def human(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


class Spinner:
    """`✻ Thinking… 12s · 340 chars` while the model has not produced visible text."""
    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, label="Thinking"):
        self.label, self.extra, self._stop = label, "", threading.Event()
        self._t = None
        self.t0 = time.time()

    def start(self):
        if not sys.stdout.isatty():
            return self
        self._stop.clear()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        return self

    def _run(self):
        i = 0
        while not self._stop.wait(0.1):
            el = int(time.time() - self.t0)
            w(f"\r\033[K{ACC}{self.FRAMES[i % 10]} {self.label}…{R} {GRY}{el}s{self.extra} · ctrl-c to stop{R}")
            i += 1

    def stop(self):
        if self._t:
            self._stop.set()
            self._t.join()
            self._t = None
            w("\r\033[K")


class Markdown:
    """Streaming, line-aware light Markdown: headings, fences, code, `inline`, **bold**, bullets."""

    def __init__(self):
        self.in_code = False
        self.head = ""          # start of the current line, until its style is known
        self.styled = False     # style of the current line decided
        self.line_style = ""
        self.tick = False       # inside `inline code`
        self.bold = False
        self.star = False       # one '*' held back
        self.fence_line = False

    def _decide(self) -> str:
        s = self.head.lstrip()
        if s.startswith("```"):
            self.fence_line = True
            self.line_style = GRY
        elif self.in_code:
            self.line_style = CYA
        elif s.startswith("#"):
            self.line_style = B + ACC
            self.head = s.lstrip("#").lstrip()
        elif s[:2] in ("- ", "* "):
            ind = len(self.head) - len(s)
            self.head = " " * ind + ACC + "•" + R + " " + s[2:]
            self.line_style = ""
        else:
            self.line_style = ""
        self.styled = True
        return self.line_style + self._inline(self.head) if not (self.in_code or self.fence_line) else self.line_style + self.head

    def _inline(self, text: str) -> str:
        out = []
        for ch in text:
            if self.star:
                self.star = False
                if ch == "*":
                    self.bold = not self.bold
                    out.append(B if self.bold else R + self.line_style)
                    continue
                out.append("*")
            if ch == "*":
                self.star = True
            elif ch == "`":
                self.tick = not self.tick
                out.append(CYA if self.tick else R + self.line_style + (B if self.bold else ""))
            else:
                out.append(ch)
        return "".join(out)

    def feed(self, text: str) -> str:
        out = []
        for ch in text:
            if ch == "\n":
                if not self.styled:
                    out.append(self._decide())
                if self.star:
                    out.append("*")
                out.append(R + "\n")
                if self.fence_line:
                    self.in_code = not self.in_code
                self.head, self.styled, self.fence_line = "", False, False
                self.tick = self.bold = self.star = False
            elif not self.styled:
                self.head += ch
                if len(self.head.lstrip()) >= 3:
                    out.append(self._decide())
            elif self.in_code or self.fence_line:
                out.append(ch)
            else:
                out.append(self._inline(ch))
        return "".join(out)

    def flush(self) -> str:
        s = ""
        if not self.styled and self.head:
            s = self._decide()
        self.head, self.styled = "", False
        return s + R


# ════════════════════════════════════════════════════════════════════════ server client
class Server:
    def __init__(self, url: str, api_key: str | None):
        self.url = url.rstrip("/").removesuffix("/v1")
        self.h = {"Content-Type": "application/json"}
        if api_key:
            self.h["Authorization"] = f"Bearer {api_key}"
        self.model, self.backend, self.n_ctx = "local", "unknown", 0

    def get(self, path):
        with urllib.request.urlopen(urllib.request.Request(self.url + path, headers=self.h), timeout=10) as r:
            return json.load(r)

    def up(self) -> bool:
        try:
            m = self.get("/v1/models").get("data") or []
            self.model = m[0]["id"] if m else self.model
            return True
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def is_local(self) -> bool:
        return re.match(r"https?://(127\.0\.0\.1|localhost|\[::1\])(:|/|$)", self.url) is not None

    def probe(self, autostart: bool = True):
        if not self.up():
            if not (autostart and self.is_local() and RUN_SH.is_file()):
                sys.exit(f"{RED}Cannot reach the model server at {self.url}{R}." +
                         ("" if self.is_local() else " (tekto only starts a local server)"))
            start_server()
            if not self.up():
                sys.exit(f"{RED}The model server started but does not answer at {self.url}{R} (log: {SERVER_LOG})")
        try:
            p = self.get("/props")
            self.backend = "llama.cpp"
            self.n_ctx = (p.get("default_generation_settings") or {}).get("n_ctx") or 0
        except (urllib.error.URLError, OSError, ValueError):
            self.backend = "strata"
        self.n_ctx = self.n_ctx or int(os.environ.get("TEKTO_CTX", os.environ.get("CTX", "32768")))

    def stream(self, body):
        req = urllib.request.Request(self.url + "/v1/chat/completions", json.dumps(body).encode(), self.h, method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=3600)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"server said {e.code}: {e.read().decode(errors='replace')[:600]}") from None
        with resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        yield json.loads(data)
                    except json.JSONDecodeError:
                        pass


def start_server():
    """Run run.sh (Strata, falling back to llama.cpp) and show its progress; exits when it cannot start."""
    w(f"{ACC}⏺{R} {B}Starting the model server{R} {GRY}(first start can take several minutes){R}\n")
    sp = Spinner("Loading the model").start()
    proc = subprocess.Popen([str(RUN_SH)], cwd=HOME_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, errors="replace")
    lines: list[str] = []

    def reader():
        for line in proc.stdout:
            lines.append(re.sub(r"\033\[[0-9;]*m", "", line.rstrip()))

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:
        while proc.poll() is None:
            last = ""
            try:                                   # the server's own log says what it is doing right now
                tail = SERVER_LOG.read_bytes()[-2000:].decode(errors="replace").strip().splitlines()
                last = re.sub(r"\033\[[0-9;]*m|\r", "", tail[-1]) if tail else ""
            except OSError:
                pass
            sp.extra = f" · {short(last, max(20, cols() - 60))}" if last else ""
            time.sleep(0.5)
    except KeyboardInterrupt:
        sp.stop()
        proc.terminate()
        subprocess.run([str(RUN_SH), "stop"], cwd=HOME_DIR, capture_output=True)
        sys.exit(f"\n{YEL}server start cancelled{R}")
    t.join(timeout=2)
    sp.stop()
    if proc.returncode == 0:
        STARTED_MARK.parent.mkdir(parents=True, exist_ok=True)
        STARTED_MARK.touch()                      # this server is tekto's: the last tekto to exit stops it
    for l in lines:
        if l.startswith("==>") or l.startswith("!!"):
            w(f"  {GRY}⎿  {l[4:]}{R}\n")
    if proc.returncode != 0:
        tail = "\n".join(lines[-15:])
        sys.exit(f"{RED}The model server could not start.{R}\n{tail}\nFull log: {SERVER_LOG}")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def register_client():
    """Count this tekto as a user of the local server; on exit the last one stops a server tekto started."""
    CLIENTS.mkdir(parents=True, exist_ok=True)
    (CLIENTS / str(os.getpid())).touch()
    atexit.register(release_client)
    for sig in (signal.SIGTERM, signal.SIGHUP):          # closing the terminal or `kill` still runs the exit hook
        signal.signal(sig, lambda *_: sys.exit(0))


def release_client():
    (CLIENTS / str(os.getpid())).unlink(missing_ok=True)
    others = []
    for f in CLIENTS.glob("*"):
        if f.name.isdigit() and _alive(int(f.name)):
            others.append(f.name)
        else:
            f.unlink(missing_ok=True)                    # left behind by a tekto that crashed
    if others or KEEP_SERVER or not STARTED_MARK.exists():
        return                                          # another tekto still uses it, or you started it yourself
    w(f"{GRY}⏺ Stopping the model server…{R}\n")
    subprocess.run([str(RUN_SH), "stop"], cwd=HOME_DIR, capture_output=True, timeout=60)
    STARTED_MARK.unlink(missing_ok=True)


def server_command(action: str) -> int:
    """tekto --server start|stop|status|logs: the same as run.sh."""
    if action == "start":
        srv = Server(DEFAULT_URL, None)
        if srv.up():
            print(f"already running at {DEFAULT_URL}")
        else:
            start_server()
            print(f"running at {DEFAULT_URL}")
        return 0
    if action == "stop":
        STARTED_MARK.unlink(missing_ok=True)
    return subprocess.call([str(RUN_SH), action], cwd=HOME_DIR)


# ════════════════════════════════════════════════════════════════════════ tools
TOOL_SPECS = [
    ("read_file", "Read a text file. Returns numbered lines (cat -n). Use offset/limit for big files. "
                  "Always read a file before editing it.",
     {"path": ("string", "file path, relative to the working folder or absolute"),
      "offset": ("integer", "first line, 1-based (optional)"), "limit": ("integer", "number of lines (optional, default 2000)")},
     ["path"]),
    ("edit_file", "Replace an exact string in a file. old_string must match the file exactly (whitespace included, "
                  "no line-number prefixes) and be unique, unless replace_all is true. Prefer this over write_file for "
                  "existing files.",
     {"path": ("string", "file path"), "old_string": ("string", "exact text to replace"),
      "new_string": ("string", "replacement text"), "replace_all": ("boolean", "replace every occurrence")},
     ["path", "old_string", "new_string"]),
    ("write_file", "Create a file or overwrite it completely. For an existing file, read it first.",
     {"path": ("string", "file path"), "content": ("string", "the full file content")}, ["path", "content"]),
    ("bash", "Run a shell command (bash) in the working folder and return its output and exit code. The working "
             "folder persists between calls (cd works). Avoid interactive commands; use non-interactive flags.",
     {"command": ("string", "the command"), "timeout": ("integer", "seconds, default 120, max 600")}, ["command"]),
    ("grep", "Search file contents with a regular expression (ripgrep; respects .gitignore).",
     {"pattern": ("string", "regex"), "path": ("string", "folder or file (default .)"),
      "glob": ("string", "only files matching this glob, e.g. *.py"),
      "ignore_case": ("boolean", "case-insensitive"),
      "mode": ("string", "files (default: matching file paths), content (matching lines), count"),
      "context": ("integer", "lines of context around matches in content mode")},
     ["pattern"]),
    ("glob", "Find files by name pattern, newest first, e.g. **/*.ts or src/**/test_*.py.",
     {"pattern": ("string", "glob pattern"), "path": ("string", "folder to search (default .)")}, ["pattern"]),
    ("todo_write", "Keep a short task list for multi-step work and show it to the user. Send the whole list each "
                   "time; exactly one item in_progress while working.",
     {"todos": ("array", "items {content: string, status: pending|in_progress|completed}")}, ["todos"]),
]


def tool_schema():
    out = []
    for name, desc, props, req in TOOL_SPECS:
        p = {}
        for k, (t, d) in props.items():
            p[k] = {"type": t, "description": d}
            if t == "array":
                p[k]["items"] = {"type": "object", "properties": {
                    "content": {"type": "string"}, "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}},
                    "required": ["content", "status"]}
        out.append({"type": "function", "function": {"name": name, "description": desc,
                                                     "parameters": {"type": "object", "properties": p, "required": req}}})
    return out


SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", "dist", "build",
             ".next", "target", ".cache"}
SAFE_CMDS = {"ls", "cat", "head", "tail", "wc", "pwd", "echo", "rg", "grep", "tree", "file", "stat", "which", "du",
             "df", "sort", "uniq", "cut", "diff", "realpath", "basename", "dirname", "date", "whoami", "uname", "env",
             "printenv", "find", "less", "nl", "column", "jq", "true"}
SAFE_GIT = {"status", "diff", "log", "show", "branch", "remote", "rev-parse", "ls-files", "blame", "describe", "tag"}
MAX_TOOL_OUT = 24_000


def clip(text: str, limit: int = MAX_TOOL_OUT) -> str:
    if len(text) <= limit:
        return text
    head, tail = text[: limit * 2 // 3], text[-limit // 3:]
    return f"{head}\n\n… [{len(text) - len(head) - len(tail)} characters cut] …\n\n{tail}"


def is_safe_command(cmd: str) -> bool:
    """Read-only commands that never need a question: a pipeline of SAFE_CMDS, no redirects, no substitutions."""
    if re.search(r"[;&><`]|\$\(|\|\|", cmd) or "\n" in cmd:
        return False
    for seg in cmd.split("|"):
        words = seg.split()
        if not words:
            return False
        if words[0] == "git":
            if len(words) < 2 or words[1] not in SAFE_GIT:
                return False
            # branch / tag / remote also create, rename and delete: only their listing forms are read-only
            if words[1] in ("branch", "tag", "remote") and any(
                    w not in ("-a", "-r", "-v", "-vv", "-l", "--list", "--all", "--remotes", "--show-current",
                              "--verbose", "--merged", "--no-merged", "--contains", "show") for w in words[2:]):
                return False
            if any(w.startswith(("--output", "-o")) for w in words[2:]):     # git diff/log/show --output=FILE writes
                return False
        elif words[0] not in SAFE_CMDS:
            return False
        if words[0] == "find" and any(x in words for x in ("-exec", "-execdir", "-delete", "-ok", "-fprint")):
            return False
        if words[0] == "env" and len(words) > 1:      # env VAR=x cmd runs cmd
            return False
        if words[0] in ("sort", "tree") and any(w == "-o" or w.startswith("--output") for w in words[1:]):
            return False                               # sort -o FILE / tree -o FILE write a file
        if words[0] == "find" and any(w.startswith("-fprint") or w == "-fls" for w in words[1:]):
            return False
    return True


class Tools:
    def __init__(self, agent: "Agent"):
        self.a = agent
        self.cwd = Path.cwd()
        self.read_files: dict[str, float] = {}     # path -> mtime when read (edit needs a fresh read)
        self.todos: list[dict] = []

    def path(self, p: str) -> Path:
        q = Path(os.path.expanduser(p))
        return (q if q.is_absolute() else self.cwd / q).resolve()

    def rel(self, p: Path) -> str:
        try:
            return str(p.relative_to(self.cwd)) or "."
        except ValueError:
            return str(p)

    # ---------- read
    def read_file(self, path, offset=None, limit=None):
        p = self.path(path)
        if not p.exists():
            return f"Error: {path} does not exist."
        if p.is_dir():
            return f"Error: {path} is a folder. Use glob or bash ls."
        data = p.read_bytes()
        if b"\0" in data[:8000]:
            return f"Error: {path} is a binary file ({len(data)} bytes)."
        lines = data.decode("utf-8", "replace").splitlines()
        start = max(1, int(offset or 1))
        n = int(limit or 2000)
        chunk = lines[start - 1: start - 1 + n]
        self.read_files[str(p)] = p.stat().st_mtime
        body = "\n".join(f"{i:>6}\t{l[:2000]}" for i, l in enumerate(chunk, start))
        more = len(lines) - (start - 1 + len(chunk))
        self.a.ui_result(f"Read {len(chunk)} lines" + (f" ({more} more)" if more > 0 else ""))
        return (body or "(empty file)") + (f"\n… {more} more lines (use offset)" if more > 0 else "")

    # ---------- edit / write
    def _fresh(self, p: Path) -> str | None:
        if str(p) not in self.read_files:
            return f"Error: read {self.rel(p)} with read_file before changing it."
        if p.stat().st_mtime > self.read_files[str(p)] + 1e-6:
            return f"Error: {self.rel(p)} changed since you read it. Read it again."
        return None

    def edit_file(self, path, old_string, new_string, replace_all=False):
        p = self.path(path)
        if not p.exists():
            return f"Error: {path} does not exist. Use write_file to create it."
        if (e := self._fresh(p)):
            return e
        text = p.read_text(errors="replace")
        n = text.count(old_string)
        if old_string == new_string:
            return "Error: old_string and new_string are the same."
        if n == 0:
            hint = ""
            close = difflib.get_close_matches(old_string.strip().splitlines()[0] if old_string.strip() else "",
                                              text.splitlines(), 1, 0.6)
            if close:
                hint = f" The closest line in the file is: {close[0]!r}"
            return f"Error: old_string not found in {path}. Match the file exactly (no line numbers).{hint}"
        if n > 1 and not replace_all:
            return f"Error: old_string occurs {n} times in {path}. Add surrounding lines to make it unique, or set replace_all."
        new = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
        return self._change(p, text, new, "Update")

    def write_file(self, path, content):
        p = self.path(path)
        old = None
        if p.exists():
            if p.is_dir():
                return f"Error: {path} is a folder."
            if (e := self._fresh(p)):
                return e
            old = p.read_text(errors="replace")
        return self._change(p, old, content, "Write" if old is None else "Overwrite")

    def _change(self, p: Path, old: str | None, new: str, verb: str) -> str:
        diff = show_diff(self.rel(p), old, new)
        w(diff)
        ok, note = self.a.permit("edit", f"{verb} {self.rel(p)}")
        if not ok:
            return note
        self.a.checkpoint(p, old)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(new)
        self.read_files[str(p)] = p.stat().st_mtime
        added = sum(1 for l in difflib.ndiff((old or "").splitlines(), new.splitlines()) if l.startswith("+ "))
        removed = sum(1 for l in difflib.ndiff((old or "").splitlines(), new.splitlines()) if l.startswith("- "))
        self.a.ui_result(f"{GRN}+{added}{R}{GRY} {RED}-{removed}{R}{GRY} lines")
        return f"{verb} done: {self.rel(p)} ({len(new.splitlines())} lines). {note}".strip()

    # ---------- shell
    def bash(self, command, timeout=120):
        timeout = max(1, min(int(timeout or 120), 600))
        if not is_safe_command(command):
            ok, note = self.a.permit("bash", command)
            if not ok:
                return note
        marker = "__TEKTO_CWD__"
        script = f"{command}\n__tekto_rc=$?\nprintf '\\n{marker}%s' \"$PWD\"\nexit $__tekto_rc"
        t0 = time.time()
        proc = subprocess.Popen(["bash", "-c", script], cwd=self.cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True, text=True, errors="replace")
        sp = Spinner("Running").start()
        try:
            out, _ = proc.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, _ = proc.communicate()
            timed_out = True
        except KeyboardInterrupt:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            sp.stop()
            raise
        finally:
            sp.stop()
        if marker in out:
            out, _, newcwd = out.rpartition(marker)
            out = out.removesuffix("\n")
            if newcwd.strip() and Path(newcwd.strip()).is_dir():
                self.cwd = Path(newcwd.strip())
        rc = proc.returncode
        lines = out.splitlines()
        preview = "\n".join(f"     {GRY}{cut(l, cols() - 8)}{R}" for l in lines[:5])
        w((preview + "\n") if preview else "")
        tail = f"… +{len(lines) - 5} lines · " if len(lines) > 5 else ""
        status = f"{RED}timed out after {timeout}s{R}{GRY}" if timed_out else (f"exit {rc}" if rc else "ok")
        self.a.ui_result(f"{tail}{status} · {time.time() - t0:.1f}s")
        res = clip(out) or "(no output)"
        if timed_out:
            res += f"\n[timed out after {timeout}s and was killed]"
        return f"{res}\n[exit code {rc}]"

    # ---------- search
    def grep(self, pattern, path=".", glob=None, ignore_case=False, mode="files", context=0):
        p = self.path(path or ".")
        rg = shutil.which("rg")
        mode = mode or "files"
        if rg:
            cmd = [rg, "--color=never", "--max-columns=400"]
            if ignore_case:
                cmd.append("-i")
            if glob:
                cmd += ["--glob", glob]
            if mode == "files":
                cmd.append("-l")
            elif mode == "count":
                cmd.append("-c")
            else:
                cmd += ["-n"] + (["-C", str(int(context))] if context else [])
            cmd += ["-e", pattern, str(p)]
            r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=60)
            out = r.stdout
        else:
            rx = re.compile(pattern, re.I if ignore_case else 0)
            hits = []
            for f in walk(p):
                if glob and not fnmatch.fnmatch(f.name, glob):
                    continue
                try:
                    for i, l in enumerate(f.read_text(errors="ignore").splitlines(), 1):
                        if rx.search(l):
                            hits.append(str(f) if mode == "files" else f"{f}:{i}:{l}")
                            if mode == "files":
                                break
                except OSError:
                    pass
            out = "\n".join(hits)
        lines = [self.rel(Path(l)) if mode == "files" else l.replace(str(self.cwd) + "/", "") for l in out.splitlines()]
        self.a.ui_result(f"{len(lines)} {'files' if mode == 'files' else 'lines'}")
        if len(lines) > 300:
            lines = lines[:300] + [f"… {len(lines) - 300} more (narrow the search)"]
        return "\n".join(lines) or "No matches."

    def glob(self, pattern, path="."):
        base = self.path(path or ".")
        found = []
        for f in base.glob(pattern):
            if any(part in SKIP_DIRS for part in f.relative_to(base).parts):
                continue
            if f.is_file():
                found.append(f)
            if len(found) > 2000:
                break
        found.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        self.a.ui_result(f"{len(found)} files")
        out = [self.rel(f) for f in found[:200]]
        if len(found) > 200:
            out.append(f"… {len(found) - 200} more")
        return "\n".join(out) or "No files found."

    def todo_write(self, todos):
        self.todos = [t for t in todos if isinstance(t, dict)]
        w(render_todos(self.todos))
        return "Todo list updated."


def walk(p: Path):
    if p.is_file():
        yield p
        return
    for root, dirs, files in os.walk(p):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            yield Path(root) / f


def show_diff(name: str, old: str | None, new: str, max_lines: int = 60) -> str:
    if old is None:
        lines = new.splitlines()
        body = [f"     {GRN}{i:>4} + {cut(l, cols() - 14)}{R}" for i, l in enumerate(lines[:max_lines], 1)]
        if len(lines) > max_lines:
            body.append(f"     {GRY}… +{len(lines) - max_lines} lines{R}")
        return "\n".join(body) + "\n"
    out = []
    for l in list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=2))[2:]:
        if l.startswith("@@"):
            out.append(f"     {GRY}{l}{R}")
        elif l.startswith("+"):
            out.append(f"     {GRN}+ {cut(l[1:], cols() - 10)}{R}")
        elif l.startswith("-"):
            out.append(f"     {RED}- {cut(l[1:], cols() - 10)}{R}")
        else:
            out.append(f"     {GRY}  {cut(l[1:], cols() - 10)}{R}")
    if len(out) > max_lines:
        out = out[:max_lines] + [f"     {GRY}… {len(out) - max_lines} more diff lines{R}"]
    return "\n".join(out) + "\n"


def render_todos(todos) -> str:
    rows = []
    for t in todos:
        st, c = t.get("status", "pending"), t.get("content", "")
        if st == "completed":
            rows.append(f"     {GRN}☑{R} {GRY}{sgr('9')}{c}{R}")
        elif st == "in_progress":
            rows.append(f"     {YEL}◐{R} {B}{c}{R}")
        else:
            rows.append(f"     {GRY}☐{R} {c}")
    return "\n".join(rows) + "\n"


# ════════════════════════════════════════════════════════════════════════ the agent
SYSTEM = """You are tekto, a coding agent by Phantazómetha Studios, running locally in the user's terminal. You help \
with software engineering: fixing bugs, adding features, refactoring, explaining code, running and debugging things.

# How to work
- Look before you act: use glob, grep and read_file to understand the code before changing it. Never guess file \
contents or APIs; check them.
- Read a file before you edit it. Prefer edit_file (small exact replacements) over rewriting whole files.
- Follow the project's existing style, libraries and conventions. Don't add dependencies without need.
- After changing code, verify it: run the tests, the build, a linter or the program itself with bash, and fix what \
fails. Don't claim something works if you didn't check it.
- For a task of 3 or more steps, keep a todo list with todo_write and update it as you go.
- Do what was asked; no extra features or unrequested refactors. Ask the user when a decision is genuinely theirs.
- Destructive or outward-facing actions (deleting data, git push, force flags, installing system packages) need a \
clear reason; prefer the reversible way.
- If a tool call fails, read the error and adjust; don't repeat the same failing call.

# How to talk
- Be concise and direct. Your output is shown in a terminal; use short Markdown (lists, `code`, fenced blocks).
- No preamble like "Great question" and no long recaps. When you finish a task, say in 1-3 sentences what changed \
and how you verified it.
- Reference code as path:line.

# Environment
{env}
{project}"""


def git_info(cwd: Path) -> str:
    try:
        br = subprocess.run(["git", "branch", "--show-current"], cwd=cwd, capture_output=True, text=True, timeout=3)
        if br.returncode:
            return "not a git repository"
        st = subprocess.run(["git", "status", "--short"], cwd=cwd, capture_output=True, text=True, timeout=5).stdout
        n = len(st.splitlines())
        return f"git branch {br.stdout.strip() or '(detached)'}, {n} changed file(s)"
    except (OSError, subprocess.SubprocessError):
        return "git not available"


def project_notes(cwd: Path) -> str:
    """AGENTS.md / CLAUDE.md / TEKTO.md from this folder up to the filesystem root, plus the user's global one."""
    found = []
    for d in [cwd, *cwd.parents]:
        for name in ("AGENTS.md", "TEKTO.md", "CLAUDE.md"):
            f = d / name
            if f.is_file():
                found.append((f, f.read_text(errors="replace")[:12000]))
        if (d / ".git").exists():
            break
    g = CONF / "AGENTS.md"
    if g.is_file():
        found.append((g, g.read_text(errors="replace")[:6000]))
    if not found:
        return ""
    return "\n# Project instructions (follow them)\n" + "\n\n".join(f"## {f}\n{t}" for f, t in reversed(found))


class Agent:
    MODES = ("ask", "accept-edits", "yolo")

    def __init__(self, srv: Server, mode="ask", think=True, effort="high", show_thinking=False, interactive=True):
        self.srv = srv
        self.mode = mode
        self.think, self.effort = think, effort if think else "off"
        self.show_thinking = show_thinking
        self.interactive = interactive
        self.tools = Tools(self)
        self.schema = tool_schema()
        self.messages: list[dict] = []
        self.allowed_cmds: set[str] = set()        # "always" answers: command prefixes
        self.checkpoints: list[dict] = []           # per user turn: {path: original text or None}
        self.prompt_tokens = 0
        self.last_speed = 0.0
        self.session_file = DATA / "sessions" / f"{datetime.now():%Y%m%d-%H%M%S}.json"
        self.pending_context: list[str] = []
        self.temperature_override: dict = {}
        self.denied = False

    # ---- sampling (Qwen's recommended values; presence penalty off for code)
    def sampling(self):
        s = dict(temperature=0.6, top_p=0.95, top_k=20, min_p=0.0, presence_penalty=0.0) if self.think else \
            dict(temperature=0.7, top_p=0.8, top_k=20, min_p=0.0, presence_penalty=0.0)
        s.update(self.temperature_override)
        return s

    def system_prompt(self):
        cwd = self.tools.cwd
        env = (f"- Working folder: {cwd}\n- {git_info(cwd)}\n- OS: {os.uname().sysname} {os.uname().release}, shell bash\n"
               f"- Date: {datetime.now():%Y-%m-%d}\n- Model: {self.srv.model}, context {self.srv.n_ctx} tokens")
        return SYSTEM.format(env=env, project=project_notes(cwd))

    def payload(self):
        # Qwen: keep reasoning only for the current turn (tool loop); drop it from earlier turns.
        last_user = max((i for i, m in enumerate(self.messages) if m["role"] == "user"), default=0)
        msgs = [{"role": "system", "content": self.system_prompt()}]
        for i, m in enumerate(self.messages):
            if "reasoning_content" in m and i < last_user:
                m = {k: v for k, v in m.items() if k != "reasoning_content"}
            msgs.append(m)
        used = self.prompt_tokens or estimate(msgs)
        body = {"model": self.srv.model, "messages": msgs, "tools": self.schema, "tool_choice": "auto",
                "stream": True, "stream_options": {"include_usage": True},
                "max_tokens": max(1024, min(16384, self.srv.n_ctx - used - 512)),
                "chat_template_kwargs": {"enable_thinking": self.think}, **self.sampling()}
        if self.think:
            body["reasoning_effort"] = self.effort
        elif self.srv.backend == "strata":
            body["reasoning_effort"] = "off"
        if self.srv.backend == "llama.cpp":
            body["cache_prompt"] = True
        return body

    # ---- UI bits used by tools
    def ui_call(self, name, args):
        label = {"read_file": "Read", "edit_file": "Update", "write_file": "Write", "bash": "Bash", "grep": "Search",
                 "glob": "Glob", "todo_write": "Todos"}.get(name, name)
        arg = {"read_file": args.get("path"), "edit_file": args.get("path"), "write_file": args.get("path"),
               "bash": args.get("command"), "grep": f"{args.get('pattern')}" + (f" in {args['path']}" if args.get("path") else ""),
               "glob": args.get("pattern"), "todo_write": ""}.get(name, json.dumps(args)[:80])
        w(f"\n{ACC}⏺{R} {B}{label}{R}" + (f"({short(arg, cols() - len(label) - 8)})" if arg else "") + "\n")

    def ui_result(self, text):
        w(f"  {GRY}⎿  {text}{R}\n")

    def permit(self, kind: str, what: str) -> tuple[bool, str]:
        if self.mode == "yolo" or (kind == "edit" and self.mode == "accept-edits"):
            return True, ""
        if kind == "bash" and any(what == c or what.startswith(c + " ") for c in self.allowed_cmds):
            return True, ""
        if not self.interactive:
            return False, "Denied: tekto runs in print mode without --yolo, so this action is not allowed. Say what you would do instead."
        first = what.split()[0] if what.split() else what
        always = f"always allow `{first}` commands" if kind == "bash" else "accept all edits this session"
        w(f"  {YEL}╭─ {'Run this command' if kind == 'bash' else what}?{R}\n")
        if kind == "bash":
            for l in what.splitlines()[:12]:
                w(f"  {YEL}│{R} {CYA}{l}{R}\n")
        w(f"  {YEL}╰─{R} {B}y{R} yes   {B}a{R} {always}   {B}n{R} no   {GRY}(or type what to do instead){R}\n")
        try:
            ans = input(f"  {YEL}›{R} ").strip()
        except (EOFError, KeyboardInterrupt):
            w("\n")
            raise KeyboardInterrupt
        if ans.lower() in ("y", "yes", ""):
            return True, ""
        if ans.lower() in ("a", "always"):
            if kind == "bash":
                self.allowed_cmds.add(first)
            else:
                self.mode = "accept-edits"
            return True, ""
        if ans.lower() in ("n", "no"):
            self.denied = True
            return False, "The user denied this action. Stop and wait for their instructions."
        return False, f"The user denied this action and said: {ans}"

    # ---- checkpoints for /undo
    def checkpoint(self, p: Path, old: str | None):
        if self.checkpoints and str(p) not in self.checkpoints[-1]:
            self.checkpoints[-1][str(p)] = old

    def undo(self):
        while self.checkpoints and not self.checkpoints[-1]:
            self.checkpoints.pop()
        if not self.checkpoints:
            w(f"{GRY}nothing to undo{R}\n")
            return
        cp = self.checkpoints.pop()
        for path, old in cp.items():
            p = Path(path)
            if old is None:
                p.unlink(missing_ok=True)
                w(f"  {RED}removed{R} {self.tools.rel(p)}\n")
            else:
                p.write_text(old)
                self.tools.read_files.pop(path, None)
                w(f"  {GRN}restored{R} {self.tools.rel(p)}\n")
        self.messages.append({"role": "user", "content": "[tekto: the user undid the file changes of the previous turn: "
                              + ", ".join(self.tools.rel(Path(p)) for p in cp) + ". Re-read files before editing them.]"})
        self.messages.append({"role": "assistant", "content": "Understood."})

    # ---- one model call
    def call_model(self) -> dict | None:
        body = self.payload()
        sp = Spinner("Thinking" if self.think else "Working").start()
        md = Markdown()
        text, reasoning, calls = [], [], {}
        usage, timings, finish = {}, {}, None
        t0 = time.time()
        t_first_text = None
        shown_reasoning = False
        started_text = False
        try:
            for ch in self.srv.stream(body):
                usage = ch.get("usage") or usage
                timings = ch.get("timings") or timings
                for c in ch.get("choices") or []:
                    finish = c.get("finish_reason") or finish
                    d = c.get("delta") or {}
                    r = d.get("reasoning_content") or d.get("reasoning") or ""
                    if r:
                        reasoning.append(r)
                        if self.show_thinking:
                            if not shown_reasoning:
                                sp.stop()
                                w(f"{GRY}{I}✻ ")
                                shown_reasoning = True
                            w(r)
                        else:
                            sp.extra = f" · {sum(map(len, reasoning))} chars of thought"
                    if d.get("content"):
                        if not started_text:
                            sp.stop()
                            if shown_reasoning:
                                w(f"{R}\n")
                            w(f"\n{ACC}⏺{R} ")
                            started_text = True
                            t_first_text = time.time()
                        text.append(d["content"])
                        w(md.feed(d["content"]))
                    for tc in d.get("tool_calls") or []:
                        slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                        slot["id"] = tc.get("id") or slot["id"]
                        fn = tc.get("function") or {}
                        slot["name"] += fn.get("name") or ""
                        slot["args"] += fn.get("arguments") or ""
                        if not started_text:
                            sp.label = f"Preparing {slot['name'] or 'tool call'}"
        finally:
            sp.stop()
            if shown_reasoning and not started_text:
                w(f"{R}\n")
            if started_text:
                w(md.flush() + "\n")
        content = "".join(text)
        # some servers leave <tool_call>{...}</tool_call> in the text: parse it ourselves
        if not calls and "<tool_call>" in content:
            for i, m in enumerate(re.finditer(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", content, re.S)):
                try:
                    j = json.loads(m.group(1))
                    calls[i] = {"id": f"call_{int(time.time())}_{i}", "name": j.get("name", ""),
                                "args": json.dumps(j.get("arguments", {}))}
                except json.JSONDecodeError:
                    pass
            content = re.sub(r"<tool_call>.*?</tool_call>", "", content, flags=re.S).strip()
        self.prompt_tokens = (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)
        gen = usage.get("completion_tokens") or 0
        if timings.get("predicted_per_second"):
            self.last_speed = timings["predicted_per_second"]
        elif gen:
            self.last_speed = gen / max(0.01, time.time() - t0)
        if finish == "length":
            w(f"{YEL}  (the reply hit the token limit){R}\n")
        msg = {"role": "assistant", "content": content}
        if reasoning:
            msg["reasoning_content"] = "".join(reasoning)
        if calls:
            msg["tool_calls"] = [{"id": c["id"] or f"call_{i}_{int(time.time() * 1000)}", "type": "function",
                                  "function": {"name": c["name"], "arguments": c["args"] or "{}"}}
                                 for i, c in sorted(calls.items())]
        return msg

    def run_tool(self, call) -> str:
        name = call["function"]["name"]
        try:
            args = json.loads(call["function"]["arguments"] or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except (json.JSONDecodeError, ValueError):
            self.ui_call(name, {})
            self.ui_result(f"{RED}bad arguments{R}")
            return f"Error: the arguments of {name} are not valid JSON. Send a JSON object."
        self.ui_call(name, args)
        fn = getattr(self.tools, name, None) if name in {s[0] for s in TOOL_SPECS} else None
        if not fn:
            self.ui_result(f"{RED}unknown tool{R}")
            return f"Error: no tool named {name}. Available: {', '.join(s[0] for s in TOOL_SPECS)}."
        try:
            return fn(**args)
        except TypeError as e:
            self.ui_result(f"{RED}{e}{R}")
            return f"Error: wrong arguments for {name}: {e}"
        except KeyboardInterrupt:
            raise
        except Exception as e:  # a tool must never crash the agent
            self.ui_result(f"{RED}{type(e).__name__}: {e}{R}")
            return f"Error: {type(e).__name__}: {e}"

    # ---- one user turn: model <-> tools until the model answers
    def turn(self, user_text: str):
        if self.pending_context:
            user_text = "\n\n".join(self.pending_context + [user_text])
            self.pending_context = []
        self.maybe_compact()
        self.checkpoints.append({})
        self.messages.append({"role": "user", "content": user_text})
        mark = len(self.messages)
        self.denied = False
        recent: list[str] = []
        t0 = time.time()
        try:
            for _ in range(80):
                msg = self.call_model()
                self.messages.append(msg)
                if not msg.get("tool_calls"):
                    break
                for call in msg["tool_calls"]:
                    sig = call["function"]["name"] + call["function"]["arguments"]
                    recent.append(sig)
                    result = self.run_tool(call)
                    if recent[-3:] == [sig] * 3:
                        result += "\n[tekto: you made this exact call 3 times in a row. Change approach.]"
                    self.messages.append({"role": "tool", "tool_call_id": call["id"], "name": call["function"]["name"],
                                          "content": result})
                    if self.denied:
                        break
                if self.denied:
                    break
                self.maybe_compact(in_turn=True)
            else:
                w(f"{YEL}stopped after 80 steps{R}\n")
        except KeyboardInterrupt:
            w(f"\n{YEL}⎿  interrupted{R}\n")
            # keep the history valid: every tool call needs a result
            last = self.messages[-1] if len(self.messages) >= mark else None
            if last and last["role"] == "assistant" and last.get("tool_calls"):
                done = {m.get("tool_call_id") for m in self.messages if m["role"] == "tool"}
                for c in last["tool_calls"]:
                    if c["id"] not in done:
                        self.messages.append({"role": "tool", "tool_call_id": c["id"], "name": c["function"]["name"],
                                              "content": "Interrupted by the user."})
            self.messages.append({"role": "assistant", "content": "(interrupted by the user)"})
        except (RuntimeError, urllib.error.URLError, OSError) as e:
            w(f"{RED}error: {e}{R}\n")
            if self.messages and self.messages[-1]["role"] == "user":
                self.messages.pop()
        self.status(time.time() - t0)
        self.save()

    def status(self, secs: float):
        pct = 100 * self.prompt_tokens / max(1, self.srv.n_ctx)
        bar_c = GRN if pct < 60 else YEL if pct < 80 else RED
        w(f"{GRY}  ✻ {secs:.0f}s · {self.last_speed:.1f} tok/s · context {bar_c}{human(self.prompt_tokens)}/"
          f"{human(self.srv.n_ctx)} ({pct:.0f}%){GRY} · {self.mode} · think {self.effort if self.think else 'off'}{R}\n")

    # ---- context compaction
    def maybe_compact(self, in_turn=False):
        if self.prompt_tokens > 0.80 * self.srv.n_ctx and len(self.messages) > 4:
            self.compact(auto=True, in_turn=in_turn)

    def compact(self, auto=False, in_turn=False, focus=""):
        w(f"{GRY}  ✻ {'auto-' if auto else ''}compacting the conversation…{R}\n")
        convo = []
        for m in self.messages:
            c = m.get("content") or ""
            if m["role"] == "tool":
                c = clip(c, 1500)
            if m.get("tool_calls"):
                c += " " + " ".join(f"[{t['function']['name']} {short(t['function']['arguments'], 200)}]" for t in m["tool_calls"])
            convo.append(f"### {m['role']}\n{c}")
        text = "\n\n".join(convo)
        text = text[-int(self.srv.n_ctx * 2.2):]
        ask = ("Summarize this coding session so it can continue without the full history. Include: the user's goals "
               "and requests (verbatim where important), decisions made, files read and changed (paths), commands run "
               "and their outcomes, errors still open, and the exact next steps. Be dense; no fluff." +
               (f" Focus on: {focus}" if focus else "") + "\n\n" + text)
        body = {"model": self.srv.model, "stream": True, "max_tokens": 3000,
                "messages": [{"role": "user", "content": ask}],
                "chat_template_kwargs": {"enable_thinking": False}, "temperature": 0.3}
        if self.srv.backend == "strata":
            body["reasoning_effort"] = "off"
        sp = Spinner("Compacting").start()
        try:
            summary = "".join((c.get("delta") or {}).get("content") or "" for ch in self.srv.stream(body)
                              for c in ch.get("choices") or [])
        finally:
            sp.stop()
        keep = []
        if in_turn:   # keep the current user request verbatim
            lu = max((i for i, m in enumerate(self.messages) if m["role"] == "user"), default=None)
            if lu is not None:
                keep = [{"role": "user", "content": self.messages[lu]["content"]}]
        self.messages = [{"role": "user", "content": f"[Summary of the earlier conversation]\n{summary.strip()}"},
                         {"role": "assistant", "content": "Got it. I'll continue from there."}] + keep
        self.prompt_tokens = estimate(self.messages) + 3000
        self.tools.read_files.clear()
        w(f"{GRY}  ⎿  compacted to ~{human(self.prompt_tokens)} tokens{R}\n")

    # ---- sessions
    def save(self):
        try:
            self.session_file.parent.mkdir(parents=True, exist_ok=True)
            self.session_file.write_text(json.dumps({"cwd": str(self.tools.cwd), "model": self.srv.model,
                                                     "messages": self.messages}, ensure_ascii=False))
        except OSError:
            pass

    def load_last(self, cwd: Path) -> bool:
        files = sorted((DATA / "sessions").glob("*.json"), reverse=True)
        for f in files:
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if d.get("cwd") == str(cwd):
                self.messages, self.session_file = d.get("messages", []), f
                self.prompt_tokens = estimate(self.messages)
                return True
        return False


def estimate(msgs) -> int:
    n = 0
    for m in msgs:
        n += len(str(m.get("content") or "")) // 3 + len(str(m.get("reasoning_content") or "")) // 3 + 6
        for t in m.get("tool_calls") or []:
            n += len(t["function"]["arguments"]) // 3 + 10
    return n


# ════════════════════════════════════════════════════════════════════════ the REPL
HELP = f"""{B}Commands{R}
  {ACC}/help{R}               this help
  {ACC}/clear{R}              start a new conversation
  {ACC}/compact [focus]{R}    summarize the conversation to free context
  {ACC}/undo{R}               revert the file changes of the last turn
  {ACC}/mode ask|accept-edits|yolo{R}   when to ask before edits and commands
  {ACC}/think on|off{R}       thinking (on = better at hard tasks, off = faster)
  {ACC}/effort low|high|xhigh{R}  how long it thinks
  {ACC}/show-thinking{R}      stream the model's reasoning (toggle)
  {ACC}/temp X{R}             sampling temperature (default 0.6 thinking / 0.7 fast)
  {ACC}/todos{R}              show the task list
  {ACC}/init{R}               let the model write AGENTS.md for this project
  {ACC}/status{R}             model, server, context
  {ACC}/server stop|status|keep{R}  the model server (stopped when the last tekto exits; keep = leave it running)
  {ACC}/logo{R}               the ant (new tagline every time)
  {ACC}/exit{R}               quit (or Ctrl-D)

{B}Input{R}
  {ACC}@path{R}               attach a file to your message (e.g. explain @src/main.py)
  {ACC}!command{R}            run a shell command yourself; its output goes into the next message
  {ACC}\"\"\"{R}                 start and end a multi-line message (or end a line with \\)
  {ACC}Ctrl-C{R}              stop the model or a command"""

INIT_PROMPT = ("Explore this project (structure, languages, build/test/lint commands, conventions, key modules) and "
               "write a concise AGENTS.md at the project root with what an AI coding agent needs to work here: how to "
               "build, test and run it, code style, architecture in a few lines, and gotchas. If AGENTS.md exists, "
               "improve it instead. Keep it under 80 lines.")


def expand_mentions(text: str, tools: Tools) -> str:
    """@path -> the file's content attached below the message (marks it as read)."""
    files = []
    for m in re.finditer(r"(?<![\w`])@([\w./~+-][\w./~+-]*)", text):
        p = tools.path(m.group(1).rstrip(".,;:"))
        if p.is_file() and p.stat().st_size < 400_000:
            body = p.read_text(errors="replace")
            tools.read_files[str(p)] = p.stat().st_mtime
            numbered = "\n".join(f"{i:>6}\t{l}" for i, l in enumerate(body.splitlines(), 1))
            files.append(f'<file path="{tools.rel(p)}">\n{clip(numbered, 60_000)}\n</file>')
            w(f"  {GRY}⎿  attached {tools.rel(p)} ({len(body.splitlines())} lines){R}\n")
    return text + ("\n\n" + "\n\n".join(files) if files else "")


def read_input(prompt: str) -> str:
    line = input(prompt)
    if line.strip() == '"""':
        buf = []
        while (l := input(f"{GRY}…{R} ")) .strip() != '"""':
            buf.append(l)
        return "\n".join(buf)
    while line.endswith("\\"):
        line = line[:-1] + "\n" + input(f"{GRY}…{R} ")
    return line


def banner(agent: Agent):
    w("\n" + logo(f"tekto {VERSION} · local coding agent · Phantazómetha Studios") + "\n\n")
    box = cols() - 4
    rows = [f"{B}model{R}   {agent.srv.model}  {GRY}via {agent.srv.backend} · {human(agent.srv.n_ctx)} context{R}",
            f"{B}folder{R}  {agent.tools.cwd}",
            f"{B}mode{R}    {agent.mode}  {GRY}· think {agent.effort if agent.think else 'off'} · /help for commands{R}"]
    w(f"  {GRY}╭{'─' * box}╮{R}\n")
    for r in rows:
        vis = len(re.sub(r"\033\[[0-9;]*m", "", r))
        w(f"  {GRY}│{R} {r}{' ' * max(0, box - vis - 2)} {GRY}│{R}\n")
    w(f"  {GRY}╰{'─' * box}╯{R}\n")
    notes = project_notes(agent.tools.cwd)
    if notes:
        w(f"  {GRY}project instructions loaded ({notes.count('## ')} file(s)){R}\n")


def command(agent: Agent, line: str) -> bool:
    cmd, _, arg = line.partition(" ")
    arg = arg.strip()
    if cmd in ("/exit", "/quit", "/q"):
        return False
    elif cmd == "/help":
        w(HELP + "\n")
    elif cmd in ("/clear", "/new", "/reset"):
        agent.messages, agent.prompt_tokens = [], 0
        agent.tools.read_files.clear()
        agent.session_file = DATA / "sessions" / f"{datetime.now():%Y%m%d-%H%M%S}.json"
        w(f"{GRY}new conversation{R}\n")
    elif cmd == "/compact":
        if agent.messages:
            agent.compact(focus=arg)
    elif cmd == "/undo":
        agent.undo()
    elif cmd == "/mode":
        if arg in Agent.MODES:
            agent.mode = arg
        else:
            agent.mode = Agent.MODES[(Agent.MODES.index(agent.mode) + 1) % 3]
        w(f"mode: {B}{agent.mode}{R}\n")
    elif cmd == "/think":
        agent.think = arg != "off"
        agent.effort = "high" if agent.think and agent.effort == "off" else (agent.effort if agent.think else "off")
        w(f"thinking {'on, effort ' + agent.effort if agent.think else 'off'}\n")
    elif cmd == "/effort" and arg in ("off", "low", "high", "xhigh"):
        agent.effort, agent.think = arg, arg != "off"
        w(f"effort {arg}\n")
    elif cmd == "/show-thinking":
        agent.show_thinking = not agent.show_thinking
        w(f"show thinking: {agent.show_thinking}\n")
    elif cmd == "/temp":
        try:
            agent.temperature_override["temperature"] = float(arg)
            w(f"temperature {arg}\n")
        except ValueError:
            agent.temperature_override.pop("temperature", None)
            w("temperature back to the default\n")
    elif cmd == "/todos":
        w(render_todos(agent.tools.todos) if agent.tools.todos else f"{GRY}no todos{R}\n")
    elif cmd == "/init":
        agent.turn(INIT_PROMPT)
    elif cmd == "/status":
        w(f"server {agent.srv.url} ({agent.srv.backend}) · model {agent.srv.model}\n"
          f"context {human(agent.prompt_tokens)}/{human(agent.srv.n_ctx)} · {len(agent.messages)} messages · "
          f"mode {agent.mode} · sampling {agent.sampling()}\nsession {agent.session_file}\n")
    elif cmd == "/server":
        global KEEP_SERVER
        if arg in ("stop", "status"):
            server_command(arg)
        elif arg == "keep":
            KEEP_SERVER = True
            w("the model server keeps running after tekto exits\n")
        else:
            w(f"{GRY}/server stop or /server status (logs: {SERVER_LOG}){R}\n")
    elif cmd == "/logo":
        w("\n" + logo() + "\n\n")
    else:
        w(f"{GRY}unknown command; /help lists them{R}\n")
    return True


def repl(agent: Agent, first: str | None):
    banner(agent)
    if readline:
        hist = DATA / "history"
        hist.parent.mkdir(parents=True, exist_ok=True)
        try:
            readline.read_history_file(hist)
        except OSError:
            pass
        readline.set_history_length(2000)
    if first:
        w(f"\n{B}›{R} {first}\n")
        agent.turn(expand_mentions(first, agent.tools))
    while True:
        try:
            w("\n")
            line = read_input(f"\001{ACC}{B}\002›\001{R}\002 ").strip()
        except EOFError:
            w("\n")
            break
        except KeyboardInterrupt:
            w(f"\n{GRY}(Ctrl-D or /exit to quit){R}\n")
            continue
        if not line:
            continue
        if readline:
            try:
                readline.write_history_file(DATA / "history")
            except OSError:
                pass
        if line.startswith("/"):
            if not command(agent, line):
                break
            continue
        if line.startswith("!"):
            cmd = line[1:].strip()
            r = subprocess.run(["bash", "-c", cmd], cwd=agent.tools.cwd, capture_output=True, text=True, errors="replace")
            out = (r.stdout + r.stderr).rstrip()
            w((out + "\n") if out else f"{GRY}(no output){R}\n")
            agent.pending_context.append(f"I ran `{cmd}` (exit {r.returncode}):\n```\n{clip(out, 12000)}\n```")
            continue
        agent.turn(expand_mentions(line, agent.tools))
    agent.save()


def main():
    ap = argparse.ArgumentParser(prog="tekto", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prompt", nargs="*", help="first message")
    ap.add_argument("-p", "--print", action="store_true", help="answer once and exit (non-interactive)")
    ap.add_argument("-c", "--continue", dest="cont", action="store_true", help="continue the last session in this folder")
    ap.add_argument("--url", default=os.environ.get("TEKTO_URL", DEFAULT_URL))
    ap.add_argument("--no-start", action="store_true", help="do not start the model server when it is not running")
    ap.add_argument("--keep-server", action="store_true", help="leave the model server running when tekto exits")
    ap.add_argument("--server", choices=("start", "stop", "status", "logs"), help="control the model server and exit")
    ap.add_argument("--api-key", default=os.environ.get("TEKTO_API_KEY"))
    ap.add_argument("--mode", choices=Agent.MODES, default=os.environ.get("TEKTO_MODE", "ask"))
    ap.add_argument("--yolo", action="store_true", help="never ask (same as --mode yolo)")
    ap.add_argument("--no-think", action="store_true", help="no thinking: faster, weaker on hard tasks")
    ap.add_argument("--effort", choices=("low", "high", "xhigh"), default="high")
    ap.add_argument("--show-thinking", action="store_true")
    ap.add_argument("-C", "--cd", help="work in this folder")
    ap.add_argument("--logo", action="store_true", help="print the logo and exit")
    a = ap.parse_args()

    if a.logo:
        print(logo())
        return
    if a.server:
        sys.exit(server_command(a.server))
    if a.cd:
        os.chdir(a.cd)
    global KEEP_SERVER
    KEEP_SERVER = a.keep_server
    srv = Server(a.url, a.api_key)
    if srv.is_local() and RUN_SH.is_file():
        register_client()                       # before the start, so Ctrl-C during loading also cleans up
    srv.probe(autostart=not a.no_start)
    piped = ""
    if not sys.stdin.isatty():                  # text piped in (git diff | tekto -p ...); an idle stdin is ignored
        import select
        if select.select([sys.stdin], [], [], 1.0)[0]:
            piped = sys.stdin.read()
    interactive = not a.print and not piped
    agent = Agent(srv, mode="yolo" if a.yolo else a.mode, think=not a.no_think, effort=a.effort,
                  show_thinking=a.show_thinking, interactive=interactive)
    if a.cont and not agent.load_last(Path.cwd()):
        w(f"{GRY}no earlier session in this folder{R}\n")
    first = " ".join(a.prompt) or None
    if piped:
        first = (first or "") + f"\n\n```\n{clip(piped, 60_000)}\n```"
    if interactive:
        repl(agent, first)
    else:
        if not first:
            sys.exit("tekto -p needs a prompt")
        agent.turn(expand_mentions(first, agent.tools))


if __name__ == "__main__":
    main()
