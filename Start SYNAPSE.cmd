@echo off
title SYNAPSE
rem Double-click to start SYNAPSE. Keep this window open while you use it; close it to stop SYNAPSE.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 pause
