# Removes only the supplemental task. Does not touch watcher or Cloud MCP.
$Task = 'ClaudeLocalIndex_StructuredIndex'
Unregister-ScheduledTask -TaskName $Task -Confirm:$false -ErrorAction SilentlyContinue
Write-Host 'Supplemental task removed. Existing watcher and Cloud MCP unchanged.'
Write-Host 'StructuredIndex sidecars remain in Google Drive (remove manually only if unwanted).'
