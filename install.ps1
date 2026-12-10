<#
.SYNOPSIS
    Install SYNAPSE for this Windows user. No administrator rights are needed.

.DESCRIPTION
    1. Finds Python 3.10 or newer. If there is none, it offers to install Python 3.12 for your
       user account with winget (it asks first), or tells you where to download it.
    2. Creates a private Python environment in the .venv folder next to this script and installs
       SYNAPSE and its free, open-source dependencies into it. Nothing is installed system-wide and
       no system setting is changed.
    3. Creates SYNAPSE's data folder (%LOCALAPPDATA%\SYNAPSE) and a NEW vault, by default
       %USERPROFILE%\SYNAPSE Vault. An existing Obsidian vault is never taken over.
    4. Offers to put a SYNAPSE shortcut on your desktop.

    Running it again is safe: it updates the environment and keeps your vault and settings.

.PARAMETER Vault
    Folder for the new vault. It must be empty or not exist yet. Ignored when SYNAPSE is already set up.

.PARAMETER Voice
    Also install local speech recognition (faster-whisper). Its speech model, a few hundred MB, is
    downloaded later with: synapse voice setup

.PARAMETER Ocr
    Also install text recognition for scanned PDFs and images (it also needs the free Tesseract program).

.PARAMETER NoEmbeddings
    Skip model2vec, the small local model for meaning-based search (about 30 MB, downloaded on first use).

.PARAMETER Shortcut
    Put the desktop shortcut there without asking.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Vault "D:\Knowledge\SYNAPSE Vault" -Voice
#>
[CmdletBinding()]
param(
    [string]$Vault = "",
    [switch]$Voice,
    [switch]$Ocr,
    [switch]$NoEmbeddings,
    [switch]$Shortcut
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$VenvDir = Join-Path $Root ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$env:PYTHONUTF8 = "1"

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function Stop-Install([string]$Text) {
    Write-Host ""
    Write-Host $Text -ForegroundColor Red
    exit 1
}

function Get-PythonVersion([string]$Exe, [string[]]$Prefix) {
    # 312 for Python 3.12; 0 when $Exe is not a working Python (for example the Microsoft Store placeholder).
    try {
        $out = & $Exe @Prefix -c "import sys; print(sys.version_info[0] * 100 + sys.version_info[1])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return [int]("$out".Trim()) }
    } catch { }
    return 0
}

function Find-Python {
    $candidates = @(
        @{ Exe = "py"; Prefix = @("-3") },
        @{ Exe = "python"; Prefix = @() },
        @{ Exe = "python3"; Prefix = @() }
    )
    # A per-user install from python.org or winget, even when it is not on PATH.
    $userInstalls = Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe") -ErrorAction SilentlyContinue |
        Sort-Object -Property FullName -Descending
    foreach ($item in $userInstalls) { $candidates += @{ Exe = $item.FullName; Prefix = @() } }

    foreach ($c in $candidates) {
        if (-not (Get-Command $c.Exe -ErrorAction SilentlyContinue)) { continue }
        $version = Get-PythonVersion $c.Exe $c.Prefix
        if ($version -ge 310) { return $c }
        if ($version -gt 0) {
            Write-Host ("Found Python {0}.{1} ({2}), but SYNAPSE needs 3.10 or newer." -f [math]::Floor($version / 100), ($version % 100), $c.Exe)
        }
    }
    return $null
}

Write-Host "SYNAPSE installer" -ForegroundColor Cyan
Write-Host "Folder: $Root"
if ($Root -match 'OneDrive') {
    Write-Host ("This folder is inside OneDrive, which would sync the thousands of files of SYNAPSE's Python " +
        "environment. A folder such as $env:USERPROFILE\SYNAPSE works better.") -ForegroundColor Yellow
    $answer = Read-Host "Continue here anyway? [y/N]"
    if (-not ($answer -match '^\s*(y|yes)\s*$')) { exit 1 }
}

# ---------------------------------------------------------------------------------------- Python
$python = Find-Python
if (-not $python) {
    Write-Host ""
    Write-Host "Python 3.10 or newer was not found on this computer." -ForegroundColor Yellow
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        $answer = Read-Host "Install Python 3.12 for your user account now with winget? It is free, from the Python Software Foundation, and needs no administrator rights. [y/N]"
        if ($answer -match '^\s*(y|yes)\s*$') {
            Write-Step "Installing Python 3.12 with winget"
            winget install --exact --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
            # winget updates PATH for new windows only; read it again for this one.
            $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
            $python = Find-Python
        }
    }
    if (-not $python) {
        Stop-Install ("Install Python 3.12 from https://www.python.org/downloads/windows/ (tick 'Add python.exe to PATH' " +
            "on the first screen), then run this installer again.")
    }
}
$pyExe = $python.Exe
[string[]]$pyPrefix = $python.Prefix
$pyVersion = Get-PythonVersion $pyExe $pyPrefix
Write-Step ("Using Python {0}.{1} ({2})" -f [math]::Floor($pyVersion / 100), ($pyVersion % 100), $pyExe)

