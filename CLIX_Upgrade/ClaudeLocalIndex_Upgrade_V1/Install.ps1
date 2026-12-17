# ClaudeLocalIndex StructuredIndex V1 - additive installation without touching watcher/Cloud MCP.
$ErrorActionPreference = 'Stop'
$Source = Split-Path -Parent $MyInvocation.MyCommand.Path
$Target = 'C:\MCP\local-file-reader\enhancements\structured_index_v1'
$Backup = 'C:\MCP\claude-localindex-backups'
$Drive = 'G:\Мой диск\ClaudeLocalIndex'
$Task = 'ClaudeLocalIndex_StructuredIndex'
$Python = 'C:\MCP\paddleocr-mcp\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
    $Python = (Get-Command python.exe -ErrorAction Stop).Source
}
if (-not (Test-Path -LiteralPath $Drive)) {
    throw "Google Drive export directory does not exist: $Drive. No installation performed."
}
foreach ($File in @('structured_index.py','regression_check.py','token_compare.py','CLAUDE_GLOBAL_INSTRUCTIONS.txt','TOKEN_MEASUREMENT.csv')) {
    if (-not (Test-Path -LiteralPath (Join-Path $Source $File))) { throw "Missing package file: $File" }
}
Write-Host 'Python:' $Python
Write-Host 'Drive:' $Drive
Write-Host 'Watcher: will remain unchanged and running'
Write-Host 'Cloud MCP: will remain unchanged'
# Compile before file changes.
& $Python -B -c "import ast,pathlib; ast.parse(pathlib.Path(r'$Source\structured_index.py').read_text(encoding='utf-8'))"
if ($LASTEXITCODE -ne 0) { throw 'Python syntax check failed. Nothing modified.' }
if (Test-Path -LiteralPath $Target) {
    New-Item -ItemType Directory -Path $Backup -Force | Out-Null
    $Save = Join-Path $Backup ("structured_index_v1_" + (Get-Date -Format 'yyyyMMdd_HHmmss'))
    Copy-Item -LiteralPath $Target -Destination $Save -Recurse -Force
    Write-Host 'Previous enhancement backed up:' $Save
}
New-Item -ItemType Directory -Path $Target -Force | Out-Null
foreach ($File in @('structured_index.py','regression_check.py','token_compare.py','CLAUDE_GLOBAL_INSTRUCTIONS.txt','TOKEN_MEASUREMENT.csv')) {
    Copy-Item -LiteralPath (Join-Path $Source $File) -Destination (Join-Path $Target $File) -Force
}
Write-Host "`n=== FIRST INDEX PASS ==="
& $Python -B (Join-Path $Target 'structured_index.py') --root $Drive --once
if ($LASTEXITCODE -ne 0) { throw 'First pass failed. Existing watcher/Cloud MCP are unaffected.' }
Write-Host "`n=== REGRESSION CHECK ==="
& $Python -B (Join-Path $Target 'regression_check.py') --root $Drive
if ($LASTEXITCODE -ne 0) { Write-Warning 'Some reference files are absent or parser regression failed. Check result above.' }
Write-Host "`n=== AUTOMATIC 5-MINUTE REFRESH ==="
try {
    $ActionArgs = '-B "{0}" --once --root "{1}"' -f (Join-Path $Target 'structured_index.py'), $Drive
    $Action = New-ScheduledTaskAction -Execute $Python -Argument $ActionArgs -WorkingDirectory $Target
    $Trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
    $Settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 4) -StartWhenAvailable
    $Username = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $Principal = New-ScheduledTaskPrincipal -UserId $Username -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $Task -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Force | Out-Null
    Write-Host 'Scheduled task registered:' $Task
} catch {
    Write-Warning "Could not create scheduled task ($($_.Exception.Message)). Initial index was created; run script manually for updates."
}
Write-Host "`nRESULT FILES: $Drive\StructuredIndex\"
Write-Host 'Claude instructions (optional, for global Claude settings):' (Join-Path $Target 'CLAUDE_GLOBAL_INSTRUCTIONS.txt')
Write-Host 'DONE: existing watcher.py and Cloud MCP files were not edited/restarted.'
