#!/usr/bin/env python3
"""Register a locally built q4_lite (Qwen4-35B-A3B) engine as a local, unsigned Strata engine package.

Strata's own `strata components add-build` only registers into the main engine's folder. The Qwen4 engine is a
separate "shape" component (strata-q4-lite), and the update feed has no package for gfx1150, so this does the same
job for that component:
    <components>/shapes/q4_lite/engine/<version>-linux-x86_64-hip-local/engine-component.json
Then select it with:  strata components use <folder> --family shape:q4_lite

Run with Strata's own Python, from the Strata checkout:
    terminal/.venv/bin/python register_q4lite.py <strata checkout> <folder holding the built `strata` program>
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

checkout, build = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
sys.path.insert(0, str(checkout / "terminal"))
from strata_control import engine_component as ec, shape_engine  # noqa: E402

SHAPE = "q4_lite"
exe = build / "strata"
if not (exe.is_file() and os.access(exe, os.X_OK)):
    sys.exit(f"no strata program in {build}")

geo = subprocess.run([str(exe), "--geometry"], capture_output=True, text=True, timeout=30)
if SHAPE not in (geo.stdout + geo.stderr):
    sys.exit(f"{exe} is not built for the {SHAPE} geometry (--geometry said: {(geo.stdout + geo.stderr).strip()[:200]})")
ver = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=30)
m = re.search(r"(\d+\.\d+\.\d+(?:\.\d+)?)", ver.stdout + ver.stderr)
if ver.returncode != 0 or not m:
    sys.exit(f"{exe} --version failed: {(ver.stdout + ver.stderr).strip()[:300]}")
version = m.group(1)

root = shape_engine.root(SHAPE)
engines = ec.engine_dir(root)
name = f"{version}-linux-x86_64-hip-local"
final = engines / name
if final.exists():
    shutil.rmtree(final)               # re-registering a fresh build of the same version replaces it
engines.mkdir(parents=True, exist_ok=True)
staging = Path(tempfile.mkdtemp(prefix=".add-", dir=engines))
try:
    # strata-vision: the picture reader (CPU; Strata's Qwen4 config on AMD reads pictures with it). Without it in the
    # package, setup says "the picture reader program is not in the engine package" and turns pictures off.
    vision = [p for p in (build / "strata-vision", checkout / "terminal" / "build-vision" / "bin" / "strata-vision")
              if p.is_file() and os.access(p, os.X_OK)][:1]
    files = [exe] + vision + [p for p in build.iterdir() if p.is_file() and re.search(r"\.so(\.\d+)*$", p.name)]
    entries = []
    for src in files:
        dst = staging / src.name
        shutil.copy2(src, dst)
        entries.append({"path": src.name, "sha256": hashlib.sha256(dst.read_bytes()).hexdigest(), "bytes": dst.stat().st_size})
    manifest = {"schema_version": 2, "id": shape_engine.component_id(SHAPE), "name": shape_engine.component_id(SHAPE),
                "shape": SHAPE, "version": version, "platform": "linux-x86_64", "backend": "hip", "archs": ["gfx1150"],
                "min_driver": {}, "build_id": "local:gfx1150", "min_runtime": None, "entrypoint": "strata",
                "files": entries, "signature": None, "local": True,
                "notes": "built on this computer for gfx1150 (qwen4-strata/install.sh); not signed by Strata"}
    (staging / ec.MANIFEST).write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    ec.verify(ec.read_manifest(staging, component_id=shape_engine.component_id(SHAPE)), full=True)
    os.replace(staging, final)
finally:
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
print(name)
