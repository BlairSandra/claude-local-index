# -*- coding: utf-8 -*-
"""Add a read-only get_image_structure MCP tool, without touching existing tools.

Intentionally conservative: verifies known MCP source markers; backup + TS check + rollback.
Does not deploy, edit watchers, change Cloudflare secrets or touch Google Drive files.
"""
from __future__ import annotations
import argparse
import datetime
import pathlib
import shutil
import subprocess
import sys

PROJECT = pathlib.Path(r"C:\MCP\claude-localindex-cloud")
BACKUPS = pathlib.Path(r"C:\MCP\claude-localindex-backups")
SOURCE = pathlib.Path(__file__).resolve().parent
MODULE = SOURCE / "structured-search.ts"
INDEX = PROJECT / "src" / "index.ts"
DEST = PROJECT / "src" / "structured-search.ts"

TOOL_SOURCE = '''
    // ClaudeLocalIndex V2: optional, read-only StructuredIndex lookup.
    // Intentionally separate from search_images and open_original_image.
    this.server.tool(
      "get_image_structure",
      "Read a short summary or structured OCR/Qwen Markdown-derived JSON for one image found by search_images. This data is NOT verified against image pixels. For exact reconstruction, call open_original_image instead.",
      {
        image_name: z.string().min(5).max(240),
        mode: z.enum(["summary", "detailed"]).default("summary"),
      },
      async ({ image_name, mode }) => {
        const fail = (message: string) => ({
          content: [{ type: "text" as const, text: message }],
          isError: true,
        });
        const allowed = this.env.ALLOWED_GOOGLE_EMAIL?.trim().toLowerCase();
        if (!allowed || this.props?.email?.toLowerCase() !== allowed) {
          return fail("Google account not authorized.");
        }
        if (!this.props?.refreshToken) {
          return fail("Google refresh token missing; reconnect Google OAuth.");
        }
        const refreshed = await fetch("https://oauth2.googleapis.com/token", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({
            client_id: this.env.GOOGLE_CLIENT_ID,
            client_secret: this.env.GOOGLE_CLIENT_SECRET,
            refresh_token: this.props.refreshToken,
            grant_type: "refresh_token",
          }),
        });
        if (!refreshed.ok) return fail(`Google authorization needs renewal: HTTP ${refreshed.status}`);
        const token = (await refreshed.json()) as { access_token?: string };
        if (!token.access_token) return fail("No Google access token.");
        try {
          const result = await getStructuredIndex(token.access_token, image_name, mode);
          return { content: [{ type: "text" as const, text: JSON.stringify(result) }] };
        } catch (error) {
          return fail(`StructuredIndex lookup failed: ${error instanceof Error ? error.message : "unknown error"}`);
        }
      },
    );

'''
IMPORT = 'import { getStructuredIndex } from "./structured-search";\n'
ANCHOR = '    // Search the existing Google Drive VisualCatalog before opening original pixels.'


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true', help='check compatibility without editing anything')
    args = ap.parse_args()
    print('WORKER:', PROJECT, flush=True)
    print('WATCHER: unchanged; existing Cloud MCP tools: unchanged', flush=True)
    if not INDEX.is_file() or not MODULE.is_file():
        print('ERROR: expected files missing; no changes made', flush=True)
        return 1
    raw = INDEX.read_text(encoding='utf-8-sig')
    if '"get_image_structure"' in raw and DEST.exists():
        print('ALREADY INSTALLED: no changes', flush=True)
        return 0
    if DEST.exists() or '"get_image_structure"' in raw:
        print('ERROR: partially pre-existing V2; aborting to avoid overwriting code', flush=True)
        return 1
    expected = [
        ANCHOR, '"search_images"', '"open_original_image"',
        'import { z } from "zod";', 'this.env.ALLOWED_GOOGLE_EMAIL',
        'this.props?.refreshToken',
    ]
    missing = [s for s in expected if s not in raw]
    if missing or raw.count(ANCHOR) != 1:
        print('ERROR: Cloud MCP differs from expected source; nothing changed', flush=True)
        print('Missing/ambiguous:', missing, 'anchor matches:', raw.count(ANCHOR), flush=True)
        return 1
    updated = IMPORT + raw.replace(ANCHOR, TOOL_SOURCE + ANCHOR, 1)
    if args.dry_run:
        print('DRY RUN: compatible. One new tool; no deployment, no file changes.', flush=True)
        return 0
    BACKUPS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    backup_dir = BACKUPS / ('structured_mcp_v2_' + stamp)
    backup_dir.mkdir(parents=True, exist_ok=False)
    shutil.copy2(INDEX, backup_dir / 'index.ts')
    try:
        DEST.write_text(MODULE.read_text(encoding='utf-8'), encoding='utf-8')
        INDEX.write_text(updated, encoding='utf-8')
        print('=== TYPESCRIPT TYPE-CHECK ===', flush=True)
        npm = shutil.which('npm.cmd') or shutil.which('npm') or 'npm.cmd'
        result = subprocess.run([npm, 'run', 'type-check'], cwd=str(PROJECT), check=False)
        if result.returncode:
            raise RuntimeError('npm run type-check failed')
    except Exception as exc:
        shutil.copy2(backup_dir / 'index.ts', INDEX)
        if DEST.exists(): DEST.unlink()
        print('ROLLED BACK to original index.ts; no deploy attempted.', flush=True)
        print('ERROR:', exc, flush=True)
        return 1
    print('SUCCESS: get_image_structure added locally; TypeScript OK', flush=True)
    print('BACKUP:', backup_dir, flush=True)
    print('NOT DEPLOYED. Cloud MCP remains on original running version.', flush=True)
    print('WHEN READY: cd C:\\MCP\\claude-localindex-cloud ; npx.cmd wrangler deploy --keep-vars', flush=True)
    return 0

if __name__ == '__main__':
    sys.exit(main())
