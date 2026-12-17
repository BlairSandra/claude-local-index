ClaudeLocalIndex Upgrade V2: read-only structured index on Cloud MCP.

РЕЗУЛЬТАТ:
- Новый инструмент get_image_structure(image_name, mode='summary'|'detailed') читает V1 JSON в Google Drive.
- search_images и open_original_image остаются без изменений.
- Watcher и локальная индексация остаются без изменений.
- Использует существующий OAuth Google, подтверждает ALLOWED_GOOGLE_EMAIL.
- Расшифровка OCR/Qwen помечена НЕПРОВЕРЕННОЙ по пикселям.
- Клиентские токены экономит в простых и средних запросах, но это пока не измерено.

УСТАНОВКА:
1. Распакуй архив (с вложенной папкой ClaudeLocalIndex_Upgrade_V2).
2. В PowerShell: python "<распакованная папка>\Install_V2.py" --dry-run
3. Затем:       python "<распакованная папка>\Install_V2.py"
4. Если TYPESCRIPT OK, вручную из C:\MCP\claude-localindex-cloud:
   npx.cmd wrangler deploy --keep-vars
5. Обнови глобальные инструкции Claude текстом из CLAUDE_GLOBAL_INSTRUCTIONS_V2.txt.

ВАЖНО: установщик не деплоит автоматически и не меняет рабочий сервер до шага 4.
Если структура проекта отличается, он остановится без правок. На ошибке type-check восстановит резервную копию.
