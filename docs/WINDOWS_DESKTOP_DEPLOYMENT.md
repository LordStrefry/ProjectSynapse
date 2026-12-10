# SYNAPSE Windows desktop development release

Application baseline `e98e2019f3b15ea413637b846c4c25fe805f31bd`.
Target desktop: Windows 11 x64, Ryzen 7 9800X3D, RTX 4080 16 GB, 32 GB RAM, Ollama installed.
The branch is `release/windows-desktop-dev`. This trial binds to IPv4 loopback on port 8770 and
uses the installed Ollama service on port 11434. It uses an isolated data home and browser origin.
The app identifies itself as version 0.1.0. Use the release commit or archive checksum to identify
this specific development build.

## 1. Install a fresh trial

Extract the approved source ZIP or check out the approved Git branch into a new folder, for example
`C:\Synapse\windows-desktop-dev`. The release includes the compiled web interface. You need Windows
PowerShell, Python 3.12 x64 for the recommended setup, and access to the Python dependency index
during installation. Run as your regular desktop user. Keep app and data folders outside folders
that are actively synchronized.

Open PowerShell in the extracted app folder. If you have an existing SYNAPSE installation and want
to carry it forward, follow section 2 before invoking the installer.

```powershell
$env:SYNAPSE_HOME = Join-Path $env:LOCALAPPDATA 'SYNAPSE-Desktop-Dev'
$TrialVault = Join-Path $env:USERPROFILE 'SYNAPSE Desktop Dev Vault'
Remove-Item Env:SYNAPSE_VAULT, Env:SYNAPSE_PORT -ErrorAction SilentlyContinue
if ((Test-Path -LiteralPath $env:SYNAPSE_HOME) -or (Test-Path -LiteralPath $TrialVault)) {
    throw 'Trial paths already exist. Check their contents or choose unused paths before a fresh install.'
}
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Vault $TrialVault -NoEmbeddings
if ($LASTEXITCODE -ne 0) { throw 'SYNAPSE install stopped.' }
```

Answer **n** to the desktop shortcut prompt for this isolated trial. If offered to install Python,
review the installer prompt and either accept the per-user Python installation or install Python
3.12 from python.org yourself. Keep using this PowerShell session or set `SYNAPSE_HOME` explicitly
in each new one. A default shortcut started outside this session uses the standard home.

`-NoEmbeddings` avoids an optional static-model installation for the first pass. Book search uses
the existing page index. The first run can verify both extractive quotes and local Ollama
generation with this setup.

## 2. Carry forward an existing installation

Before starting, identify the **existing app folder**, **SYNAPSE home**, and **vault root**. The old
home is commonly `%LOCALAPPDATA%\SYNAPSE` or the value of `SYNAPSE_HOME` used by the old launcher.
Read its existing `config.json` directly for `vault.path` and `backup.directory`. Honor any
`SYNAPSE_VAULT` override in the old launcher. Record the original settings and launch command.

1. Stop the old SYNAPSE server, any SYNAPSE MCP sessions and background workers. Close Obsidian
   and pause anything writing to the vault for the duration of the copy.
2. Keep the old application folder and virtual environment intact. Make a cold copy of the
   **entire** home and vault to the new trial paths below. The full home includes SQLite and its
   sidecar files, settings, catalog, and managed library originals. Keep independently referenced
   originals at their recorded paths; use the same account for the trial. If anything lives behind
   a junction or in an external store, account for it separately before proceeding. Historical
   backups in an external backup directory remain in place.
3. Edit the **copied** configuration before opening it with any candidate command. An installer
   step opens the selected database and can migrate it. The old home and vault are the rollback
   pair; keep them out of the candidate command environment.

Run from the new app folder. Replace both example paths with verified paths.

