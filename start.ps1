<#
.SYNOPSIS
    Start SYNAPSE and open the command center in your browser.

.DESCRIPTION
    Runs the SYNAPSE server for this computer only (http://127.0.0.1:8765 unless the settings say
    otherwise). Keep the window open while you use SYNAPSE; close it or press Ctrl+C to stop it.
    Your phone reaches it through Tailscale (see README.md), never through the public internet.

.PARAMETER NoBrowser
    Do not open the browser; the one-time sign-in link is printed instead.

.PARAMETER Port
    Use this port instead of the one in the settings.
#>
[CmdletBinding()]
param(
    [switch]$NoBrowser,
    [int]$Port = 0
)

$ErrorActionPreference = "Stop"
$VenvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$env:PYTHONUTF8 = "1"

if (-not (Test-Path $VenvPython)) {
    Write-Host "SYNAPSE is not installed in this folder yet. Double-click 'Install SYNAPSE.cmd' first." -ForegroundColor Red
    exit 1
}

$arguments = @("-m", "synapse_os", "start")
if ($NoBrowser) { $arguments += "--no-browser" }
if ($Port -gt 0) { $arguments += @("--port", "$Port") }

& $VenvPython @arguments
exit $LASTEXITCODE
