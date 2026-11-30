param([Parameter(Mandatory=$true)][string]$BackupFile,[Parameter(Mandatory=$true)][string]$DestinationFile)
Set-Location $PSScriptRoot
& .\.venv\Scripts\python.exe scripts/copy_database.py $BackupFile $DestinationFile
exit $LASTEXITCODE