```powershell
$OldHome = 'C:\path\to\existing-SYNAPSE-home'
$OldVault = 'C:\path\to\existing-SYNAPSE-vault'
$env:SYNAPSE_HOME = Join-Path $env:LOCALAPPDATA 'SYNAPSE-Desktop-Dev'
$TrialVault = Join-Path $env:USERPROFILE 'SYNAPSE Desktop Dev Vault'
Remove-Item Env:SYNAPSE_VAULT, Env:SYNAPSE_PORT -ErrorAction SilentlyContinue

if (!(Test-Path -LiteralPath (Join-Path $OldHome 'config.json') -PathType Leaf) -or
    !(Test-Path -LiteralPath $OldVault -PathType Container)) {
    throw 'Check the previous home and vault paths.'
}
if ((Test-Path -LiteralPath $env:SYNAPSE_HOME) -or (Test-Path -LiteralPath $TrialVault)) {
    throw 'Use unused trial destinations.'
}
# Confirm the destinations are outside both source trees before copying.
robocopy $OldHome $env:SYNAPSE_HOME /E /XJ /R:1 /W:1
if ($LASTEXITCODE -ge 8) { throw 'Home copy failed. Keep the previous installation in place.' }
robocopy $OldVault $TrialVault /E /XJ /R:1 /W:1
if ($LASTEXITCODE -ge 8) { throw 'Vault copy failed. Keep the previous installation in place.' }

$TrialConfig = Join-Path $env:SYNAPSE_HOME 'config.json'
$cfg = Get-Content -LiteralPath $TrialConfig -Raw -Encoding UTF8 | ConvertFrom-Json
$cfg.vault.path = $TrialVault
$cfg.backup.directory = Join-Path $env:SYNAPSE_HOME 'backups'
$cfg.server.host = '127.0.0.1'
$cfg.server | Add-Member -NotePropertyName public_base_url -NotePropertyValue $null -Force
$cfg.server | Add-Member -NotePropertyName allowed_hosts -NotePropertyValue @() -Force
$cfg.server | Add-Member -NotePropertyName trust_tailscale_name -NotePropertyValue $false -Force
[System.IO.File]::WriteAllText($TrialConfig, ($cfg | ConvertTo-Json -Depth 40),
    ([System.Text.UTF8Encoding]::new($false)))

powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -NoEmbeddings
if ($LASTEXITCODE -ne 0) { throw 'SYNAPSE install stopped.' }
```

Use the candidate for new work only after validation. The trial diverges from the old vault as
soon as writes resume. Keep the old folders until you have explicitly decided how to preserve or
reconcile newer trial work.

## 3. Configure and start desktop-only

In the same PowerShell session, confirm the path before changing settings. These commands persist
settings only in the selected trial home. If a command fails, resolve it before starting.

```powershell
.\synapse.cmd config path
.\synapse.cmd config set server.host 127.0.0.1
.\synapse.cmd config set server.port 8770
.\synapse.cmd config set server.public_base_url null
.\synapse.cmd config set server.allowed_hosts '[]'
.\synapse.cmd config set server.trust_tailscale_name false
.\synapse.cmd config set research.auto_research false
.\synapse.cmd config set nocturne.enabled false
.\synapse.cmd config set providers.claude_code.enabled false
.\synapse.cmd config set providers.anthropic_api.enabled false
.\synapse.cmd config set providers.openai_compat.enabled false
.\synapse.cmd config set cost.zero_cost_mode true
.\synapse.cmd config set providers.ollama.base_url http://127.0.0.1:11434
.\synapse.cmd start --host 127.0.0.1 --port 8770 --no-browser
```

Paste the printed one-time sign-in URL into a local Edge or Chrome window. Keep the terminal
open. In another PowerShell window check liveness and the listener addresses:

```powershell
Invoke-RestMethod http://127.0.0.1:8770/api/health
Get-NetTCPConnection -State Listen -LocalPort 8770,11434 |
    Select-Object LocalAddress,LocalPort,OwningProcess
```

Health should return `ok: true`. Confirm each listener is loopback (`127.0.0.1` or `::1`).
If Ollama is already listening on another interface, correct its local configuration before
continuing with the desktop-only trial. Leave network setup and firewall exceptions out of
this deployment. Keep the sign-in URL private.

