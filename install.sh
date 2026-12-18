#!/usr/bin/env bash
# Qwen4-35B-A3B on Strata: installer for CachyOS / Arch, AMD Ryzen AI 9 HX 370 (Radeon 890M, gfx1150).
#
# Primary route (what you asked for): Strata from source, its HIP engine compiled here for gfx1150, running
#   Strata's own "Compact" build of Qwen4-35B-A3B (11.5 GB + 11.5 GB PLE table, downloaded by Strata setup).
#   Why not your LM Studio file? Strata only runs Qwen4 from its own .strata packs or the pinned Unsloth GGUFs
#   (checked by SHA-256). The lmstudio-community Q4_K_M is not one of them.
# Fallback route: llama.cpp (Vulkan, already installed) running your LM Studio GGUF as is.
#   run.sh switches to it automatically if Strata cannot start.
#
# Usage:  ./install.sh            # everything
#         ./install.sh --no-strata   # only check and prepare the llama.cpp fallback
# Re-running is safe: every step skips what is already done.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=config.env
source "$HERE/config.env"

say()  { printf '\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!!  %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31mxx  %s\033[0m\n' "$*"; exit 1; }

DO_STRATA=1
[[ "${1:-}" == "--no-strata" ]] && DO_STRATA=0

# ---------------------------------------------------------------- 1. preflight
say "Preflight"
[[ -f "$GGUF" ]] || warn "LM Studio GGUF not found at $GGUF (only the llama.cpp fallback needs it)"

ARCH="$(rocminfo 2>/dev/null | grep -m1 -o 'gfx1[0-9a-f]*' || true)"
[[ "$ARCH" == "gfx1150" ]] || warn "expected gfx1150 (Radeon 890M), rocminfo says '${ARCH:-nothing}'"

ram_gib=$(awk '/MemTotal/{printf "%.0f", $2/1048576}' /proc/meminfo)
card=$(ls -d /sys/class/drm/card*/device 2>/dev/null | head -1)
vram_gib=$(( $(cat "$card/mem_info_vram_total" 2>/dev/null || echo 0) / 1073741824 ))
gtt_gib=$(( $(cat "$card/mem_info_gtt_total" 2>/dev/null || echo 0) / 1073741824 ))
echo "    RAM seen by Linux: ${ram_gib} GiB | BIOS VRAM carve-out: ${vram_gib} GiB | GTT (GPU-reachable RAM): ${gtt_gib} GiB"
if (( vram_gib >= 8 )); then
  warn "Your BIOS reserves ${vram_gib} GiB of the 32 GB for the iGPU. That memory is lost to the CPU side, and both"
  warn "Strata (experts in the shared pool) and llama.cpp (mmap) want it as normal RAM. Recommended:"
  warn "  BIOS -> UMA Frame Buffer Size -> 512M..2G (or 'Auto'), then raise the GTT limit with the kernel options"
  warn "  ttm.pages_limit=6815744 ttm.page_pool_size=6815744   (26 GiB, in 4 KiB pages)"
  warn "  (CachyOS: add them to /etc/default/limine or /etc/sdboot-manage.conf, regenerate, reboot)."
  warn "This script changes no boot or BIOS setting itself."
fi
grep -q 'amdgpu.cwsr_enable=0' /proc/cmdline || \
  warn "Strata's iGPU notes advise the kernel option amdgpu.cwsr_enable=0 against KFD/MES queue resets on RDNA3 iGPUs."

