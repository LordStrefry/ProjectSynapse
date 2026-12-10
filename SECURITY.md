# Security and privacy

SYNAPSE holds a lifetime of personal notes, so it is built to keep them on your computer, to send as little as
possible anywhere else, and to say exactly what it sends. Every rule below is enforced by ordinary code. None
depends on an AI model following instructions.

## What SYNAPSE protects against

| Threat | Protection | Where |
|---|---|---|
| Someone on the internet reaching SYNAPSE | It listens on 127.0.0.1 only. Other devices come in through `tailscale serve`, inside your private network. Listening on other interfaces needs `--yes` and prints a warning. SYNAPSE never runs `tailscale funnel`, and Settings and `synapse remote` show **Exposed** if Funnel is on. | `cli_server.py`, `remote.py` |
| A spoofed Tailscale address | Only this computer's own tailnet name, as `tailscale status` reports it, is added to the allowed host names, and only while Tailscale is connected (`server.trust_tailscale_name`, on by default). Other `*.ts.net` names are refused. Host-name checks never run a command during a request: they use the last result, refreshed every 2 minutes. | `remote.py`, `server/security.py` |
| Forged proxy headers | `X-Forwarded-Host` and `X-Forwarded-Proto` are believed only from a loopback peer (Tailscale Serve runs on this computer), and the forwarded name must itself be allowed. A loopback connection is never treated as signed in: devices behind Serve still need a paired token. The forwarded client address is only displayed. | `server/security.py`, `server/deps.py` |
| A web page in your browser attacking SYNAPSE (CSRF, DNS rebinding) | Requests for host names SYNAPSE was not configured for are refused. A state-changing request needs a bearer token or the `X-SYNAPSE` header, which cross-site forms cannot send. A mismatched `Origin` is refused. | `server/security.py` |
| An unknown device | Every API request needs a device token (an HttpOnly, SameSite=Strict cookie, or a bearer token). Tokens are stored only as SHA-256 hashes, expire after 90 days and can be revoked one by one or all at once. | `server/auth.py` |
| Guessing a pairing code | Codes are single-use and expire in 10 minutes. Phone codes are 8 characters from a 32-character alphabet (2⁴⁰ possibilities). After 12 failures in 10 minutes, pairing locks for 15 minutes and every outstanding code is cancelled. | `server/auth.py` |
| A phone doing too much | Devices get scopes: read, write, ask and voice. Settings, devices, backups, the activity log and permanent deletion need **admin**, which only this computer's sign-in has by default. | `server/auth.py`, routes |
| Path traversal and unsafe file names | Every vault path is resolved inside the vault. `..`, absolute paths, NUL bytes, Windows reserved names and symlink escapes are rejected. | `vault/fs.py` |
| Overwriting your edits | Writes carry the hash of the version that was read; a file that changed on disk is never overwritten. Earlier versions are kept in history, and deletions go to a trash. | `vault/fs.py` |
| Interrupted writes and crashes | Temporary file, fsync, atomic replace. Stale temporary files are cleaned on start. The database can be rebuilt from the vault. | `vault/fs.py`, `vault/indexer.py` |
| Prompt injection from documents and web pages | External text is scored for instruction-like patterns, flagged, and always passed to models wrapped as untrusted data. It never chooses tools, recipients, privacy or cost settings. | `sentinel.py`, `assistant/pipeline.py` |
| Malicious or huge uploads | Size limits on every request body, including chunked ones. XML is parsed with `defusedxml`. Office files are read as data, never executed. | `server/security.py`, `ingest/` |
| Cross-site scripting from note content | Markdown is rendered and then sanitised with DOMPurify. The Content-Security-Policy forbids inline scripts, framing and outside resources. | `web/src/lib/markdown.ts`, `server/security.py` |
| Unapproved charges | Zero-cost mode, on by default, blocks every provider that bills per use. Claude Code is treated as free only when `claude auth status` reports a subscription sign-in, and a daily call cap protects the plan's allowance. Changes that can cost money need `--yes`. | `sentinel.py`, `ai/router.py` |
| Leaking private data to AI providers | Each note has a privacy class. Notes above your "external AI" ceiling are never sent to an outside provider. A scanner blocks likely identifiers (medical record numbers, US social security numbers, card numbers, keys) unless you approve that one request. | `sentinel.py` |
| Credentials in notes or code | API keys live in Windows Credential Manager or macOS Keychain (`synapse secret`). They are never written to the vault, the settings file or the repository. | `secrets.py` |
| Abusing research sources | The research client honours robots.txt and each service's rate limits, and never bypasses paywalls or sign-ins. It identifies itself as SYNAPSE and adds a contact email only if you set `privacy.contact_email`. | `research/http.py` |