## 4. Select a local Ollama model and prove GPU use

On the desktop, open Ollama and run:

```powershell
ollama --version
ollama list
(Invoke-RestMethod http://127.0.0.1:11434/api/tags).models | Select-Object name,size
.\synapse.cmd doctor
```

Choose an exact **downloaded local chat model** tag from `ollama list`. Use a 7–8B quantized model
if one is already installed for the first pass on 16 GB VRAM. Avoid cloud-backed tags and
embedding-only models. If none fits, use the model recommendation from `doctor` as a starting
point and download a quantized local model before the offline acceptance check. No particular tag
or quantization is assumed present.

Stop SYNAPSE with Ctrl+C. In the same session, configure the tag and restart:

```powershell
$Model = 'REPLACE-WITH-EXACT-LOCAL-CHAT-TAG'
ollama show $Model
.\synapse.cmd config set providers.ollama.enabled true
.\synapse.cmd config set providers.ollama.chat_model $Model
.\synapse.cmd config set providers.ollama.light_model $Model
.\synapse.cmd config set providers.ollama.num_ctx 4096
.\synapse.cmd start --host 127.0.0.1 --port 8770 --no-browser
```

Start an Ask or the textbook test below, and check the other PowerShell window during generation:

```powershell
ollama ps
nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv -l 1
```

Record the exact running model and the `PROCESSOR` column. `100% GPU` indicates full GPU placement
for the loaded model; a CPU/GPU split is partial offload. Corroborate using the RTX 4080's dedicated
VRAM and activity while it generates. Windows WDDM can omit per-process memory from `nvidia-smi`;
the `ollama ps` placement field is the primary check. Verify the SYNAPSE answer itself identifies
Ollama and the intended model. A model listed in `ollama list` or reachable through `doctor` proves
availability only. After installation and model download, a short repeat with internet disconnected
can corroborate local inference with the installed weights.

## 5. Import the approximately 383 MB PDF and evaluate citations

Run the CLI on the desktop that holds the PDF. Keep the SYNAPSE server window running. In a second
PowerShell in the **candidate app folder**, select the same home:

```powershell
$env:SYNAPSE_HOME = Join-Path $env:LOCALAPPDATA 'SYNAPSE-Desktop-Dev'
Remove-Item Env:SYNAPSE_VAULT, Env:SYNAPSE_PORT -ErrorAction SilentlyContinue
$Book = 'C:\Books\OpenStax Biology 2e.pdf'
Get-Item -LiteralPath $Book | Select-Object Name,Length
Get-FileHash -LiteralPath $Book -Algorithm SHA256
.\synapse.cmd library import $Book --reference
$BookId = 'REPLACE-WITH-PRINTED-BOOK-ID'
.\synapse.cmd library status $BookId
```

Reference mode reads the original at its current path. Keep that file in place and preserve your
own copy separately. If the file is already present through ordinary import and has no library
entry, repeat with `--reference --index-existing` to preserve its prior note and add the page index.
This CLI path avoids the legacy 200 MiB browser upload cap. The configured 4 GiB file limit is
an admission limit; indexing capacity for your real file is part of this test.

Wait for **Ready**. Record processed pages, searchable pages, blank pages and errors. Check several
pages in the original PDF against its printed page labels. In the browser open **Ask → Question
options → Evidence**, pick this book, and ask:

> How does ATP couple energy-releasing reactions to energy-requiring cellular processes, and what role do enzymes play?

Optional replay using the same selected-book path:

```powershell
.\synapse.cmd ask --book $BookId 'How does ATP couple energy-releasing reactions to energy-requiring cellular processes, and what role do enzymes play?' --json
```

Inspect the answer provider and model, then open every inline citation. For each substantive claim,
compare the **exact cited passage** with the claim, including direction, scope and qualifiers.
Cross-check printed label and physical page in the original PDF. Mark each claim **supported,
partial, contradicted, or unsupported**, and record the citation and reason. A valid citation link
or matching topic does not demonstrate support by itself. The primary gate passes only when
Ollama generates the answer, external research is off, the scope contains only the selected book,
and every substantive claim is supported by its attached citation. An answer made from quoted
passages is a useful fallback and a separate check. Also ask an unrelated question with no support
in the book. Expect an evidence gap; unrelated notes, chat history and outside sources should
not appear as supporting evidence.

