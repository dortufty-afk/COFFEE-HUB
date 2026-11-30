Set-Location $PSScriptRoot
$backupName = 'data/backups/manual-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.db'
& .\.venv\Scripts\python.exe scripts/copy_database.py data/local.db $backupName
exit $LASTEXITCODE
