#!/usr/bin/env bash
# Start / stop the Qwen4-35B-A3B server (OpenAI-compatible API on http://127.0.0.1:8080/v1).
#
#   ./run.sh                     start (BACKEND from config.env: auto = Strata, else llama.cpp)
#   ./run.sh --backend llamacpp  force a backend (strata | llamacpp)
#   ./run.sh --chat              start, then open tekto (the coding agent) in the current folder
#   ./run.sh stop | status | logs
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=config.env
source "$HERE/config.env"
mkdir -p "$STATE_DIR"
PIDF="$STATE_DIR/server.pid"; LOG="$STATE_DIR/server.log"; BEF="$STATE_DIR/backend"
URL="http://$HOST:$PORT"

say()  { printf '\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!!  %s\033[0m\n' "$*"; }

running() { [[ -f $PIDF ]] && kill -0 "$(cat "$PIDF")" 2>/dev/null; }
healthy() { curl -fsS -m 3 "$URL/health" >/dev/null 2>&1; }

stop() {
  if running; then
    local pid; pid=$(cat "$PIDF")
    say "Stopping server (pid $pid)"
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid"   # whole process group (Strata runs a launcher + engine)
    for _ in $(seq 30); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
    kill -0 "$pid" 2>/dev/null && kill -KILL -- "-$pid" 2>/dev/null || true
  fi
  rm -f "$PIDF"
}

wait_healthy() {  # $1 = seconds
  local t=$1 i
  for ((i = 0; i < t; i += 2)); do
    healthy && return 0
    running || return 1
    sleep 2
  done
  return 1
}

start_strata() {
  [[ -x "$STRATA_DIR/setup.sh" ]] || { warn "Strata not installed (run ./install.sh)"; return 1; }
  strata_env
  # setup saved a run config (terminal/strata-qwen4-35b-a3b-<build>.json); start its server directly, the same way
  # setup's run-*.sh does, but without --open (no browser window when tekto starts the server in the background)
  local cfg="$STRATA_DIR/terminal/strata-qwen4-35b-a3b-${STRATA_BUILD,,}.json"
  say "Starting Strata (Qwen4-35B-A3B $STRATA_BUILD, gfx1150) -> $LOG"
  if [[ -f $cfg && -x $STRATA_DIR/terminal/.venv/bin/python ]]; then
    (cd "$STRATA_DIR/terminal" && exec setsid .venv/bin/python serve/server.py --engine strata --config "$cfg" \
        --port "$PORT") >"$LOG" 2>&1 &
  else
    (cd "$STRATA_DIR" && exec setsid ./setup.sh --family qwen4-35b-a3b --model "$STRATA_BUILD" \
        --port "$PORT" --context "$CTX" --kv "$STRATA_KV" --effort "$EFFORT" --source "$STRATA_SOURCE" --yes) >"$LOG" 2>&1 &
  fi
  echo $! >"$PIDF"; echo strata >"$BEF"
  wait_healthy 900   # first start converts the dense half once: can take several minutes
}

start_llamacpp() {
  command -v llama-server >/dev/null || { warn "llama-server not found (pacman -S llama.cpp-vulkan-git)"; return 1; }
  [[ -f $GGUF ]] || { warn "model not found: $GGUF"; return 1; }
  local args=(
    -m "$GGUF" --alias qwen4-35b-a3b
    --host "$HOST" --port "$PORT"
    -c "$CTX" -np 1                 # one user: the whole context goes to one slot
    -fa on -ctk q8_0 -ctv q8_0      # flash attention + 8-bit KV: half the KV memory, ~no quality loss
    --fit on --fit-target 1024      # let llama.cpp place layers / MoE experts to fit the 890M's memory, 1 GiB spare
    -t "$THREADS" -tb "$THREADS"    # experts that do not fit the GPU run on the 12 physical cores
    -b 2048 -ub 1024                # bigger prompt batches: faster prefill on RDNA3.5
    --jinja --reasoning-format deepseek   # thinking goes to reasoning_content, not into the answer
    --cache-reuse 256               # reuse the KV cache across turns (prefix shifting)
    --metrics --no-webui
  )
  # The file (36 GB) is bigger than this PC's memory: keep mmap on (default) so the OS pages experts from NVMe.
  [[ $VISION == 1 && -f $MMPROJ ]] && args+=(--mmproj "$MMPROJ")
  say "Starting llama.cpp (Vulkan) with $(basename "$GGUF") -> $LOG"
  setsid llama-server "${args[@]}" >"$LOG" 2>&1 &
  echo $! >"$PIDF"; echo llamacpp >"$BEF"
  wait_healthy 600
}

CHAT=0
case "${1:-}" in
  stop)   stop; exit 0 ;;
  status) if healthy; then echo "up: $URL ($(cat "$BEF" 2>/dev/null))"; else echo down; fi; exit 0 ;;
  logs)   exec tail -f "$LOG" ;;
esac
while (($#)); do
  case $1 in
    --backend) BACKEND=$2; shift 2 ;;
    --chat) CHAT=1; shift ;;
    *) echo "unknown option $1"; exit 2 ;;
  esac
done

if healthy; then
  say "Already running at $URL ($(cat "$BEF" 2>/dev/null))"
else
  stop
  ok=0
  if [[ $BACKEND == strata || $BACKEND == auto ]]; then
    if start_strata; then ok=1; else
      warn "Strata did not come up; last log lines:"; tail -n 20 "$LOG" || true; stop
    fi
  fi
  if ((!ok)) && [[ $BACKEND == llamacpp || $BACKEND == auto ]]; then
    start_llamacpp && ok=1 || { warn "llama.cpp did not come up:"; tail -n 20 "$LOG" || true; stop; }
  fi
  ((ok)) || exit 1
  say "Ready: $URL/v1 (backend: $(cat "$BEF"))   stop with ./run.sh stop"
fi

((CHAT)) && exec python3 "$HERE/tekto.py" --url "$URL"
exit 0
