ClaudeLocalIndex Stage 5 PrecisionGuard V1 — осторожное улучшение распознавания.

Что изменится после установки:
- Для формул расширяется область чтения влево, чтобы не терять начальные слова/знаки.
- Одинокую горизонтальную черту после '=' программа НЕ объявляет достоверным минусом.
- Число столбцов графика у правого края не объявляется достоверным;
  альтернативный ответ Qwen сохраняется как ГИПОТЕЗА с пометкой неопределённости.
- Модельный ответ, который оборвался раньше нормального завершения,
  получает предупреждение о возможной неполноте.
- Не меняется формат Markdown, StructuredIndex, cloud_export, watcher или Cloud MCP.

ВНИМАНИЕ: тесты offline проверяют согласованность и защиту от неверных
утверждений, но НЕ доказывают точное чтение пикселей Qwen. Этап 5 ещё НЕ завершён.

1. Распакуйте ZIP в Downloads\ClaudeLocalIndex_Stage5_PrecisionGuard.
2. В PowerShell:
   $Python = "C:\MCP\paddleocr-mcp\.venv\Scripts\python.exe"
   $Script = "$env:USERPROFILE\Downloads\ClaudeLocalIndex_Stage5_PrecisionGuard\ClaudeLocalIndex_Stage5_PrecisionGuard_Installer.py"
   & $Python $Script --check
3. Пришлите вывод проверки. НЕ запускайте --install до инструкции.

При ошибке SHA256 скрипт остановится, не меняя файлы.