# ---------------------------------------------------------------------------------------- environment
if (-not (Test-Path $VenvPython)) {
    Write-Step "Creating a private Python environment in $VenvDir"
    & $pyExe @pyPrefix -m venv $VenvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPython)) { Stop-Install "Could not create the Python environment in $VenvDir." }
}

Write-Step "Installing SYNAPSE and its dependencies (a few minutes the first time)"
& $VenvPython -m pip install --disable-pip-version-check --quiet --upgrade pip
if ($LASTEXITCODE -ne 0) { Stop-Install "Could not update pip. Check your internet connection and run the installer again." }

$extras = @()
if (-not $NoEmbeddings) { $extras += "embeddings" }
if ($Voice) { $extras += "voice" }
if ($Ocr) { $extras += "ocr" }
$spec = "."
if ($extras.Count -gt 0) { $spec = ".[" + ($extras -join ",") + "]" }

Push-Location $Root
try {
    & $VenvPython -m pip install --disable-pip-version-check --upgrade --editable $spec
    $pipExit = $LASTEXITCODE
} finally {
    Pop-Location
}
if ($pipExit -ne 0) { Stop-Install "Installing SYNAPSE failed (see the messages above). Check your internet connection and run the installer again." }

# ---------------------------------------------------------------------------------------- data folder and vault
$configPath = & $VenvPython -m synapse_os config path | Select-Object -Last 1
if ($configPath -and (Test-Path "$configPath")) {
    Write-Step "SYNAPSE is already set up; your settings ($configPath) and vault are kept"
} else {
    if (-not $Vault) { $Vault = Join-Path $env:USERPROFILE "SYNAPSE Vault" }
    Write-Step "Creating SYNAPSE's data folder and a new vault at $Vault"
    & $VenvPython -m synapse_os init --vault $Vault
    if ($LASTEXITCODE -ne 0) {
        Stop-Install ("Setting up the vault failed (see above). To use another folder run: " +
            "powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Vault 'D:\path\to\new folder'")
    }
}

# ---------------------------------------------------------------------------------------- shortcut
$makeShortcut = [bool]$Shortcut
if (-not $makeShortcut) {
    $answer = Read-Host "Put a SYNAPSE shortcut on your desktop? [Y/n]"
    $makeShortcut = -not ($answer -match '^\s*(n|no)\s*$')
}
if ($makeShortcut) {
    try {
        $desktop = [Environment]::GetFolderPath("Desktop")
        $shell = New-Object -ComObject WScript.Shell
        $link = $shell.CreateShortcut((Join-Path $desktop "SYNAPSE.lnk"))
        $link.TargetPath = Join-Path $Root "Start SYNAPSE.cmd"
        $link.WorkingDirectory = $Root
        $icon = Join-Path $Root "synapse_os\static\icons\synapse.ico"
        if (Test-Path $icon) { $link.IconLocation = "$icon,0" }
        $link.Description = "Start SYNAPSE and open the command center"
        $link.Save()
        Write-Host "Desktop shortcut created."
    } catch {
        Write-Host "Could not create the desktop shortcut ($($_.Exception.Message)). Use 'Start SYNAPSE.cmd' instead." -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "SYNAPSE is installed." -ForegroundColor Green
Write-Host ""
Write-Host "  Start it:   double-click 'Start SYNAPSE.cmd' (or the desktop shortcut). Your browser opens the"
Write-Host "              command center and signs in by itself. Keep the SYNAPSE window open while you use it;"
Write-Host "              close it to stop SYNAPSE."
Write-Host "  Obsidian:   open the vault folder with 'Open folder as vault'."
Write-Host "  Commands:   .\synapse.cmd doctor   (hardware check and free local AI model suggestions)"
Write-Host "              .\synapse.cmd pair     (a pairing code for your iPhone)"
Write-Host "  README.md explains free local AI with Ollama, using Claude on your own plan, and iPhone access."
