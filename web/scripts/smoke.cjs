#!/usr/bin/env node
// Browser smoke test for SYNAPSE.
//
// Starts a fresh SYNAPSE with a temporary home and vault, signs in with the link `synapse start`
// prints, and checks the main screens in a real browser (Chromium through Playwright):
// dashboard numbers, creating a note, an edit made on disk appearing in the open note, search,
// a question answered from your own notes, the graph, discoveries and the device list.
//
//   cd web && npm run smoke
//
// Needs Playwright with Chromium, a development tool SYNAPSE itself does not use. If
// `require("playwright")` fails, install it once: npm install --no-save playwright && npx playwright install chromium
//
// Environment:
//   SYNAPSE_PYTHON  the Python that has SYNAPSE installed
//                   (default: ../.venv/bin/python, or ..\.venv\Scripts\python.exe on Windows)
//   KEEP=1          keep the temporary folder (its path is printed) to look at the vault afterwards
//   HEADED=1        show the browser window
//
// External research is switched off for the question, so the test needs no internet connection,
// asks no outside service anything and costs nothing.

const { spawn, spawnSync } = require("child_process");
const fs = require("fs");
const net = require("net");
const os = require("os");
const path = require("path");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  console.error("Playwright is not installed. Run: npm install --no-save playwright && npx playwright install chromium");
  process.exit(2);
}

const ROOT = path.resolve(__dirname, "..", "..");
const PYTHON =
  process.env.SYNAPSE_PYTHON ||
  (process.platform === "win32" ? path.join(ROOT, ".venv", "Scripts", "python.exe") : path.join(ROOT, ".venv", "bin", "python"));
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), "synapse-smoke-"));
const HOME = path.join(TMP, "home");
const VAULT = path.join(TMP, "vault");
const TITLE = "Smoke Test Concept";
const DISK_MARK = "This sentence was added on disk.";

const results = [];
let server = null;
let browser = null;

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once("error", reject);
    s.listen(0, "127.0.0.1", () => {
      const { port } = s.address();
      s.close(() => resolve(port));
    });
  });
}

let page = null;
let serverOutput = () => "";
let noteId = "";
// Requests the test makes on purpose that must fail (the browser logs every failed request as a console error).
const expectedFailures = new Set();

async function check(name, fn) {
  const t0 = Date.now();
  try {
    const detail = await fn();
    results.push({ name, ok: true });
    console.log(`  ok    ${name}${detail ? ` (${detail})` : ""}  ${((Date.now() - t0) / 1000).toFixed(1)}s`);
    return true;
  } catch (err) {
    results.push({ name, ok: false });
    console.log(`  FAIL  ${name}: ${String(err && err.message ? err.message : err).split("\n")[0]}`);
    if (page) {
      const shot = path.join(TMP, `failure-${results.length}.png`);
      await page.screenshot({ path: shot }).catch(() => {});
      const text = await page.locator("body").innerText().catch(() => "");
      console.log(`        at ${page.url()}\n        screenshot: ${shot}\n        page text: ${text.replace(/\s+/g, " ").slice(0, 300)}`);
      process.env.KEEP = "1";
    }
    return false;
  }
}

function findNoteFile(dir, title) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name.startsWith(".")) continue;
      const found = findNoteFile(p, title);
      if (found) return found;
    } else if (entry.name.endsWith(".md") && fs.readFileSync(p, "utf8").includes(`title: ${title}`)) {
      return p;
    }
  }
  return null;
}