## 6. Windows checklist

| Check | Record |
| --- | --- |
| Release and installation | Commit or ZIP checksum, Windows and Python versions, installer result |
| Paths and startup | Actual trial home/vault, health response, loopback addresses, browser sign-in |
| Upgrade if applicable | Cold-copy inputs, representative note ID and text, retained library/notes, old home unchanged |
| Local Ollama and GPU | Versions, tag and quantization, context, provider report, `ollama ps` placement, measured RTX 4080 activity |
| PDF pipeline | File digest and length, book ID, page totals/failures, elapsed import time |
| Citation acceptance | Exact question, book-only mode, model used, one verdict per claim, unrelated-question check |
| Rollback rehearsal | Trial stopped, old folder/home/vault restored to use, health and previous note verified |
| Outstanding issues | Observed result, exact failing step and sanitized diagnostic |

Record pass, fail or blocked for each. Use [the COMMAND acceptance note](../.command/notes/task/windows-desktop-validation.md).
Keep book bytes, personal paths, sign-in links and full private transcripts out of any report you share.

## 7. Troubleshoot

| Symptom | Check and recover |
| --- | --- |
| Installer can't find Python or pip fails | Run `py -3.12 --version`. Use per-user Python 3.12 x64 and verify package-index access. Run the existing installer in the candidate folder. No app data reset is required. |
| Unexpected home or vault | Stop immediately. In the intended window verify `$env:SYNAPSE_HOME`, remove stale `SYNAPSE_VAULT` and `SYNAPSE_PORT`, then inspect the copied config. Avoid candidate commands in a shell pointing at the old installation. |
| Port in use or browser pairing expired | Check the listening PID and use an unused local port consistently in commands and browser. Keep old and candidate origins separate. Obtain a fresh link by restarting the candidate after stopping it with Ctrl+C. |
| Ollama reachable, but answer is extractive | Check the exact installed chat and light tags, the loopback base URL, and model error/availability from `doctor` and the answer details. Restart SYNAPSE after configuration changes. |
| GPU offload is partial or generation fails | Check driver, free dedicated VRAM and `ollama ps`. Close other GPU-heavy apps and try a smaller quantized chat model or a smaller `providers.ollama.num_ctx` such as 2048. A smaller context can reduce synthesis quality, so repeat citation acceptance. |
| PDF queued or paused | Keep the server awake. Read `library status` and the associated import task in Research Queue for the resource gate or approval. Verify free disk space and that the reference remains readable. |
| PDF ready with missing text | Compare status counters with physical pages, especially for scanned pages. CLI reference import handles born-digital PDFs directly. OCR is optional and requires additional local dependencies. If citations resolve to wrong pages or lack support, capture the counterexample and fail the acceptance gate. |
| Need diagnostic output | Restart the candidate with `--verbose` only as needed. Keep pairing fragments and personal text out of shared logs. |

## 8. Roll back

1. Stop the candidate server and any candidate MCP sessions with Ctrl+C. Preserve its folders and
   outputs for diagnosis. Do not copy its migrated database over the previous home.
2. Start a fresh PowerShell in the **previous** app folder. Select the previous `SYNAPSE_HOME` and
   restore that launcher's original vault override if it had one. Confirm against the previous
   config file before running the old application. Use the original loopback port.
3. Verify previous health and open a known old note. If a fresh install had no prior SYNAPSE, stop
   the candidate and keep its folders until you decide whether to remove them.
4. Keep work written since the trial copy in the candidate vault. Reconcile selected Markdown
   changes deliberately after checking for conflicts. The cold trial isolation is the rollback
   mechanism for this build. The built-in backup alone does not capture the full separate library
   catalog and managed originals.
