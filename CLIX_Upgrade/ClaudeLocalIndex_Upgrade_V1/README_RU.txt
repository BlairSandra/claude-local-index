ClaudeLocalIndex — независимое структурирование индексов, v1.0

ЗАЧЕМ:
- Ведёт машинно-читаемые JSON-карточки по уже созданным watcher/Qwen Markdown-экспортам.
- Отделяет таблицы, графики, формулы, неоднозначности и OCR/Qwen конфликты.
- Сохраняет 2-й (обрезанный) график, 26 предметов в учебном плане и предупреждение о таблице с ненадёжными процентами.
- Добавляет необязательную задачу Windows для повторной проверки свежих экспортов каждые 5 минут.
- НЕ запускает OCR/Qwen вторично, НЕ меняет работающий watcher, Cloud MCP и существующий VisualCatalog.

УСТАНОВКА: распакуй ZIP и запусти Install.ps1 через PowerShell.
Например, если распаковал в Downloads\ClaudeLocalIndex_Upgrade_V1:
  powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\Downloads\ClaudeLocalIndex_Upgrade_V1\Install.ps1"

ФАЙЛЫ РЕЗУЛЬТАТА:
  G:\Мой диск\ClaudeLocalIndex\StructuredIndex\STRUCTURED_CATALOG.md
  G:\Мой диск\ClaudeLocalIndex\StructuredIndex\<source>__<hash>.json
  G:\Мой диск\ClaudeLocalIndex\StructuredIndex\LATEST_REPORT.json

ВНИМАНИЕ:
- JSON строится по тексту Qwen/OCR, не по проверенным пикселям, поэтому значения помечаются как НЕПРОВЕРЕННЫЕ.
- Координаты ячеек отсутствуют, если исходный watcher их не экспортирует; поле bbox=null, выдумывать координаты нельзя.
- Работающий search_images через Cloud MCP пока НЕ ЧИТАЕТ JSON StructuredIndex; он продолжает использовать существующий VisualCatalog.
- Для снижения лишних вызовов Claude инструкция в CLAUDE_GLOBAL_INSTRUCTIONS.txt может быть добавлена в глобальные настройки Claude вручную.
- Файл TOKEN_MEASUREMENT.csv позволяет сравнивать РЕАЛЬНЫЕ счётчики токенов для ручной и MCP-загрузки (если платформа показывает их).
- Полный тест с выключенным ноутбуком и повторную OAuth-авторизацию нужно проводить на твоём устройстве. Здесь они не выполнены.