async function main() {
  console.log(`SYNAPSE browser smoke test\n  python: ${PYTHON}\n  temporary folder: ${TMP}\n`);
  if (!fs.existsSync(PYTHON)) throw new Error(`No Python at ${PYTHON}. Install SYNAPSE first or set SYNAPSE_PYTHON.`);

  const init = spawnSync(PYTHON, ["-m", "synapse_os", "--home", HOME, "init", "--vault", VAULT], { cwd: ROOT, encoding: "utf8" });
  if (init.status !== 0) throw new Error(`synapse init failed:\n${init.stdout}\n${init.stderr}`);
  // One flag in the review center, as the research engine would raise it, so the review screen has something to decide.
  const seed = spawnSync(PYTHON, ["-c", [
    "import sys",
    "from synapse_os.app import Synapse",
    "app = Synapse(sys.argv[1])",
    "app.review.add('open-question', 'Smoke test flag', 'Raised by the smoke test to check the review center.',",
    "               dedupe_key='smoke:flag', origin='system')",
  ].join("\n"), HOME], { cwd: ROOT, encoding: "utf8" });
  if (seed.status !== 0) throw new Error(`could not add the review item:\n${seed.stdout}\n${seed.stderr}`);

  const graphFixtures = path.join(VAULT, "01 - Knowledge");
  fs.writeFileSync(path.join(graphFixtures, "Atlas Target.md"),
    "---\ntype: concept\n---\n# Atlas Target\n## Relationships\n" +
    "- caused_by:: [[Atlas Origin]] [status:: proposed] [by:: ai] [evidence:: Bench annotation] [sources:: Atlas source]\n");
  fs.writeFileSync(path.join(graphFixtures, "Atlas Origin.md"), "---\ntype: concept\n---\n# Atlas Origin\n");
  fs.writeFileSync(path.join(graphFixtures, "Atlas source.md"), "---\ntype: source\n---\n# Atlas source\n");

  const port = await freePort();
  server = spawn(PYTHON, ["-m", "synapse_os", "--home", HOME, "start", "--no-browser", "--port", String(port)], {
    cwd: ROOT,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  server.stdout.on("data", (d) => (output += d));
  server.stderr.on("data", (d) => (output += d));
  serverOutput = () => output;
  const link = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`SYNAPSE did not print a sign-in link within 120 s:\n${output}`)), 120000);
    const poll = setInterval(() => {
      const m = output.match(/http:\/\/127\.0\.0\.1:\d+\/#pair=[\w-]+/);
      if (m) {
        clearInterval(poll);
        clearTimeout(timer);
        resolve(m[0]);
      }
    }, 200);
    server.once("exit", (code) => {
      clearInterval(poll);
      clearTimeout(timer);
      reject(new Error(`SYNAPSE exited with code ${code}:\n${output}`));
    });
  });
  const base = `http://127.0.0.1:${port}`;
  // The link is printed just before the web server starts listening.
  for (let waited = 0; ; waited += 250) {
    try {
      if ((await fetch(`${base}/api/health`)).ok) break;
    } catch {
      /* not listening yet */
    }
    if (server.exitCode !== null) throw new Error(`SYNAPSE exited with code ${server.exitCode}:\n${output}`);
    if (waited > 60000) throw new Error(`SYNAPSE did not answer on ${base} within 60 s:\n${output}`);
    await new Promise((r) => setTimeout(r, 250));
  }

  browser = await chromium.launch({ headless: !process.env.HEADED });
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  page = await context.newPage();
  const problems = [];
  page.on("pageerror", (e) => problems.push(`page error: ${e.message}`));
  page.on("console", (m) => {
    // Headless Chromium draws WebGL in software and warns about it; that is not an app problem.
    if (m.type() !== "error" || /GPU stall|WebGL|GL Driver/i.test(m.text())) return;
    const where = m.location() && m.location().url ? ` (${m.location().url})` : "";
    if (expectedFailures.has(m.location() && m.location().url)) return;
    problems.push(`console error: ${m.text().slice(0, 300)}${where}`);
  });
  page.on("response", (r) => {
    if (r.status() >= 500) problems.push(`server error ${r.status()}: ${r.request().method()} ${r.url()}`);
  });
  const api = (p) => page.evaluate(async (url) => (await fetch(url)).json(), base + p);

  const signedIn = await check("sign in with the start-up link", async () => {
    await page.goto(link);
    await page.locator(".stat .stat-value").first().waitFor({ timeout: 30000 });
    if (page.url().includes("pair=")) throw new Error("the sign-in token is still in the address bar");
  });
  if (!signedIn) throw new Error("Not signed in, so the other checks were not run.");

  await check("dashboard shows the real number of notes", async () => {
    // The tile counts your notes; SYNAPSE's own pages (type "system", such as the Command Center) are left out.
    const { knowledge } = await api("/api/status");
    const expected = knowledge.notes - (knowledge.notes_by_type.system || 0);
    const tile = page.locator(".stat", { has: page.locator(".stat-label", { hasText: /^Notes$/ }) });
    const shown = (await tile.locator(".stat-value").innerText()).replace(/[^\d]/g, "");
    if (shown !== String(expected)) throw new Error(`tile shows ${shown}, the server counts ${expected}`);
    return `${shown} of ${knowledge.notes} files are your notes`;
  });

  await check("create a note", async () => {
    await page.goto(base + "/notes");
    await page.getByRole("button", { name: "New note" }).click();
    const dialog = page.locator("form.form");
    await dialog.locator("label.field", { hasText: "Title" }).locator("input").fill(TITLE);
    await dialog.locator("textarea").fill("A note made by the browser smoke test. It mentions dengue virus and vaccines.");
    await page.getByRole("button", { name: "Create note" }).click();
    await page.locator("h1", { hasText: TITLE }).waitFor({ timeout: 20000 });
    noteId = decodeURIComponent(new URL(page.url()).pathname.split("/").pop());
    if (!noteId) throw new Error(`unexpected address after creating the note: ${page.url()}`);
    return noteId;
  });

  await check("an edit made on disk appears in the open note", async () => {
    const file = findNoteFile(VAULT, TITLE);
    if (!file) throw new Error("the note's Markdown file was not found in the vault");
    fs.appendFileSync(file, `\n${DISK_MARK}\n`);
    await page.locator(".note-main .md", { hasText: DISK_MARK }).waitFor({ timeout: 20000 });
    return path.relative(VAULT, file);
  });

  await check("search finds the note", async () => {
    await page.goto(base + "/notes");
    await page.getByLabel("Search notes").fill("smoke test concept");
    await page.locator("main a", { hasText: TITLE }).first().waitFor({ timeout: 15000 });
  });

  await check("answer a question from your own notes, at no charge", async () => {
    await page.goto(base + "/chat");
    await page.getByLabel("Question options").click();
    await page.locator('[aria-label="External research"] button', { hasText: /^Off$/ }).click();
    await page.getByLabel("Your question", { exact: true }).fill(`What do I know about ${TITLE}?`);
    await page.getByRole("button", { name: "Send" }).click();
    await page.waitForURL(/\/chat\/cnv_/, { timeout: 60000 });
    await page.getByText(/no charge/i).first().waitFor({ timeout: 90000 });
    const { conversations } = await api("/api/conversations?limit=5");
    if (!conversations.length) throw new Error("the conversation was not saved");
  });

  await check("the graph draws and finds the note", async () => {
    await page.goto(base + "/graph");
    await page.locator(".graph-page canvas").first().waitFor({ timeout: 30000 });
    await page.getByLabel("Find a note").fill(TITLE);
    await page.keyboard.press("Enter");
    await page.locator('[aria-label="Selected note"]', { hasText: TITLE }).waitFor({ timeout: 15000 });
  });

  await check("inspect a graph relationship and follow its evidence note", async () => {
    await page.getByLabel("Find a note").fill("Atlas Target");
    await page.keyboard.press("Enter");
    await page.getByRole("button", { name: /Inspect relationship with Atlas Origin/ }).click();
    const panel = page.getByRole("complementary", { name: "Relationship details" });
    await panel.getByText("Bench annotation", { exact: true }).waitFor();
    await panel.getByText("Proposed", { exact: true }).waitFor();
    await panel.getByText("AI", { exact: true }).waitFor();
    const endpoints = await panel.locator(".relationship-endpoints a").allTextContents();
    if (endpoints.join(",") !== "Atlas Origin,Atlas Target") throw new Error("the relationship direction was reversed");
    await panel.getByRole("link", { name: "Atlas source", exact: true }).click();
    await page.getByRole("heading", { name: "Atlas source", exact: true }).waitFor();

    // A two-node focus view with a saved horizontal layout puts the edge at the canvas midpoint.
    const { nodes } = await api("/api/graph/subgraph");
    const origin = nodes.find((node) => node.title === "Atlas Origin");
    const target = nodes.find((node) => node.title === "Atlas Target");
    const response = await page.request.put(base + "/api/graph/positions", {
      headers: { "X-SYNAPSE": "1" },
      data: { positions: [{ id: origin.id, x: -100, y: 0 }, { id: target.id, x: 100, y: 0 }] },
    });
    if (!response.ok()) throw new Error("could not set the graph fixture positions");
    await page.goto(`${base}/graph?focus=${target.id}`);
    const canvas = page.locator(".graph-canvas");
    await canvas.locator("canvas").first().waitFor();
    await page.getByRole("complementary", { name: "Selected note" }).getByRole("heading", { name: "Atlas Target" }).waitFor();
    await page.getByRole("button", { name: "Close", exact: true }).click();
    const bounds = await canvas.boundingBox();
    await page.mouse.click(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2);
    await panel.getByText("Bench annotation", { exact: true }).waitFor({ timeout: 5000 });
  });

  await check("queue research, pause it, resume it and cancel it", async () => {
    await page.goto(base + "/research");
    await page.getByLabel("What should SYNAPSE research or learn?").fill("Learn the basics of enzyme kinetics");
    await page.getByRole("button", { name: "Queue research" }).click();
    const row = page.locator(".task-row", { hasText: "enzyme kinetics" });
    await row.waitFor({ timeout: 15000 });
    const { tasks } = await api("/api/tasks?limit=20");
    const task = tasks.find((t) => /enzyme kinetics/.test(t.request));
    if (!task) throw new Error("the task is not in the queue");
    for (const [button, state] of [["Pause", "paused"], ["Resume", null], ["Cancel", "cancelled"]]) {
      await row.getByRole("button", { name: button }).click();
      await page.waitForFunction(async ([id, want]) => {
        const r = await fetch(`/api/tasks/${id}`);
        const t = (await r.json()).task;
        return want ? t.state === want : t.state !== "paused";
      }, [task.id, state], { timeout: 15000 });
      if (state === "cancelled") break;
    }
    await page.getByRole("tab", { name: /Failed or cancelled/ }).click();
    await page.locator(".task-row", { hasText: "enzyme kinetics" }).getByText("Cancelled", { exact: true }).waitFor({ timeout: 15000 });
  });

  await check("watch particular journals from the research form", async () => {
    await page.goto(base + "/research");
    await page.getByText("Watch particular journals").click();
    await page.getByRole("button", { name: "NEJM", exact: true }).click();
    await page.getByRole("button", { name: "The Lancet", exact: true }).click();
    await page.getByText("Watch particular journals · NEJM, The Lancet").waitFor({ timeout: 5000 });
    await page.getByLabel("What should SYNAPSE research or learn?").fill("Antimicrobial resistance");
    await page.getByRole("button", { name: "Queue research" }).click();
    await page.locator(".task-row", { hasText: "(journals: NEJM, The Lancet)" }).waitFor({ timeout: 15000 });
    const { tasks } = await api("/api/tasks?limit=20");
    const task = tasks.find((t) => t.request === "Antimicrobial resistance (journals: NEJM, The Lancet)");
    if (!task) throw new Error("the journals were not added to the request");
    if (task.kind !== "monitor" || task.recurrence !== "weekly") throw new Error(`not a weekly monitor: ${task.kind}`);
  });

  await check("curricula show measured coverage and queue a unit", async () => {
    const summary = await api("/api/genesis");
    await page.goto(base + "/curricula");
    const tile = page.locator(".stat", { hasText: "Curriculum concepts" }).locator(".stat-value");
    await tile.waitFor({ timeout: 15000 });
    const shown = Number((await tile.innerText()).replace(/[^0-9]/g, ""));
    if (shown !== summary.totals.concepts) throw new Error(`shows ${shown} concepts, the API counts ${summary.totals.concepts}`);
    const withNote = Number((await page.locator(".stat", { hasText: "With a note" }).locator(".stat-value").innerText()).replace(/[^0-9]/g, ""));
    if (withNote !== summary.totals.acquired) throw new Error(`shows ${withNote} with a note, the API counts ${summary.totals.acquired}`);
    await page.getByRole("link", { name: "Epidemiology and public health" }).click();
    const unit = page.locator(".unit-card").filter({ has: page.locator(".unit-title", { hasText: /^Foundations of epidemiology$/ }) });
    await unit.waitFor({ timeout: 15000 });
    await unit.getByRole("button", { name: "Learn this unit" }).click();
    await page.getByText(/Queued for tonight|Already in the research queue/).first().waitFor({ timeout: 15000 });
    const { tasks } = await api("/api/tasks?limit=50");
    if (!tasks.some((t) => t.kind === "learn" && /Foundations of epidemiology/i.test(t.request)))
      throw new Error("no learning task for the unit");
  });

  await check("the review center shows a flag and records the decision", async () => {
    await page.goto(base + "/review");
    const card = page.locator(".review-card", { hasText: "Smoke test flag" });
    await card.waitFor({ timeout: 15000 });
    await card.getByRole("button", { name: "Mark as handled" }).click();
    await card.waitFor({ state: "detached", timeout: 15000 });
    const { items } = await api("/api/review?status=resolved");
    if (!items.some((i) => i.title === "Smoke test flag")) throw new Error("the decision was not recorded");
  });

  await check("a ZIP archive and a folder are added as batches", async () => {
    const zipPath = path.join(TMP, "smoke-library.zip");
    const folderPath = path.join(TMP, "Smoke folder");
    fs.mkdirSync(path.join(folderPath, "sub"), { recursive: true });
    fs.writeFileSync(path.join(folderPath, "vectors.md"), "# Smoke vectors\n\nAedes aegypti transmits dengue virus.\n");
    fs.writeFileSync(path.join(folderPath, "sub", "serotypes.md"), "# Smoke serotypes\n\nThere are four dengue serotypes.\n");
    const made = spawnSync(PYTHON, ["-c", [
      "import sys, zipfile",
      "z = zipfile.ZipFile(sys.argv[1], 'w')",
      "z.writestr('papers/smoke-a.md', '# Smoke archive A\\n\\nNon-neutralizing antibodies can enhance dengue.\\n')",
      "z.writestr('papers/smoke-b.md', '# Smoke archive B\\n\\nWolbachia reduces dengue transmission in trials.\\n')",
      "z.writestr('papers/run.exe', 'MZ')",
      "z.close()",
    ].join("\n"), zipPath]);
    if (made.status !== 0) throw new Error("could not make the test archive: " + made.stderr);
    await page.goto(base + "/ingest");
    await page.locator('input[type="file"]').first().setInputFiles(zipPath);
    const archive = page.locator(".ingest-item", { hasText: "smoke-library.zip" });
    await archive.locator(".batch").getByText("2 added").waitFor({ timeout: 30000 });
    await archive.getByText("Not added (1)").waitFor({ timeout: 5000 });
    await page.locator('input[type="file"][webkitdirectory]').setInputFiles(folderPath);
    const batch = page.locator(".ingest-item", { hasText: "Smoke folder" });
    await batch.locator(".batch").getByText("2 added").waitFor({ timeout: 30000 });
    const { batches } = await api("/api/ingest/batches");
    if (batches.length < 2 || !batches.some((b) => b.task)) throw new Error("the batches or their analysis task are missing");
  });

  await check("discoveries open", async () => {
    await page.goto(base + "/discover");
    await page.locator("h1").first().waitFor({ timeout: 15000 });
  });

  await check("the device list shows this computer", async () => {
    await page.goto(base + "/settings");
    await page.getByText("This computer").first().waitFor({ timeout: 15000 });
  });

  await check("settings say whether other devices can reach SYNAPSE, from Tailscale's real state", async () => {
    await page.goto(base + "/settings");
    const box = page.locator(".remote-access");
    await box.getByText("Reach SYNAPSE from your other devices").waitFor({ timeout: 15000 });
    const remote = await (await page.request.get(base + "/api/system/remote")).json();
    // whatever this computer has, the box shows the server's own reading of it, not a canned message
    if (remote.problems.length === 0) await box.getByText(remote.summary, { exact: true }).waitFor({ timeout: 10000 });
    for (const p of remote.problems) await box.getByText(p.text, { exact: true }).waitFor({ timeout: 10000 });
    await page.getByRole("button", { name: "Create pairing code" }).click();
    if (remote.url) await page.getByText(remote.url).first().waitFor({ timeout: 10000 });
    else await page.getByText("This address only works on this computer").waitFor({ timeout: 10000 });
  });

  await check("forget the note: it leaves the vault, the API and search", async () => {
    // Open it by id: the conversation about it has the same title.
    await page.goto(`${base}/notes/${encodeURIComponent(noteId)}`);
    await page.locator("h1", { hasText: TITLE }).waitFor({ timeout: 15000 });
    await page.getByRole("button", { name: "Forget" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Forget" }).click();
    await page.waitForURL(/\/notes$/, { timeout: 15000 });
    if (findNoteFile(VAULT, TITLE)) throw new Error("the note file is still in the vault");
    const gone = `${base}/api/notes/${encodeURIComponent(noteId)}`;
    expectedFailures.add(gone);
    const status = await page.evaluate(async (url) => (await fetch(url)).status, gone);
    if (status !== 404) throw new Error(`GET /api/notes/${noteId} answered ${status}, expected 404`);
    const { results } = await api(`/api/search?q=${encodeURIComponent(TITLE)}`);
    if (results.some((r) => r.id === noteId || r.title === TITLE)) throw new Error("search still finds the note");
    return noteId;
  });

  await check("import a book from the CLI and open a selected page citation in Ask", async () => {
    const pdf = path.join(TMP, "smoke-book.pdf");
    const make = spawnSync(PYTHON, ["-c", [
      "import sys",
      "from tests.books import make_pdf",
      "make_pdf(sys.argv[1], pages=45, title='Smoke Test Book')",
    ].join("\n"), pdf], { cwd: ROOT, encoding: "utf8" });
    if (make.status !== 0) throw new Error(`could not generate the synthetic PDF: ${make.stderr}`);
    const imported = spawnSync(PYTHON, ["-m", "synapse_os", "--home", HOME, "library", "import", pdf, "--json"], {
      cwd: ROOT, encoding: "utf8",
    });
    if (imported.status !== 0) throw new Error(`could not queue the book: ${imported.stderr}`);
    const id = JSON.parse(imported.stdout).doc.id;
    await page.getByRole("link", { name: "Ask SYNAPSE", exact: true }).click();
    const evidence = page.getByRole("combobox", { name: "Evidence", exact: true });
    if (!(await evidence.isVisible())) {
      await page.getByRole("button", { name: "Question options" }).click();
    }
    await evidence.locator(`option[value="${id}"]`).waitFor({ state: "attached", timeout: 30000 });
    const deadline = Date.now() + 15000;
    for (;;) {
      const status = spawnSync(PYTHON, ["-m", "synapse_os", "--home", HOME, "library", "status", id, "--json"], {
        cwd: ROOT, encoding: "utf8",
      });
      if (status.status !== 0) throw new Error(`could not read book status: ${status.stderr}`);
      if (JSON.parse(status.stdout).pages_read >= 43) break;
      if (Date.now() >= deadline) throw new Error("the target page was not indexed");
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
    await evidence.selectOption({ value: id });
    await page.getByRole("textbox", { name: "Your question", exact: true }).fill("zeta0042");
    await page.getByRole("button", { name: "Send", exact: true }).click();
    await page.locator(".answer a[data-cite='N1']").click({ timeout: 15000 });
    const open = page.locator(".book-passages details[open]");
    await open.getByText("p. 39 (PDF page 43)", { exact: false }).waitFor();
    await open.getByText("This page discusses topic0 and the token zeta0042.", { exact: false }).waitFor();
  });

  await check("no page errors, console errors or server errors", async () => {
    if (problems.length) throw new Error(`${problems.length}: ${problems.slice(0, 3).join(" | ")}`);
  });
}

async function cleanup() {
  if (browser) await browser.close().catch(() => {});
  if (server && server.exitCode === null) {
    server.kill("SIGINT");
    await new Promise((resolve) => {
      const t = setTimeout(() => {
        server.kill("SIGKILL");
        resolve();
      }, 8000);
      server.once("exit", () => {
        clearTimeout(t);
        resolve();
      });
    });
  }
  if (results.some((r) => !r.ok)) {
    fs.writeFileSync(path.join(TMP, "server.log"), serverOutput());
    process.env.KEEP = "1";
  }
  if (!process.env.KEEP) fs.rmSync(TMP, { recursive: true, force: true });
  else console.log(`\nKept ${TMP} (server output in server.log when a check failed)`);
}

main()
  .catch((err) => {
    results.push({ name: "setup", ok: false });
    console.error(`\n${err.message}`);
  })
  .finally(async () => {
    await cleanup();
    const failed = results.filter((r) => !r.ok).length;
    console.log(`\n${results.length - failed} passed, ${failed} failed`);
    process.exit(failed ? 1 : 0);
  });
