# claude-local-index

Installers and patches for **ClaudeLocalIndex**, a personal setup that indexes photographed study material (OCR/Qwen text exports kept in Google Drive) and serves it to Claude through a Cloudflare Workers MCP server. This repository holds the upgrade stages.

> These tools were written for one specific setup (Windows, Google Drive, a Cloudflare Worker at `C:\MCP\claude-localindex-cloud`, an existing watcher and OAuth). Expect to adapt paths. Docs inside the folders are in Russian. Several stages are marked as not fully verified by their own README.

## Contents

| Folder | What it does |
|---|---|
| `CLIX_Upgrade` | V1: builds machine-readable `structured_index_v1.json` cards from existing Markdown exports; separates tables, charts and formulas and marks OCR/Qwen values as *unverified*. |
| `CLIX_V2` | V2: adds a read-only `get_image_structure(image_name, mode='summary'\|'detailed')` tool to the Cloud MCP server; it reads the V1 JSON from Google Drive. |
| `Stage3_CloudMCP` | Patch that connects `search_images` / `get_image_structure` to the V1 JSON files (no pixel reading, no deploy). |
| `Stage5_PrecisionGuard` | Careful OCR post-processing: widens the formula read area, never treats a lone minus as certain, flags possibly truncated model answers. Offline tests included. |

## Usage

Each stage has its own README. In short:

```powershell
# V1
powershell -NoProfile -ExecutionPolicy Bypass -File CLIX_Upgrade\ClaudeLocalIndex_Upgrade_V1\Install.ps1

# V2: dry run first, then install; deploy manually afterwards
python CLIX_V2\ClaudeLocalIndex_Upgrade_V2\Install_V2.py --dry-run
python CLIX_V2\ClaudeLocalIndex_Upgrade_V2\Install_V2.py
#   then, from the Worker folder:  npx wrangler deploy --keep-vars

# Stage 3: read-only check first, then install (backs up, patches 4 .ts files, runs type-check, restores on failure)
python Stage3_CloudMCP\ClaudeLocalIndex_Stage3_CloudMCP_Installer.py --check
python Stage3_CloudMCP\ClaudeLocalIndex_Stage3_CloudMCP_Installer.py --install

# Stage 5: check only; run --install after reviewing the output
python Stage5_PrecisionGuard\ClaudeLocalIndex_Stage5_PrecisionGuard_Installer.py --check
python Stage5_PrecisionGuard\stage5_offline_tests.py
```

None of the installers deploy to Cloudflare or write to Google Drive on their own. Never commit OAuth files or secrets.

## License

MIT, see [LICENSE](LICENSE).