## Privacy classes

| Class | May go to an external AI provider? | In exports? |
|---|---|---|
| public | Yes | Yes |
| personal (default for notes) | Yes, if you enabled that provider | Yes |
| private (default for uploads) | Only with approval for that request | Yes |
| academic-confidential | No: processed on this computer only | Yes |
| restricted | No | Not unless you ask |

Uploads in which the scanner finds likely identifiers are raised to a stricter class automatically.

**Regulated data does not belong in SYNAPSE.** Do not put in protected health information, identifiable research
participant data, confidential institutional records or other regulated datasets. Storing data on your own
computer does **not** by itself make SYNAPSE compliant with HIPAA, an IRB protocol or institutional policy, and
SYNAPSE does not claim to be.

## Transparency

- **Settings → Outbound activity** lists every research request and every call to an outside AI provider. For
  each it shows the destination, purpose, query and size; blocked attempts are listed with the reason.
- Every answer states which provider wrote it, where it ran, and what it cost.
- An **audit log** records security-relevant actions: pairing, sign-outs, deletions, setting changes and
  approvals. It is available through `/api/audit` (admin).

## Voice

Nothing listens continuously. Audio is recorded only while you hold the talk button. It is transcribed on this
computer and deleted immediately, unless you turn on `privacy.keep_audio`.

Browser speech recognition is never chosen automatically, because Chrome sends audio to Google and Safari may
send it to Apple.

## Private conversations

A private conversation is not written to the vault, the memory index or the graph, and its messages are not
stored. Questions queued privately on the phone leave nothing behind once answered.

## Deletion and backups

| Action | What is removed | What remains |
|---|---|---|
| **Forget** a note | The file (moved to SYNAPSE's trash) and every derived record: search rows, vectors, graph links, claims, memories, review items, and the messages of a conversation | Its trash copy (for `vault.trash_days`), its version history, and copies inside existing backup snapshots until they leave the retention window |
| **Delete permanently** (admin only) | All of the above, plus its version history, its trash copies and **its copies inside every backup snapshot** | An audit entry with the note's id only, no content |

- **Backups:** automatic local snapshots are on by default. Retention keeps every snapshot from the last few
  hours, then one per day for a week, one per week and one per month (`backup.keep_*`). Snapshots you mark
  *keep* are never pruned.
- **Purging:** permanent deletion rewrites the affected snapshots. If a backup is running, the purge is queued
  and done before the next backup.
- **Copies outside SYNAPSE:** archives you copied somewhere yourself, and copies made by a sync service such as
  iCloud or git history, are outside SYNAPSE's reach. Delete those yourself.

## Known limits

- **Web-page ingestion has a DNS-rebinding window.** It checks the address of every redirect, but a DNS answer
  could change between that check and the connection.
- **Backups are not encrypted** and live on the same disk. Store archives somewhere safe; passphrase encryption is
  on the roadmap.
- **Export redaction is incomplete.** It replaces links to excluded notes, but cannot catch a restricted title
  written in plain prose in another note.
- **Disk access means full access.** Anyone who can sign in to your Windows account can read the vault and the
  data folder. Use Windows sign-in and BitLocker device encryption to protect them.

## Reporting a problem

This is a personal project. Write security findings into `KNOWN_ISSUES.md` (or tell the maintainer directly)
rather than in a public issue.
