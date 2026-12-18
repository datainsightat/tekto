<p align="center">
  <img src="docs/logo.png" alt="tekto: a pixel ant next to the TEKTO wordmark" width="760">
</p>

<p align="center">
  <b>A local coding agent for your terminal.</b><br>
  One Python file, no dependencies. It reads, edits and runs your code with a model on your own machine, fully offline.
</p>

---

**tekto** (from Greek *τέκτων*, "builder") is a terminal coding agent in the spirit of Claude Code and Codex.
It's built for local models: it talks to any OpenAI-compatible server that supports tool calls, and was developed
against **Qwen4-35B-A3B** running on [Strata](https://github.com/Niko1221/Strata) and llama.cpp on an AMD Ryzen AI laptop.
No account, no cloud, no telemetry. Your code never leaves your machine.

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
- **You stay in control.** tekto asks before every edit and every command, except read-only ones like `ls`,
  `git diff` and `rg`. Answer `y`, `a` (always) or `n`, or type what it should do instead.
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
| `/think on\|off` | thinking: better on hard tasks, or faster |
| `/effort off\|low\|high\|xhigh` | how long the model thinks |
| `/show-thinking` | stream the model's reasoning |
| `/temp X` | sampling temperature |
| `/todos` | show the task list |
| `/init` | let the model write `AGENTS.md` for the project |
| `/status` | model, server, context use |
| `/server stop\|status\|keep` | control the model server |
| `/logo` | the ant, with a new tagline |
| `/exit` | quit (or Ctrl-D) |

**Input shortcuts:** `@path/to/file` attaches a file to your message. `!command` runs a shell command yourself and
adds its output to your next message. `"""` starts and ends a multi-line message. Ctrl-C stops the model or a
running command.

### Permission modes

| Mode | Edits | Commands |
|---|---|---|
| `ask` (default) | asks | asks, except read-only ones |
| `accept-edits` | automatic | asks, except read-only ones |
| `yolo` | automatic | automatic |

Read-only commands run without asking: `ls`, `cat`, `head`, `tail`, `wc`, `grep`, `rg`, `find` (without `-exec`/`-delete`),
`tree`, `stat`, `diff`, `jq`, and `git status/diff/log/show/blame` and similar. A command with redirects, `;`, `&&` or
`$(…)` always asks. In print mode (`-p`), edits and commands are refused unless you pass `--yolo`.

### Options

| Option | |
|---|---|
| `--url URL` | model server (default: the one in `config.env`, else `http://127.0.0.1:8080`) |
| `--api-key KEY` | for servers that want one |
| `--mode MODE` / `--yolo` | permission mode |
| `--no-think` | answer without thinking (faster) |
| `--effort low\|high\|xhigh` | thinking effort |
| `--show-thinking` | stream the reasoning |
| `-C DIR` | work in another folder |
| `--no-start` | don't start the model server |
| `--keep-server` | leave the server running after exit (faster next start) |
| `--server start\|stop\|status\|logs` | control the server and exit |

Environment variables: `TEKTO_URL`, `TEKTO_API_KEY`, `TEKTO_MODE`, `TEKTO_CTX` (context size, when the server
doesn't report it).

### Project instructions

tekto adds these files to its system prompt, searching from the current folder up to the git root:
`AGENTS.md`, `TEKTO.md` and `CLAUDE.md`. Global instructions go in `~/.config/tekto/AGENTS.md`.
Run `/init` and the model explores the project and writes an `AGENTS.md` for you.

### Files tekto keeps

| Path | |
|---|---|
| `~/.local/share/tekto/sessions/` | saved conversations (`tekto -c`) |
| `~/.local/share/tekto/history` | input history |
| `~/.config/tekto/AGENTS.md` | global instructions (optional) |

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

## Limits

- tekto is only as good as the model behind it. A 35B MoE model at 4 bits handles everyday coding tasks well, but
  isn't a frontier model.
- Tool calling has been tested with Strata and llama.cpp (`--jinja`). Other servers should work if they return
  OpenAI-style `tool_calls`. tekto also parses `<tool_call>` blocks left in the text.
- Picture input isn't wired up yet.
- Linux is the tested platform; macOS should work. Windows isn't supported (tekto runs commands through `bash`).

## Credits

Made by **Phantazómetha Studios**. tekto runs on the work of [Strata](https://github.com/Niko1221/Strata),
[llama.cpp](https://github.com/ggml-org/llama.cpp) and the [Qwen](https://huggingface.co/Qwen) team.
