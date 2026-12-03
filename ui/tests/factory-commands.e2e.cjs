/*
 * Browser e2e for the Commands page on a factory cell.
 *  - The menu has Commands under Team, after Crew, and it opens /commands.
 *  - The page lists the terminal commands in four groups: Start and stop, See what the crew is doing,
 *    Plan and check, and Tares on this machine (this daemon runs here).
 *  - This daemon is not on port 8787, so one line above the list sets TARESD_URL to it; the commands
 *    stay as typed.
 *  - A command's Copy button puts it on the clipboard.
 *  - At phone width the page fits; the page's words keep the words list.
 *
 * Runs the real daemon on scratch data, serving the built console.
 * Run:  npm run build && node tests/factory-commands.e2e.cjs
 */
const http = require("http");
const { spawn } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

const UI_DIR = path.resolve(__dirname, "..");
const REPO = path.resolve(UI_DIR, "..");
const { chromium } = require("./browser.cjs");
const { checkWords } = require("./words.cjs");

const PORT = Number(process.env.TARES_E2E_PORT || 8883);
const SHOTS = process.env.SHOTS_DIR;

let pass = 0, fail = 0;
const ck = (label, cond, detail = "") => {
  cond ? pass++ : fail++;
  console.log((cond ? "  ok   " : "  FAIL ") + label + (cond ? "" : `   ${detail}`));
};

function waitFor(url, tries = 150) {
  return new Promise((resolve) => {
    const tick = () => http.get(url, (r) => { r.resume(); resolve(true); })
      .on("error", () => (--tries > 0 ? setTimeout(tick, 200) : resolve(false)));
    tick();
  });
}

function startDaemon(port) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "tares-commands-e2e-"));
  const venvPy = path.join(REPO, ".venv/bin/python");
  const py = process.env.TARES_E2E_PY || (fs.existsSync(venvPy) ? venvPy : "python3");
  const env = { ...process.env, HOME: tmp, PYTHONPATH: REPO, TARES_HOME: path.join(tmp, "n"),
                TARES_CATALOG: path.join(tmp, "none.yaml"), TARES_PORT: String(port), TARES_HOST: "127.0.0.1",
                TARES_OTLP_GRPC_PORT: "off", TARES_MCP_PORT: "off",
                TARES_PR_SYNC_SECONDS: "off", TARES_UI_DIST: path.join(UI_DIR, "dist") };
  delete env.TARES_AUTH_TOKEN;
  delete env.TARES_WORKSPACE_API_URL;
  const d = spawn(py, ["-c", "from tares.cli import run_daemon; run_daemon()"], { cwd: REPO, env, stdio: "ignore" });
  process.on("exit", () => { try { d.kill(); } catch { /* gone */ } });
  return { d, tmp, base: `http://127.0.0.1:${port}` };
}

(async () => {
  if (String(PORT) === "8787") { console.log("FAIL this suite needs a port other than 8787"); process.exit(1); }
  const fac = startDaemon(PORT);
  if (!(await waitFor(`${fac.base}/health`))) {
    console.log("FAIL the daemon did not start"); process.exit(1);
  }
  const browser = await chromium.launch(process.env.TARES_E2E_CHROME ? { executablePath: process.env.TARES_E2E_CHROME } : {});
  const page_ = async (width = 1440) => {
    const ctx = await browser.newContext({ viewport: { width, height: 900 }, permissions: ["clipboard-read", "clipboard-write"] });
    return { ctx, page: await ctx.newPage() };
  };
  try {
    const { ctx, page } = await page_();
    await page.goto(`${fac.base}/crew`);
    const entry = page.getByRole("navigation").getByRole("link", { name: "Commands", exact: true });
    await entry.waitFor({ timeout: 15000 });
    await entry.click();
    await page.getByTestId("factory-commands").waitFor({ timeout: 15000 });
    ck("Commands in the menu opens /commands", new URL(page.url()).pathname === "/commands", page.url());
    ck("the page is called Commands", await page.getByRole("heading", { name: "Commands", exact: true }).isVisible());

    const groups = await page.getByTestId("command-group").locator("h2").allInnerTexts();
    ck("four groups, in order", groups.join("|") === "Start and stop|See what the crew is doing|Plan and check|Tares on this machine",
       groups.join("|"));
    const cmds = (await page.getByTestId("command-row").locator("code").allInnerTexts()).map((t) => t.trim());
    const pre = "";
    const addr = (await page.getByTestId("commands-address").locator("code").innerText()).trim();
    ck("this Tares is not on port 8787, so one line sets TARESD_URL to it", addr === `export TARESD_URL=http://127.0.0.1:${PORT}`, addr);
    ck("the commands stay as typed", cmds.every((c) => !c.includes("TARESD_URL")), cmds.join("\n"));
    ck("crew up, down, halt, resume, status, projects, desk, logs, attach, spec and doctor are there",
       ["crew up", "crew down", 'crew halt "why"', "crew resume", "crew status", "projects", "crew desk",
        "crew logs orchestrator", "crew attach orchestrator", "spec", "doctor"]
         .every((w) => cmds.includes(`${pre}tares factory ${w}`)), cmds.join("\n"));
    ck("tares up stays as typed, and no install or sign-in on a Tares that runs here",
       cmds.includes("tares up") && !cmds.includes("tares login") && !cmds.includes("uv tool install tares"), cmds.join("\n"));

    await page.getByTestId("command-row").first().getByTestId("start-copy").click();
    const clip = await page.evaluate(() => navigator.clipboard.readText());
    ck("Copy puts the command on the clipboard", clip === "tares factory crew up", clip);
    await checkWords(page, ck, "factory commands");
    if (SHOTS) await page.screenshot({ path: path.join(SHOTS, "factory-commands-1440.png"), fullPage: true });
    await ctx.close();

    const n = await page_(390);
    await n.page.goto(`${fac.base}/commands`);
    await n.page.getByTestId("factory-commands").waitFor({ timeout: 15000 });
    const over = await n.page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    ck("390: no sideways scroll", over <= 0, String(over));
    if (SHOTS) await n.page.screenshot({ path: path.join(SHOTS, "factory-commands-390.png"), fullPage: true });
    await n.ctx.close();
  } finally {
    await browser.close();
    try { fac.d.kill(); } catch { /* gone */ }
    fs.rmSync(fac.tmp, { recursive: true, force: true });
  }
  console.log(`\n${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
