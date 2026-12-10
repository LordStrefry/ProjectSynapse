@echo off
rem Runs a SYNAPSE command from this folder, for example:  synapse doctor   synapse pair   synapse backup create
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo SYNAPSE is not installed in this folder yet. Double-click "Install SYNAPSE.cmd" first.
  exit /b 1
)
set PYTHONUTF8=1
"%~dp0.venv\Scripts\python.exe" -m synapse_os %*