# ---------------------------------------------------------------- 2. system packages
say "System packages"
need=(git base-devel cmake ninja python python-pip curl rocm-hip-sdk hipblaslt hipblas rocminfo llama.cpp-vulkan-git)
missing=()
for p in "${need[@]}"; do pacman -Qq "$p" &>/dev/null || missing+=("$p"); done
if ((${#missing[@]})); then
  echo "    missing: ${missing[*]}"
  # llama.cpp-vulkan-git is in the CachyOS repos / AUR; use an AUR helper if pacman cannot find it
  if command -v paru &>/dev/null; then paru -S --needed "${missing[@]}"
  elif command -v yay &>/dev/null; then yay -S --needed "${missing[@]}"
  else sudo pacman -S --needed "${missing[@]}"; fi
else
  echo "    all present"
fi
groups | grep -qw render || warn "add yourself to the 'render' and 'video' groups: sudo usermod -aG render,video \$USER (then log out and back in)"

say "tekto command -> ~/.local/bin/tekto"
mkdir -p "$HOME/.local/bin"
ln -sf "$HERE/tekto" "$HOME/.local/bin/tekto"
for old in pz poieo; do [[ -L "$HOME/.local/bin/$old" ]] && rm -f "$HOME/.local/bin/$old"; done   # earlier names
# make `tekto` work from any folder: put ~/.local/bin on the PATH of fish (CachyOS default) and bash/zsh
if command -v fish >/dev/null && ! fish -c 'contains ~/.local/bin $PATH' 2>/dev/null; then
  fish -c 'fish_add_path -U ~/.local/bin' && echo "    added ~/.local/bin to fish's PATH"
fi
for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
  [[ -f $rc ]] && ! grep -q '.local/bin' "$rc" && echo 'export PATH="$HOME/.local/bin:$PATH"' >>"$rc" && echo "    added ~/.local/bin to $(basename "$rc")"
done

if (( ! DO_STRATA )); then say "Skipping Strata (--no-strata). Start with ./run.sh --backend llamacpp"; exit 0; fi

# ---------------------------------------------------------------- 3. Strata source
say "Strata source -> $STRATA_DIR"
if [[ -d "$STRATA_DIR/.git" ]]; then
  git -C "$STRATA_DIR" fetch --depth 1 origin "$STRATA_REF" && git -C "$STRATA_DIR" checkout -q FETCH_HEAD
else
  git clone --depth 1 --branch "$STRATA_REF" https://github.com/Niko1221/Strata.git "$STRATA_DIR"
fi
echo "    at $(git -C "$STRATA_DIR" log -1 --format='%h %cs %s')"

# ---------------------------------------------------------------- 4. engine build + model download
# setup.sh makes its own venv (terminal/.venv), compiles the HIP engine (--build) and downloads the model.
# gfx1150 is an experimental target in Strata (docs/AMD_HIP.md: "builds and runs as an unvalidated target").
TABLE="$STRATA_DIR/terminal/tools/hip/gfx1150-hipblaslt-$(hipblaslt_ver).txt"
[[ -f "$TABLE" ]] && export STRATA_HIPBLASLT_TUNING="$TABLE" || warn "no gfx1150 hipBLASLt table for hipBLASLt $(hipblaslt_ver); prompts will be slower"
mkdir -p "$STRATA_DATA"

# ---------------------------------------------------------------- 4a. the Qwen4 engine, compiled here
# Qwen4 runs on its own engine component (strata-q4-lite: the Strata engine built at the q4_lite geometry). The update
# feed has no gfx1150 package for it, so build it here and register it as a local engine that setup then keeps using.
if [[ ! -x "$Q4_BUILD_DIR/strata" || "${REBUILD:-0}" == 1 ]]; then
  say "Compiling the Qwen4 engine (q4_lite) for gfx1150 (10-25 min, log: $Q4_BUILD_DIR.log)"
  ROCM=/opt/rocm
  BITCODE=$ROCM/amdgcn/bitcode; [[ -d $BITCODE ]] || BITCODE=$ROCM/lib/llvm/amdgcn/bitcode
  (
    cd "$STRATA_DIR"
    export HIP_PLATFORM=amd ROCM_PATH=$ROCM HIP_PATH=$ROCM
    cmake -G Ninja -S engine -B "$Q4_BUILD_DIR" -DCMAKE_BUILD_TYPE=Release \
      -DSTRATA_ENABLE_HIP=ON -DSTRATA_ENABLE_CUDA=OFF -DSTRATA_BUILD_TESTS=OFF \
      -DSTRATA_GEOMETRY=q4_lite -DCMAKE_HIP_ARCHITECTURES=gfx1150 \
      -DCMAKE_HIP_COMPILER=$ROCM/lib/llvm/bin/clang++ -DCMAKE_HIP_COMPILER_ROCM_ROOT=$ROCM \
      -DCMAKE_PREFIX_PATH=$ROCM "-DCMAKE_HIP_FLAGS=--rocm-path=$ROCM --rocm-device-lib-path=$BITCODE" \
      "-DCMAKE_EXE_LINKER_FLAGS=-Wl,-rpath,$ROCM/lib" \
    && nice -n 10 cmake --build "$Q4_BUILD_DIR" --target strata -j "$(nproc)"
  ) >"$Q4_BUILD_DIR.log" 2>&1 || { tail -n 30 "$Q4_BUILD_DIR.log"; die "Qwen4 engine build failed (full log: $Q4_BUILD_DIR.log)"; }
  # the program may land in a subfolder of the build tree
  built=$(find "$Q4_BUILD_DIR" -maxdepth 3 -type f -name strata -perm -u+x | head -1)
  [[ -n $built && $built != "$Q4_BUILD_DIR/strata" ]] && cp "$built" "$Q4_BUILD_DIR/strata"
fi
VISION_EXE="$STRATA_DIR/terminal/build-vision/bin/strata-vision"
if [[ ! -x $VISION_EXE ]]; then
  # the picture reader: Strata's Qwen4 config reads pictures with it on the CPU (no ROCm needed, about a minute).
  # register_q4lite.py puts it in the engine package; without it setup turns pictures off.
  say "Compiling the picture reader (strata-vision, CPU)"; mkdir -p "$STATE_DIR"
  ( cd "$STRATA_DIR/terminal" &&
    cmake -G Ninja -S tools/vision -B build-vision -DCMAKE_BUILD_TYPE=Release -DSTRATA_VISION_CUDA=OFF -DSTRATA_PORTABLE=OFF &&
    cmake --build build-vision --target strata-vision -j "$(nproc)" ) >"$STATE_DIR/vision-build.log" 2>&1 ||
    warn "the picture reader did not compile (log: $STATE_DIR/vision-build.log): Strata runs without pictures"
fi
say "Registering the Qwen4 engine with Strata"
(
  cd "$STRATA_DIR"
  [[ -x terminal/.venv/bin/python ]] || ./setup.sh --check >/dev/null 2>&1 || true   # makes terminal/.venv
  strata_env
  folder=$(terminal/.venv/bin/python "$HERE/register_q4lite.py" "$STRATA_DIR" "$Q4_BUILD_DIR") || exit 1
  echo "    local engine: $folder"
  STRATA_PYTHON="$STRATA_DIR/terminal/.venv/bin/python" terminal/bin/strata components use "$folder" --family shape:q4_lite
) || die "could not register the Qwen4 engine"

say "Strata setup: download Qwen4-35B-A3B $STRATA_BUILD and prepare it (takes 15-40 min)"
(
  cd "$STRATA_DIR"
  strata_env
  ./setup.sh --backend hip --build \
    --family qwen4-35b-a3b --model "$STRATA_BUILD" \
    --data-dir "$STRATA_DATA" --context "$CTX" --kv "$STRATA_KV" \
    --port "$PORT" --effort "$EFFORT" --source "$STRATA_SOURCE" --vision yes --yes --no-start
) || die "Strata setup failed. The log above says why. The llama.cpp fallback still works: ./run.sh --backend llamacpp"

say "Done. Start the server with ./run.sh, then chat with ./chat (or python3 harness.py)."
