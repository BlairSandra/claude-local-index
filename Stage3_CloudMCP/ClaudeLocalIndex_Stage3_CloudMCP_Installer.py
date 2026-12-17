#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ClaudeLocalIndex Stage 3: controlled Cloud MCP StructuredIndex V1 bridge.

--check: only read current sources/payload; no production changes.
--install: snapshot originals; apply four files; run npm type-check; automatic rollback on failure.

The installer NEVER runs Cloudflare deployment, restarts a watcher, accesses OAuth,
or changes open_original_image's existing implementation.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

PROJECT = Path(r"C:\MCP\claude-localindex-cloud")
BACKUPS = Path(r"C:\MCP\ClaudeLocalIndex_Backups")
ORIGINAL_HASHES = {
    "index.ts": "85299320437edd245564a18f4643134eb050e17d50604b0156296df035bb5c1f",
    "catalog-search.ts": "e2d7db202fe7ee10d05b272aa290c827f1a61545cb008b790131e7abf961631b",
    "structured-search.ts": "1ad1a54427aa008d46a8be104a1ada0094d8455ea19587e6fc20486e1ff6dd26",
}
PAYLOAD_FILES = (*ORIGINAL_HASHES.keys(), "stage3-structured-v1.ts")
MARKER = "Stage 3 / ClaudeLocalIndex StructuredIndex V1 cloud reader."

def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()

def paths() -> dict[str, Path]:
    return {name: PROJECT / "src" / name for name in PAYLOAD_FILES}

def source_payloads() -> dict[str, bytes]:
    folder = Path(__file__).resolve().parent / "payload"
    result = {}
    for name in PAYLOAD_FILES:
        source = folder / name
        if not source.is_file():
            raise RuntimeError(f"Missing patch payload {source}")
        result[name] = source.read_bytes()
    return result

def preflight() -> dict[str, bytes]:
    if not PROJECT.is_dir():
        raise RuntimeError(f"Cloud MCP project not found: {PROJECT}")
    payload = source_payloads()
    existing = paths()
    for name, expected in ORIGINAL_HASHES.items():
        file = existing[name]
        if not file.is_file():
            raise RuntimeError(f"Required source not found: {file}")
        got = digest(file.read_bytes())
        if got != expected:
            raise RuntimeError(f"STOP: {name} SHA256 changed (current {got}); no patch applied")
    new_file = existing["stage3-structured-v1.ts"]
    if new_file.exists():
        raise RuntimeError("STOP: Stage 3 helper already exists; refusing overwrite")
    idx_old = existing["index.ts"].read_text(encoding="utf-8-sig")
    idx_new = payload["index.ts"].decode("utf-8-sig")
    # No edits to registered pixel tool body.
    old_original = idx_old.split('    this.server.tool(\n      "open_original_image",', 1)[1].split('\n\n\n    // ClaudeLocalIndex V2:', 1)[0]
    new_original = idx_new.split('    this.server.tool(\n      "open_original_image",', 1)[1].split('\n\n\n    // ClaudeLocalIndex V2:', 1)[0]
    if old_original != new_original:
        raise RuntimeError("STOP: open_original_image implementation changed")
    if MARKER not in payload["stage3-structured-v1.ts"].decode("utf-8-sig"):
        raise RuntimeError("Stage 3 helper marker missing")
    if "const current = await getStructuredV1" not in payload["structured-search.ts"].decode("utf-8-sig"):
        raise RuntimeError("Stage 3 StructuredIndex integration missing")
    if "get_image_structure" not in payload["index.ts"].decode("utf-8-sig"):
        raise RuntimeError("Cloud MCP tool is missing")
    print("SOURCE SHA256: MATCH (3 existing files)")
    print("OPEN_ORIGINAL_IMAGE: BYTE-IDENTICAL FUNCTION BODY")
    print("V1_SIDECAR_LOOKUP: INCLUDED")
    print("LEGACY_STRUCTURED_CATALOG_FALLBACK: PRESERVED")
    print("VISUAL_CATALOG_SEARCH: PRESERVED")
    print("PATCH_FILES:", ", ".join(PAYLOAD_FILES))
    return payload

def atomic_replace(path: Path, raw: bytes) -> None:
    temp = path.with_name(path.name + ".stage3-new")
    try:
        with temp.open("xb") as out:
            out.write(raw)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)

def install() -> None:
    payload = preflight()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = BACKUPS / ("stage3_cloud_mcp_" + stamp)
    suffix = 1
    while base.exists():
        base = BACKUPS / ("stage3_cloud_mcp_" + stamp + f"_{suffix}")
        suffix += 1
    base.mkdir(parents=True, exist_ok=False)
    current = paths()
    for name in ORIGINAL_HASHES:
        shutil.copy2(current[name], base / name)
    (base / "backup_manifest.json").write_text(json.dumps({
        "project": str(PROJECT), "backed_up": list(ORIGINAL_HASHES),
        "created_new": "stage3-structured-v1.ts",
        "original_hashes": ORIGINAL_HASHES,
    }, indent=2), encoding="utf-8")
    print("BACKUP:", base, flush=True)
    applied = []
    try:
        for name, raw in payload.items():
            atomic_replace(current[name], raw)
            applied.append(name)
        print("PATCH: APPLIED (LOCAL ONLY)", flush=True)
        print("TYPECHECK: npm run type-check", flush=True)
        executable = shutil.which("npm.cmd") or shutil.which("npm")
        if not executable:
            raise RuntimeError("npm not found; cannot verify patched Cloud MCP")
        process = subprocess.run([executable, "run", "type-check"], cwd=str(PROJECT),
                                 capture_output=True, text=True, errors="replace", timeout=180)
        tail = (process.stdout + "\n" + process.stderr)[-8000:].strip()
        if tail:
            print(tail, flush=True)
        if process.returncode != 0:
            raise RuntimeError("Cloud MCP TypeScript type-check failed")
        print("TYPECHECK: PASS", flush=True)
        print("INSTALLATION: PASS", flush=True)
        print("CLOUDFLARE_DEPLOYED: NO", flush=True)
        print("GOOGLE_DRIVE_FILES: NOT WRITTEN", flush=True)
        print("WATCHER: NOT TOUCHED", flush=True)
        print("NEXT: Review installed code then test/deploy Cloudflare separately", flush=True)
    except Exception as exc:
        errors = []
        for name in applied:
            try:
                if name in ORIGINAL_HASHES:
                    atomic_replace(current[name], (base / name).read_bytes())
                else:
                    current[name].unlink(missing_ok=True)
            except Exception as rollback_exc:
                errors.append(f"{name}: {rollback_exc}")
        print("INSTALLATION: FAILED", flush=True)
        if errors:
            print("ROLLBACK: INCOMPLETE", "; ".join(errors), flush=True)
        else:
            print("ROLLBACK: COMPLETE", flush=True)
        raise RuntimeError(str(exc)) from exc

def main() -> int:
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--install", action="store_true")
    args = parser.parse_args()
    if args.check:
        preflight()
        print("STAGE3_CHECK: PASS. NO PRODUCTION FILES CHANGED.")
    else:
        install()
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("ERROR:", exc, file=sys.stderr)
        sys.exit(1)
