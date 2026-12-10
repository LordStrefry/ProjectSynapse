# Dependencies

All dependencies are free and open source; none needs a paid account. Versions are those installed in the build
environment on 2026-12-10; `pyproject.toml` and `web/package.json` give the accepted ranges.

## Python (installed into `.venv` by the installer)

| Package | Version | Licence | Used for |
|---|---|---|---|
| fastapi | 0.166 | MIT | Web API |
| uvicorn | 0.56 | BSD-3-Clause | Web server |
| pydantic | 2.14 | MIT | Settings and request validation |
| httpx | 0.29 | BSD-3-Clause | Research requests, Ollama |
| PyYAML | 6.0 | MIT | Note frontmatter |
| watchdog | 7.1 | Apache-2.0 | Watching the vault for edits |
| numpy | 2.5 | BSD-3-Clause | Vector search |
| python-multipart | 0.0.34 | Apache-2.0 | Uploads |
| pypdf | 7.3 | BSD-3-Clause | PDF text |
| python-docx, openpyxl, python-pptx | 1.2, 3.1, 1.0 | MIT | Word, Excel, PowerPoint |
| beautifulsoup4 | 4.15 | MIT | Web pages and HTML |
| networkx | 3.7 | BSD-3-Clause | Graph analysis |
| defusedxml | 0.7 | PSF | Safe XML parsing (PubMed, arXiv, Office files) |
| keyring | 25.7 | MIT | API keys in Windows Credential Manager / macOS Keychain |
| mcp | 2.3 | MIT | The MCP server Claude Desktop and Claude Code connect to |

### Optional extras

| Extra | Package | Licence | Used for |
|---|---|---|---|
| `embeddings` (installed by default) | model2vec | MIT | Small local model for meaning-based search; downloads about 30 MB on first use |
| `voice` | faster-whisper (with CTranslate2) | MIT | Local speech recognition; the Whisper model (MIT) is downloaded with `synapse voice setup` |
| `ocr` | pytesseract, Pillow | Apache-2.0, MIT-CMU | Text recognition for scanned documents; also needs the Tesseract program |
| `stats` | scipy | BSD-3-Clause | Running the saved Python code of analyses |
| `claude-api` | anthropic | MIT | The optional, metered Claude API provider. Off by default and blocked in zero-cost mode. |
| `dev` | pytest, ruff, reportlab, scipy, statsmodels | MIT / BSD | Tests; SciPy and statsmodels serve as independent checks of the calculators |

## Web app (`web/`, built into `synapse_os/static`)

The built app is committed, so users need neither Node.js nor these packages.

| Package | Version | Licence | Used for |
|---|---|---|---|
| react, react-dom | 19.3 | MIT | Interface |
| sigma | 4.0 | MIT | WebGL graph rendering |
| graphology, graphology-layout-forceatlas2 | 0.26, 0.10 | MIT | Graph model and layout (in a web worker) |
| marked | 18.4 | MIT | Markdown rendering |
| dompurify | 3.5 | MPL-2.0 or Apache-2.0 | Sanitising rendered Markdown |
| idb-keyval | 6.3 | Apache-2.0 | Offline storage on the phone |
| qrcode-generator | 2.0 | MIT | Pairing QR codes |
| vite, @vitejs/plugin-react | 8.4, 6.3 | MIT | Build (development only) |
| typescript | 7.0 | Apache-2.0 | Type checking (development only) |
| vitest, jsdom | 5.1, 31.0 | MIT | Unit tests (development only) |

The browser smoke test also uses Playwright (Apache-2.0), which is not a project dependency; install it only to
run `npm run smoke`.

## Programs SYNAPSE can use, installed separately and all optional

| Program | Licence | Used for |
|---|---|---|
| Python 3.10+ | PSF | Required: runs SYNAPSE |
| [Ollama](https://ollama.com) | MIT | Local language models. The models have their own licences, which `synapse doctor` does not check. |
| Claude Code, Claude Desktop | Proprietary (Anthropic), used under your own Claude plan | Claude as a provider, or Claude using SYNAPSE over MCP |
| [Tailscale](https://tailscale.com) | Client BSD-3-Clause; free personal plan | Private network for the iPhone |
| Tesseract | Apache-2.0 | OCR |
| Piper | MIT (original releases) / GPL-3.0 (newer `piper1-gpl`) | Local text-to-speech, run as a separate program and not bundled |
| ffmpeg | LGPL/GPL | Audio conversion for voice, run as a separate program |
| Git | GPL-2.0 | Optional version history for the vault |
| Obsidian | Proprietary, free for personal use | Reading and editing the vault |

## Network services contacted, only when you research or ingest a web address

- **Research sources:** PubMed (NCBI E-utilities), Europe PMC, OpenAlex, Crossref, arXiv, Semantic Scholar,
  ClinicalTrials.gov, Wikipedia and openFDA.
- **Your own pages:** any web page you ingest.
- **Logging:** every request is logged locally (Settings → Outbound activity) and respects robots.txt and each
  service's rate limits.
- **Model downloads:** model2vec and Whisper models come from Hugging Face, once, when those features are first
  used.
