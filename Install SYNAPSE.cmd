@echo off
rem Double-click to install SYNAPSE for this Windows user. No administrator rights are needed.
rem "-ExecutionPolicy Bypass" applies to this one run of install.ps1 only; no system setting is changed.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
echo.
pause
