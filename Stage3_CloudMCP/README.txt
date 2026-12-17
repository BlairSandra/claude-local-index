ClaudeLocalIndex Stage 3 -- Cloud MCP StructuredIndex V1 compatibility patch

Purpose: Connect the existing search_images -> get_image_structure to existing
*__structured_index_v1.json files in Google Drive without reading image pixels.

Original image tool remains unchanged. Existing VisualCatalog search and legacy
STRUCTURED_CATALOG.md fallback remain available. No watcher changes.

--check   : read-only SHA256 and code invariants; no changes to production files
--install : writes a backup, patches only four src/*.ts files, executes
            npm run type-check, restores backups if anything fails.
            NO Cloudflare deploy and NO Google Drive writes.

Stage2 source names are looked up directly by prefix + 16-hex export ID + suffix,
not by missing STRUCTURED_CATALOG.md. Detailed mode keeps exact table rows and
uncertainties. For large JSON, selected sections can be requested with paging.

After install, verify Cloudflare deployment method, deploy only with permission,
then test tools with a known indexed photo. NEVER upload secrets or OAuth files.
