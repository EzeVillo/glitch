# Registers the "Glitch" scheduled task: the server starts at logon and restarts if it fails.
# With -Validate, Windows checks the task without registering it.
# Replacing a task that another account registered needs an elevated PowerShell. If that one runs
# as a different account, pass yours in -User.
param(
    [string]$PythonW = (Join-Path (Split-Path -Parent (Get-Command python.exe).Source) "pythonw.exe"),
    [string]$User = [Security.Principal.WindowsIdentity]::GetCurrent().Name,
    [switch]$Validate
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $PythonW)) { throw "pythonw.exe not found: $PythonW" }

$sid = ([Security.Principal.NTAccount]$User).Translate([Security.Principal.SecurityIdentifier]).Value
$xml = Get-Content -LiteralPath (Join-Path $PSScriptRoot "glitch-task.xml") -Raw -Encoding UTF8
$values = @{ "{{USER}}" = $User; "{{ROOT}}" = $PSScriptRoot; "{{PYTHONW}}" = $PythonW }
foreach ($name in $values.Keys) {
    $xml = $xml.Replace($name, [Security.SecurityElement]::Escape($values[$name]))
}

$service = New-Object -ComObject Schedule.Service
$service.Connect()
$root = $service.GetFolder("\")
# 1: validate only. 6: create or update. 3: run with the user's interactive logon.
$root.RegisterTask("Glitch", $xml, 1, $null, $null, 3) | Out-Null
if ($Validate) { Write-Host "Valid task"; return }

# The user controls the task, whoever registers it: an update would keep the old permissions.
if (@($root.GetTasks(1) | Where-Object { $_.Name -eq "Glitch" }).Count) { $root.DeleteTask("Glitch", 0) }
$permissions = "D:(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;$sid)"
$root.RegisterTask("Glitch", $xml, 6, $null, $null, 3, $permissions) | Out-Null
Write-Host "Task registered: Glitch"
