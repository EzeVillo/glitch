# Registers the "Glitch" scheduled task: the server starts at logon and restarts if it fails.
# With -Validate, Windows checks the task without registering it.
param(
    [string]$PythonW = (Join-Path (Split-Path -Parent (Get-Command python.exe).Source) "pythonw.exe"),
    [switch]$Validate
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $PythonW)) { throw "pythonw.exe not found: $PythonW" }

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$xml = Get-Content -LiteralPath (Join-Path $PSScriptRoot "glitch-task.xml") -Raw -Encoding UTF8
$values = @{ "{{USER}}" = $user; "{{ROOT}}" = $PSScriptRoot; "{{PYTHONW}}" = $PythonW }
foreach ($name in $values.Keys) {
    $xml = $xml.Replace($name, [Security.SecurityElement]::Escape($values[$name]))
}

$service = New-Object -ComObject Schedule.Service
$service.Connect()
# 1: validate only. 6: create or update. 3: run with the user's interactive logon.
$flags = if ($Validate) { 1 } else { 6 }
$service.GetFolder("\").RegisterTask("Glitch", $xml, $flags, $null, $null, 3) | Out-Null
if ($Validate) { Write-Host "Valid task" } else { Write-Host "Task registered: Glitch" }
