<p align="center">
  <img src="docs/logo.png" alt="tekto: a pixel ant next to the TEKTO wordmark" width="760">
</p>

<p align="center">
  <b>A local coding agent for your terminal.</b><br>
  One Python file, no dependencies. It reads, edits and runs your code with a model on your own machine. It can search
  the web, drive a browser and look at images, and goes online only when you allow it.
</p>

---

**tekto** (from Greek *τέκτων*, "builder") is a terminal coding agent in the spirit of Claude Code and Codex.
It's built for local models: it talks to any OpenAI-compatible server that supports tool calls, and was developed
against **Qwen4-35B-A3B** running on [Strata](https://github.com/Niko1221/Strata) and llama.cpp on an AMD Ryzen AI laptop.
No account, no cloud, no telemetry. Your code stays on your machine; tekto asks before it opens a website (`--offline` turns the internet off).

An example session:

```
› the tests in test_parser.py fail since yesterday, fix them

⏺ Bash(python -m pytest tests/test_parser.py -q)
     F.F..
  ⎿  … +18 lines · exit 1 · 2.1s

⏺ Read(src/parser.py)
  ⎿  Read 212 lines

⏺ Update(src/parser.py)
     @@ -88,7 +88,7 @@
     -     if token.kind == "num" and token.value:
     +     if token.kind == "num" and token.value is not None:
  ⎿  +1 -1 lines

⏺ Bash(python -m pytest tests/test_parser.py -q)
  ⎿  ok · 1.9s

⏺ `0` was treated as a missing value (src/parser.py:89). It now checks for None; all 5 tests pass.
  ✻ 52s · 15.3 tok/s · context 6.1k/32.8k (19%) · ask · think high
```

## Features

- **Real tools, not copy-paste.** The model can read files, make exact edits (shown as coloured diffs), write
  files, run shell commands, search with ripgrep, find files by pattern, and keep a todo list for longer tasks.
- **Internet.** `web_search` (DuckDuckGo, no key needed; or your own SearXNG), `web_fetch` (pages rendered by
  headless Chrome with their JavaScript, plus JSON, plain text, PDFs and images), and a **`browser`** tool that drives
  Chrome: open, click, type, press keys, scroll, go back, read, screenshot. Each browser result lists the page's links,
  buttons and fields as `[n]`, so even a small model can click by number. It can check the web app you are building
  (`http://localhost:3000`) or a local HTML file.
- **Images.** Attach screenshots with `@shot.png`, by dragging a file into the terminal, or with `/paste` from the
  clipboard. `read_file` shows image files to the model, `web_fetch` image URLs, and the browser's `screenshot` the
  page. This needs a server that reads images (see [Images](#images)).
- **Memory.** tekto remembers across sessions: who you are and how you like to work (all projects), plus each
  project's decisions and quirks. Tell it `# I use pnpm, never npm` and the next session knows. Memories are plain
  Markdown files you can read and edit.
- **You stay in control.** tekto asks before every edit and every command, except read-only ones like `ls`,
  `git diff` and `rg`. Answer `y`, `a` (always) or `n`, or type what it should do instead.
- **Plan mode.** `/plan` or `--plan`: tekto researches with read-only tools and presents a plan. Nothing changes
  until you approve it, even in `yolo` mode.
- **Subagents.** The `task` tool hands a research question to a helper with its own fresh context. Only the
  helper's short report goes into the main conversation, so a 32k context goes much further.
- **Checks after edits.** After each edit tekto checks that the file still parses (Python, JSON, TOML, shell,
  JavaScript) and runs the project's own checks (`ruff`, `tsc`, tests…). It reports only *new* problems to the model.
- **Hooks.** Your shell commands run on tekto's events: format after every edit, block dangerous commands, add
  context to each prompt, get a desktop notification when tekto waits for you. Hooks written for Claude Code work too.
- **MCP.** tekto connects to MCP servers (local programs over stdio, or URLs over HTTP) and gives their tools to the
  model. It reads `.mcp.json`, the same file Claude Code uses.
- **IDE in the browser.** `tekto --ide` opens your project in a local web IDE: file tree, editor (Monaco), search,
  git diffs, tekto and shells in terminals, and a settings page for everything tekto can be configured with.
- **Undo.** `/undo` reverts every file change of the last turn.
- **Guard rails for small models.** The model has to read a file before it can edit it, edits must match exactly,
  and repeated identical tool calls get flagged so it changes approach instead of looping.
- **Tuned for local inference.** It keeps the prompt prefix stable so the server's cache is reused, keeps the model's
  reasoning only within the current turn (Qwen's guidance), and summarizes the conversation automatically at 80% of the
  context window.
- **Starts the model for you.** With the bundled setup, `tekto` starts the model server when needed and stops it when
  the last tekto exits.
- **Project instructions.** Reads `AGENTS.md`, `TEKTO.md` or `CLAUDE.md`. `/init` writes one for your project.
- **Sessions.** Every conversation is saved, and `tekto -c` continues the last one in that folder.
- **Scriptable.** `tekto -p "…"` answers once and exits, and also reads piped input: `git diff | tekto -p "review this"`.
- **Zero dependencies.** Python 3.10+ standard library only. ripgrep is used when installed.

## Quick start

### Option A: tekto with a model server you already have

Any OpenAI-compatible server with tool calling works, e.g. llama.cpp:

```sh
llama-server -m your-model.gguf --jinja -c 32768 --port 8080
python3 tekto.py --url http://127.0.0.1:8080
```

`--jinja` matters: without it, llama.cpp doesn't parse the model's tool calls.

### Option B: the full local setup (Qwen4-35B-A3B on Strata)

This repo also contains the scripts that set up the model and server. They're written for **CachyOS / Arch Linux on
an AMD Ryzen AI 9 HX 370 (Radeon 890M, gfx1150)**, but are easy to adapt.

```sh
./install.sh      # system packages, Strata, its Qwen4 engine compiled for gfx1150, the model (~28 GB), `tekto` on your PATH
cd ~/my-project
tekto             # starts the server (about a minute), opens the agent; the server stops when you exit
```

See [The model setup](#the-model-setup) below for details.

## Using tekto

```sh
tekto                          # interactive session in the current folder
tekto "add a --verbose flag"   # start with a prompt
tekto -c                       # continue the last session in this folder
tekto -p "explain src/app.py"  # print mode: answer once, then exit
git diff | tekto -p "review"   # piped input
tekto --logo                   # the ant
```

### Commands inside tekto

| Command | What it does |
|---|---|
| `/help` | list commands |
| `/clear` | start a new conversation |
| `/compact [focus]` | summarize the conversation to free context |
| `/undo` | revert the file changes of the last turn |
| `/mode ask\|accept-edits\|yolo` | when tekto asks for permission |
| `/plan [on\|off\|task]` | plan mode: research and present a plan, change nothing until you approve (no argument toggles) |
| `/check [on\|off]` | checks after edits; without an argument it lists them |
| `/hooks` | the configured hooks |
| `/mcp [tools\|NAME]` | MCP servers: state, tools, how much context their tools take |
| `/think on\|off` | thinking: better on hard tasks, or faster |
| `/effort off\|low\|high\|xhigh` | how long the model thinks |
| `/show-thinking` | stream the model's reasoning |
| `/temp X` | sampling temperature |
| `/todos` | show the task list |
| `/web ask\|auto\|off` | internet: ask per site and search (default), never ask, or off |
| `/browser show\|hide\|close` | watch the Chrome window while tekto browses, run it hidden, or close it |
| `/paste [message]` | attach the picture in the clipboard (needs `wl-paste` or `xclip`) |
| `/memory [show\|forget NAME]` | what tekto remembers about you and this project (`path`, `reload` too) |
| `/remember TEXT` | have it remember something (same as a line starting with `#`) |
| `/init` | let the model write `AGENTS.md` for the project |
| `/status` | model, server, context use |
| `/setup` | check the configuration against the optimal one (also shown at startup) |
| `/server stop\|status\|keep` | control the model server |
| `/logo` | the ant, with a new tagline |
| `/exit` | quit (or Ctrl-D) |

**Input shortcuts:** `@path/to/file` attaches a file to your message (images too). A dragged-in image path becomes a picture. `!command` runs a shell command yourself and
adds its output to your next message. `# text` asks tekto to remember something. `"""` starts and ends a multi-line message. Ctrl-C stops the model or a
running command.

### Internet

| `--web` / `/web` | |
|---|---|
| `ask` (default) | asks before each new site (`a` = always allow that site) and before searching (`a` = for the session). `localhost` and local files never ask |
| `auto` | never asks |
| `off` (`--offline`) | no web tools at all |

Clicking, typing and pressing keys in the browser count as visiting that site, since they can send forms.
In print mode (`-p`) the web needs `--web auto` or `--yolo`. Chrome runs headless with a fresh, empty profile
per tekto (none of your logins or cookies) and closes when tekto exits. Without Chrome or Chromium, `web_fetch`
falls back to plain HTTP and the browser tool is unavailable. Web pages are treated as information, not instructions.

### Images

The model has to run on a server that reads pictures. tekto checks this at start (`sees` in the banner, `/setup`):

- **llama.cpp:** start it with `--mmproj` (with the bundled setup, `VISION=1` in `config.env`, which loads
  `mmproj-Qwen4-35B-A3B-BF16.gguf`, about 0.9 GB more memory).
- **Strata:** reads pictures with its own reader, `strata-vision` (on AMD it runs on the CPU, a few seconds per
  picture). `install.sh` compiles it and puts it into the locally built engine package; without it Strata's setup
  says "the picture reader program is not in the engine package" and turns pictures off. To add it to an existing
  install: `./install.sh` again (it keeps what is built and downloaded, but also updates the Strata source), or
  build `terminal/tools/vision`, run `register_q4lite.py`
  and Strata's setup with `--vision yes`.

`TEKTO_VISION=1` (or `0`) overrides the check for servers that don't report it.

### Memory

tekto keeps a memory between sessions with a `memory` tool (save, read, search, list, delete). It saves on its own
when you tell it something worth keeping, correct it, or ask it to remember. It doesn't save code structure, what
git already records, or secrets; text that looks like a key or password is refused.

| Type | What | Default scope |
|---|---|---|
| `user` | who you are, your expertise, how you like answers | global |
| `feedback` | how you want it to work: corrections and confirmed approaches, with *Why* and *How to apply* | project |
| `project` | goals, decisions, constraints, dates the code doesn't show | project |
| `reference` | where things are: URLs, dashboards, tickets, servers | project |

One Markdown file per memory, with a short header (name, description, type, dates):

```
~/.local/share/tekto/memory/global/                    about you, every project
~/.local/share/tekto/memory/projects/<project path>/   one project (its git root, so subfolders share it)
```

Each folder has a `MEMORY.md` index that tekto rewrites after each change. You can edit or delete the files by hand;
`/memory reload` picks up your changes mid-session. At start, all memories go into the system prompt, whole while
they total under about 6,000 characters, else as an index the model reads from. The prompt then stays the same
until `/clear` or compaction, so the server keeps reusing its cache. Memory isn't the same as `AGENTS.md`:
that file is shared with your team in the repository, while memory is private to you. `--no-memory` or
`TEKTO_MEMORY=off` turns it off.

### Permission modes

| Mode | Edits | Commands |
|---|---|---|
| `ask` (default) | asks | asks, except read-only ones |
| `accept-edits` | automatic | asks, except read-only ones |
| `yolo` | automatic | automatic |

Read-only commands run without asking: `ls`, `cat`, `head`, `tail`, `wc`, `grep`, `rg`, `find` (without `-exec`/`-delete`),
`tree`, `stat`, `diff`, `jq`, and `git status/diff/log/show/blame` and similar. A command with redirects, `;`, `&&` or
`$(…)` always asks. In print mode (`-p`), edits and commands are refused unless you pass `--yolo`.

### Plan mode

In plan mode (`/plan`, `/plan <task>`, `/mode plan` or `tekto --plan`) the model can read, search, run read-only
commands and use helpers, but it can't edit files. Any other command asks you first, whatever the permission mode.
When it understands the task it calls `present_plan`. Answer `y` to approve (plan mode ends and it starts work), `a`
to approve and accept all edits, `n` to keep planning, or type what to change. In print mode, tekto prints the plan and
stops.

### Subagents

For broad questions ("where is auth handled?", "which endpoints call the cache?") the model can call `task`. tekto
then starts a helper with its own conversation and the tools `read_file`, `grep`, `glob`, `bash` and the web tools.
The helper can't edit files, uses your permissions for commands and sites, and stops after 30 steps or at 70% of
the context. You see each of its tool calls as one line, and the main conversation gets only its report (at most
about 400 words).

With one server slot (`-np 1`), a helper's request replaces the main conversation in the server's cache, so the next
main step processes its prompt again. On long conversations that costs some seconds, which is why the model is told
to use helpers for broad research, not for a single file.

### Checks after edits

After every step that changed files, tekto checks them and adds what it finds to the tool result:

- **Built in:** does the file still parse? Python (`compile`), JSON, TOML, shell (`bash -n`), JavaScript
  (`node --check`). An error is reported only if the file parsed before the edit.
- **Your commands** in `<project>/.tekto/settings.json` (or `~/.config/tekto/settings.json` for all projects):

  ```json
  {"checks": [
    {"files": "*.py", "run": "ruff check --quiet {file}"},
    {"files": ["*.ts", "*.tsx"], "run": "npx tsc --noEmit -p .", "timeout": 120}
  ]}
  ```

  `{file}` is the changed file. A command without it checks the whole project, once per step. Before the first
  change in a turn, tekto runs each command once more as a baseline, and afterwards shows the model only lines
  that are new, ignoring line numbers. Problems that were already there don't distract it.
- Check commands follow the normal command permissions: tekto asks once per command, unless the command is
  read-only or you are in `yolo` mode. A cloned repository can't run commands behind your back this way.

`/check off`, `--no-check` or `TEKTO_CHECK=off` turns checks off.

### The IDE

```sh
cd ~/my-project
tekto --ide            # opens http://127.0.0.1:8765/?token=… in your browser
```

The tekto IDE is a local web page served by tekto itself (`tekto_ide.py` and `ide/`, standard library only). It has:

- **Editor:** a file tree with git status, tabs and the Monaco editor (the editor of VS Code). `Ctrl P` goes to a
  file, `Ctrl Shift F` searches the project (ripgrep), and *Changes* lists what git sees, with diffs against `HEAD`.
- **tekto next to your code:** tekto runs in a terminal beside the editor, and you can add shells with `+`. When tekto
  edits a file, the open editor updates within a second and keeps your undo history. If you have unsaved changes,
  you get *Compare / Keep mine / Load from disk* instead.
- **From the editor to tekto:** `Ctrl I` asks tekto about the selection by typing it into tekto's prompt, for
  example `explain this (lines 10-24 of @src/app.py)`. You press Enter. The right-click menu can also mention a
  file (`@path`).
- **Settings page** (`Ctrl ,`):
  - how the tekto terminal starts: permissions, plan mode, thinking effort, internet, memory, checks, hooks, MCP and
    continuing the last session
  - the model server: status, start and stop, and the main values of `config.env`
  - checks, hooks and MCP servers, as forms (global or per project) or as JSON with validation and completion
  - `AGENTS.md` and memory
- **Terminals outlive the page:** reload the page and tekto is still there with its recent output. While the IDE is
  open, the model server stays up even when you restart tekto. When you close the IDE (Ctrl-C), its terminals end
  and the server stops as usual.
- **Download on first start:** the IDE downloads Monaco 0.52.2 and xterm.js 6.0.0 once (about 15 MB, from npm,
  checked against npm's sha512) into `~/.local/share/tekto/ide/`. After that it works offline.

**Security.** The IDE can edit files and run commands, so:

- It listens on `127.0.0.1` only.
- Every start creates a new secret token, which the printed link carries. It becomes a `SameSite=Strict` cookie.
- Requests must name this exact host (this blocks DNS rebinding), and changes need the page's own origin and header.
- It reads and writes only inside the project, tekto's settings (`~/.config/tekto`), its memory and `config.env`.
- `config.env` values are checked against a pattern, because bash sources that file.

It doesn't run VS Code extensions. For those, use tekto in VS Code's own terminal.

### Hooks

Hooks are shell commands that run on tekto's events. They go in `~/.config/tekto/settings.json` (all projects) or
`<project>/.tekto/settings.json`:

```json
{"hooks": {
  "PostToolUse": [{"matcher": "edit_file|write_file", "command": "ruff format \"$TEKTO_FILE\""}],
  "PreToolUse": [{"matcher": "bash", "command": "jq -r .tool_input.command | grep -q 'git push' && { echo 'no pushing' >&2; exit 2; }; exit 0"}],
  "Notification": [{"command": "notify-send tekto \"$(jq -r .message)\""}],
  "Stop": [{"command": "notify-send tekto done"}]
}}
```

| Event | When | Exit code 2 (the reason goes on stderr) |
|---|---|---|
| `SessionStart` | tekto starts | (stdout is added as context for the model) |
| `UserPromptSubmit` | you send a message | the message is not sent; stdout is added as context |
| `PreToolUse` | before a tool runs | the call is blocked, and the model is told why |
| `PostToolUse` | after a tool ran | the reason is added to the tool result |
| `Stop` | the model wants to end its turn | it goes on working, with the reason as instruction (3 times at most) |
| `Notification` | tekto waits for your permission or plan approval | |
| `SessionEnd` | tekto exits | |

- **`matcher`** is a regular expression for the tool name. It also matches Claude Code's names (`Bash`, `Edit`,
  `Write`, `Read`, …) and MCP tools (`mcp__server__tool`). Leave it out to match every tool.
- **Input:** each hook gets the event as JSON on stdin, with Claude Code's fields: `hook_event_name`, `tool_name`,
  `tool_input` (including `file_path`), `tool_response`, `prompt`, `cwd`, `session_id`.
- **Environment:** `$TEKTO_EVENT`, `$TEKTO_TOOL`, `$TEKTO_FILE` and `$CLAUDE_PROJECT_DIR` are set.
- **Exit codes:** 0 passes, 2 blocks as in the table, and anything else only shows a warning.
- **JSON answers:** a hook can answer in Claude Code's JSON. `"decision": "block"` and
  `"permissionDecision": "deny"` block the call, `"permissionDecision": "allow"` skips the permission question, and
  `additionalContext` is added for the model. Claude Code's nested `{"matcher", "hooks": [{"type": "command", …}]}`
  form works too.
- **Timeout:** 60 s, or `timeout` per hook.

### MCP servers

tekto starts the MCP servers listed in `mcpServers` in `~/.config/tekto/settings.json`,
`<project>/.tekto/settings.json` or `<project>/.mcp.json` (the format Claude Code and Claude Desktop use):

```json
{"mcpServers": {
  "time":   {"command": "uvx", "args": ["mcp-server-time"]},
  "github": {"type": "http", "url": "https://api.githubcopilot.com/mcp/",
             "headers": {"Authorization": "Bearer ${GITHUB_TOKEN}"}, "tools": ["get_issue", "search_code"]},
  "db":     {"command": "my-db-mcp", "env": {"DB_URL": "${DB_URL}"}, "allow": ["query"], "timeout": 120}
}}
```

- **Startup:** servers start in the background as tekto starts. Their tools reach the model as
  `mcp__server__tool` and stay fixed for the session, so the server's prompt cache keeps working.
- **Context:** each tool's schema is part of every request. `/mcp` shows how many tokens each server's tools take.
  `"tools": [...]` keeps only the ones you name, and `"disabled": true` turns a server off.
- **Permissions:** tekto asks before each MCP tool call (`a` = always for that tool this session). It doesn't ask
  for tools the server marks read-only (`readOnlyHint`), for tools listed in `"allow"` (or all of them with
  `"allow": "*"`), or in `yolo` mode. In plan mode every tool that isn't read-only asks.
- **Helpers:** the `task` helpers get the read-only MCP tools.
- **Settings:** `${VAR}` and `${VAR:-default}` are filled in from the environment, so tokens stay out of the file.
- **Transports:** stdio and streamable HTTP (`"type": "http"`, JSON or SSE answers). The old SSE-only transport,
  OAuth, MCP prompts and MCP resources aren't supported. A server's stderr goes to
  `~/.local/share/tekto/mcp/<name>.log`.

### Trusting a project

Hooks and MCP servers run commands without asking each time. A repository you clone could bring its own. So the
first time tekto finds them in a project's `.tekto/settings.json` or `.mcp.json`, it lists them and asks whether
to trust them. Your answer is remembered until they change (`~/.local/share/tekto/trusted.json`). In print mode,
untrusted ones are skipped. Your own `~/.config/tekto/settings.json` is always trusted. `--no-hooks` and `--no-mcp`
turn them off for one run.

### Options

| Option | |
|---|---|
| `--url URL` | model server (default: the one in `config.env`, else `http://127.0.0.1:8080`) |
| `--api-key KEY` | for servers that want one |
| `--mode MODE` / `--yolo` | permission mode |
| `--plan` | start in plan mode |
| `--no-check` | no checks after edits |
| `--no-hooks` / `--no-mcp` | don't run hooks / don't start MCP servers |
| `--no-think` | answer without thinking (faster) |
| `--effort low\|high\|xhigh` | thinking effort |
| `--show-thinking` | stream the reasoning |
| `--web ask\|auto\|off` / `--offline` | internet access (see above) |
| `--no-browser` | don't use Chrome (plain HTTP, no browser tool) |
| `--no-memory` | nothing is remembered or recalled between sessions |
| `--show-browser` | show the Chrome window while tekto browses |
| `-C DIR` | work in another folder |
| `--ide` (`--port N`, `--no-open`) | open the tekto IDE in the browser |
| `--no-start` | don't start the model server |
| `--keep-server` | leave the server running after exit (faster next start) |
| `--server start\|stop\|status\|logs` | control the server and exit |

Environment variables: `TEKTO_URL`, `TEKTO_API_KEY`, `TEKTO_MODE`, `TEKTO_CTX` (context size, when the server
doesn't report it), `TEKTO_WEB` (ask/auto/off), `TEKTO_BROWSER` (path of a Chrome/Chromium, or `off`),
`TEKTO_BROWSER_SHOW=1`, `TEKTO_SEARXNG` (URL of a SearXNG instance to search with instead of DuckDuckGo),
`TEKTO_VISION` (1/0), `TEKTO_MEMORY=off`, `TEKTO_CHECK=off`.

### Project instructions

tekto adds these files to its system prompt, searching from the current folder up to the git root:
`AGENTS.md`, `TEKTO.md` and `CLAUDE.md`. Global instructions go in `~/.config/tekto/AGENTS.md`.
Run `/init` and the model explores the project and writes an `AGENTS.md` for you.

### Files tekto keeps

| Path | |
|---|---|
| `~/.local/share/tekto/sessions/` | saved conversations (`tekto -c`) |
| `~/.local/share/tekto/history` | input history |
| `~/.local/share/tekto/memory/` | memories (see [Memory](#memory)) |
| `~/.config/tekto/AGENTS.md` | global instructions (optional) |
| `~/.config/tekto/settings.json`, `<project>/.tekto/settings.json` | checks, hooks and MCP servers (optional) |
| `<project>/.mcp.json` | MCP servers (shared with other tools) |
| `~/.local/share/tekto/trusted.json` | the projects' hooks and MCP servers you trusted |
| `~/.local/share/tekto/mcp/` | the MCP servers' logs |
| `~/.local/share/tekto/ide/` | the IDE's editor and terminal (downloaded once) |
| `~/.config/tekto/ide.json` | how the IDE starts tekto (Settings → Session) |

## The model setup

| File | What it does |
|---|---|
| `install.sh` | installs packages, gets Strata, compiles the Qwen4 engine for your GPU, downloads the model, links `tekto` into `~/.local/bin` |
| `run.sh` | starts and stops the server: `./run.sh`, `./run.sh stop\|status\|logs`, `--backend strata\|llamacpp` |
| `config.env` | port, context size, model build, download source, paths |
| `register_q4lite.py` | registers the locally compiled Qwen4 engine with Strata |

**Two backends.** `run.sh` tries **Strata** first. It runs Strata's own *Compact* build of Qwen4-35B-A3B (15 GB plus
an 11.5 GB lookup table) and keeps the active experts on the GPU. If Strata doesn't start, it falls back to
**llama.cpp (Vulkan)** with a GGUF file of your choice (`GGUF` in `config.env`).

**Why the engine is compiled locally.** Strata doesn't ship a Qwen4 engine for the Radeon 890M (gfx1150), so
`install.sh` builds one with your system's ROCm and registers it as a local engine. Strata calls gfx1150
support *experimental*.

**Measured on a Ryzen AI 9 HX 370** (Strata, Compact build, 32k context): about 8 tokens/s on the first cold
request, and **15 tokens/s** in a tekto session with thinking on.

### Memory: the biggest lever

Many Ryzen AI laptops reserve a large part of RAM for the iGPU in the BIOS (16 GB of 32 GB on the test machine).
That memory is lost to the CPU, and Strata keeps the model's experts in normal RAM. For more headroom and speed:

1. BIOS → **UMA Frame Buffer Size** → 512 MB–2 GB (or *Auto*).
2. Add these kernel options and reboot: `ttm.pages_limit=6815744 ttm.page_pool_size=6815744 amdgpu.cwsr_enable=0`.

The scripts never change BIOS or boot settings themselves; `install.sh` only tells you about them.

## Tests

```sh
python3 -m unittest discover -s tests       # about 2 seconds, no model and no internet needed
```

The tests use only the standard library. They run tekto against a fake model server that answers from a script
(`tests/support.py`) and a fake MCP server (`tests/fake_mcp.py`). Your own sessions, memory, settings and trusted
projects are never touched: tekto's data and config folders point at a temporary folder. The tests cover:

- the file tools and their guard rails, permissions and `/undo` (`test_tools.py`)
- the checks after edits, including that only new problems are reported (`test_checks.py`)
- plan mode and subagents (`test_plan_and_subagents.py`)
- hooks and trusting a project (`test_hooks.py`)
- the MCP client over stdio and HTTP (`test_mcp.py`)
- the IDE's server: access rules, file limits, settings, `config.env` values and a terminal over WebSocket
  (`test_ide.py`)

## Limits

- tekto is only as good as the model behind it. A 35B MoE model at 4 bits handles everyday coding tasks well, but
  isn't a frontier model.
- Tool calling has been tested with Strata and llama.cpp (`--jinja`). Other servers should work if they return
  OpenAI-style `tool_calls`. tekto also parses `<tool_call>` blocks left in the text.
- Web search scrapes DuckDuckGo's HTML page, which can ask for a captcha after many searches; set `TEKTO_SEARXNG`
  for a sturdier setup.
- The browser handles ordinary pages and forms. It doesn't do file uploads or logins into your own accounts (the
  profile is empty), and it can't solve captchas.
- Linux is the tested platform; macOS should work. Windows isn't supported (tekto runs commands through `bash`).

## Credits

Made by **Phantazómetha Studios**. tekto runs on the work of [Strata](https://github.com/Niko1221/Strata),
[llama.cpp](https://github.com/ggml-org/llama.cpp) and the [Qwen](https://huggingface.co/Qwen) team.
