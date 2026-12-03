/*
 * Browser e2e for TR-768: the console's route table and Settings, Advanced.
 *
 * Factory: /settings/advanced lands on Settings; /reviews opens the Reviews page (TR-735), /report the
 * Report page (TR-1667), /docs lands
 * on /projects, a ticket address opens the ticket page (the old ?view=ticket:<ref> goes there too); the menu is Home, Integrations, Projects, Tickets, Reviews, Report, Crew, Commands, People, Docs and memory, Settings;
 * / on a new cell (no project, setup not done) opens Set up your factory;
 * ?sample=busy without the browser flag renders the same as /.
 * /welcome/edition lands on /; an AI SRE or platform address, or any other, is Page not found (TR-1817). The Advanced tab passes the words check, and is shot at
 * 1440 and 390 wide. useSample (src/editions/sample.ts) is run as written, with a fake browser, for
 * the flag rule: the address alone never shows sample data.
 *
 * Starts a scratch daemon with an empty cell on TARES_E2E_PORT (default 8837), MCP port +20, with a fresh
 * data directory, and stops only that one. A cell has no edition since TR-1813.
 * Run:  npm run test:edition-routes     (builds first: the daemon serves ui/dist; tares installed in ../.venv or on PATH)
 * Set SHOTS_DIR to keep screenshots. TARES_E2E_CHROME points Playwright at another Chrome binary.
 */
const http = require("http");
const { spawn } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const vm = require("vm");

const UI_DIR = path.resolve(__dirname, "..");
const REPO = path.resolve(UI_DIR, "..");
const { chromium } = require("./browser.cjs");
const ts = require(path.join(UI_DIR, "node_modules", "typescript"));
const { checkWords } = require("./words.cjs");

const PORT = Number(process.env.TARES_E2E_PORT || 8837);
const SHOTS = process.env.SHOTS_DIR;
const EDITIONS = ["factory"];   // one kind of cell (TR-1813)
const base = (e) => `http://127.0.0.1:${PORT + EDITIONS.indexOf(e)}`;

let pass = 0, fail = 0;
const ck = (label, cond, detail = "") => {
  cond ? pass++ : fail++;
  console.log((cond ? "  ok   " : "  FAIL ") + label + (cond ? "" : `   ${detail}`));
};

async function waitFor(url, tries = 150) {
  for (; tries > 0; tries--) {
    const ok = await new Promise((res) => http.get(url, (r) => { r.resume(); res(true); }).on("error", () => res(false)));
    if (ok) return true;
    await new Promise((r) => setTimeout(r, 200));
  }
  return false;
}

// Loads src/editions/sample.ts as written: the TypeScript is compiled to CommonJS and run with a fake
// window and a stand-in for the router's useLocation, which reads the address set on `env`.
function loadSample(env) {
  const src = fs.readFileSync(path.join(UI_DIR, "src", "editions", "sample.ts"), "utf8");
  const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
  const mod = { exports: {} };
  const window = { get localStorage() { if (env.throws) throw new Error("blocked"); return { getItem: (k) => env.store[k] ?? null }; } };
  vm.runInNewContext(js, {
    module: mod, exports: mod.exports, window, URLSearchParams,
    require: (name) => { if (name === "react-router-dom") return { useLocation: () => ({ search: env.search }) }; throw new Error(name); },
  });
  return mod.exports;
}

(async () => {
  const bin = path.join(REPO, ".venv/bin");
  const tares = fs.existsSync(path.join(bin, "tares")) ? path.join(bin, "tares") : "tares";
  const dist = process.env.TARES_UI_DIST || path.join(UI_DIR, "dist");
  const homes = {}, daemons = {};
  let browser;
  try {
    // 0. the sample flag, without a browser
    {
      const env = { store: {}, search: "?sample=busy", throws: false };
      const { useSample, SAMPLE_FLAG } = loadSample(env);
      ck("the flag is named taresSamples", SAMPLE_FLAG === "taresSamples", String(SAMPLE_FLAG));
      ck("sample: ?sample=busy alone gives no sample", useSample() === null, String(useSample()));
      env.store = { taresSamples: "0" };
      ck("sample: a flag that is not 1 gives no sample", useSample() === null);
      env.store = { taresSamples: "1" };
      ck("sample: the flag and ?sample=busy give busy", useSample() === "busy", String(useSample()));
      env.search = "";
      ck("sample: the flag without ?sample= gives no sample", useSample() === null);
      env.search = "?sample=busy"; env.throws = true;
      ck("sample: a browser that blocks storage gives no sample", useSample() === null);
    }

    EDITIONS.forEach((e, i) => {
      homes[e] = fs.mkdtempSync(path.join(os.tmpdir(), `tares-edition-routes-${e}-`));
      const env = { ...process.env, TARES_HOME: homes[e], TARES_PORT: String(PORT + i),
                    TARES_MCP_PORT: String(PORT + 20 + i), TARES_UI_DIST: dist,
                    PYTHONPATH: REPO };   // the venv installs the main checkout; this runs the code under test
      for (const k of ["TARES_SLACK_BOT_TOKEN", "TARES_SLACK_SIGNING_SECRET", "TARES_SLACK_CONNECT_URL", "TARES_AUTH_TOKEN",
                       "TARES_CATALOG", "TARESD_URL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"]) delete env[k];
      daemons[e] = spawn(tares, ["up", "--port", String(PORT + i), "--data-dir", homes[e]], { cwd: REPO, stdio: "ignore", env, detached: true });
      console.log(`  daemon ${e}: pid ${daemons[e].pid}, port ${PORT + i}`);
    });
    for (const e of EDITIONS) ck(`${e} daemon up`, await waitFor(`${base(e)}/health`));

    browser = await chromium.launch(process.env.TARES_E2E_CHROME ? { executablePath: process.env.TARES_E2E_CHROME } : {});
    const shot = async (page, n) => { if (SHOTS) await page.screenshot({ path: path.join(SHOTS, n), fullPage: false }); };
    const open = async (width = 1440) => {
      const ctx = await browser.newContext({ viewport: { width, height: 900 } });
      return { ctx, page: await ctx.newPage() };
    };
    // Goes to an address and waits until the console has settled (redirects included).
    const go = async (page, e, to) => {
      await page.goto(`${base(e)}${to}`, { waitUntil: "load" });
      await page.waitForLoadState("networkidle");
      await page.locator("main, .main").first().waitFor();
    };
    // Where "/" ends up: Home opens Start on a cell with no project of its own, else Projects.
    const homeOf = async (page, e) => { await go(page, e, "/"); return where(page); };
    const where = (page) => { const u = new URL(page.url()); return u.pathname + u.search; };
    const menuLabels = async (page) => (await page.locator('nav[aria-label="Main"] a:not([data-testid="menu-setup"])').allInnerTexts()).map((t) => t.trim());

    // 1. factory
    {
      const e = "factory";
      const { page, ctx } = await open();
      await go(page, e, "/settings/advanced");
      ck("factory: /settings/advanced lands on Settings, Advanced", where(page) === "/settings?tab=advanced", where(page));
      ck("factory: it is the Settings page", await page.getByRole("heading", { name: "Settings", exact: true }).isVisible());
      await page.getByTestId("settings-nav").waitFor();
      await checkWords(page, ck, "factory Advanced tab");
      await shot(page, "advanced-factory-1440.png");

      await go(page, e, "/settings");
      await page.getByTestId("pane-providers").waitFor();   // Settings opens on Providers (TR-1858)
      ck("factory: /settings is the Settings page with its own sidebar", where(page) === "/settings" && (await page.getByTestId("settings-nav").count()) === 1);
      await go(page, e, "/reviews");
      ck("factory: /reviews opens the Reviews page", where(page) === "/reviews"
         && await page.getByRole("heading", { name: "Reviews", exact: true }).isVisible()
         && (await page.getByTestId("factory-reviews").count()) === 1, where(page));
      await go(page, e, "/report");
      ck("factory: /report opens the Report page", where(page) === "/report"
         && await page.getByRole("heading", { level: 1, name: "Report", exact: true }).isVisible()
         && (await page.getByTestId("factory-report").count()) === 1, where(page));
      await go(page, e, "/docs");
      ck("factory: /docs is the Docs and memory page, on a full page load", where(page) === "/docs"
         && await page.getByRole("heading", { name: "Docs and memory", exact: true }).isVisible(), where(page));
      await go(page, e, "/projects/x/tickets/T1");
      await page.getByTestId("ticket-notfound").waitFor();
      ck("factory: a ticket address opens the ticket page, here with no such ticket", where(page) === "/projects/x/tickets/T1", where(page));
      const home = await homeOf(page, e);
      ck("factory: / on a new cell, with no project and setup not done, opens Set up your factory", home === "/setup", home);
      await go(page, e, "/welcome/edition");
      ck("factory: /welcome/edition lands on /", where(page) === "/" && !(await page.locator("main").innerText()).includes("does not exist"), where(page));
      // TR-1817: the console routes only factory pages; an AI SRE or platform address is not found
      for (const p of ["/timeline", "/services", "/services/service-a", "/incidents/i-1", "/runbooks", "/sources", "/explore",
                       "/ask", "/connect", "/reads", "/projects/x/setup", "/nope"]) {
        await go(page, e, p);
        await page.getByTestId("not-found").waitFor();
        ck(`factory: ${p} is Page not found`, where(page) === p
           && (await page.getByRole("heading", { name: "Page not found" }).isVisible()), where(page));
      }

      // links in Slack messages already sent land on a page that exists
      await go(page, e, "/agents/a1");
      ck("factory: an old /agents link lands on /projects", where(page) === "/projects", where(page));
      await go(page, e, "/dispatches/d1");
      ck("factory: an old /dispatches link lands on /", where(page) !== "/dispatches/d1"
         && (await page.getByTestId("not-found").count()) === 0, where(page));

      await go(page, e, "/projects");
      const items = await menuLabels(page);
      ck("factory: the menu is Home, Integrations, Projects, Tickets, Reviews, Report, Crew, Commands, People, Docs and memory, Settings",
         items.join(",") === "Home,Integrations,Projects,Tickets,Reviews,Report,Crew,Commands,People,Docs and memory,Settings", items.join(","));
      ck("factory: the People entry opens /people", (await page.locator('nav[aria-label="Main"] a', { hasText: "People" }).getAttribute("href")) === "/people");
      ck("factory: the Reviews entry links to /reviews", (await page.getByTestId("menu-reviews").getAttribute("href")) === "/reviews");
      ck("factory: the Report entry links to /report", (await page.getByTestId("menu-report").getAttribute("href")) === "/report");
      ck("factory: the Docs and memory entry opens /docs", (await page.locator('nav[aria-label="Main"] a', { hasText: "Docs and memory" }).getAttribute("href")) === "/docs");

      // the sample address alone changes nothing on a live cell
      await go(page, e, "/");
      const plain = await page.locator("main").innerText();
      await go(page, e, "/?sample=busy");
      const sampled = await page.locator("main").innerText();
      ck("factory: /?sample=busy without the flag renders the same as /", plain.trim().length > 0 && sampled === plain,
         `${plain.length} vs ${sampled.length} characters`);
      await ctx.close();

      const narrow = await open(390);
      await go(narrow.page, e, "/settings?tab=providers");
      await narrow.page.getByTestId("pane-providers").waitFor();
      ck("factory 390: the item asked for is the one shown", (await narrow.page.getByTestId("settings-select").inputValue()) === "providers");
      ck("factory 390: the page does not scroll sideways", await narrow.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      await checkWords(narrow.page, ck, "factory 390 Advanced tab");
      await shot(narrow.page, "advanced-factory-390.png");
      await narrow.ctx.close();
    }
  } finally {
    if (browser) await browser.close();
    for (const e of EDITIONS) {
      const d = daemons[e];
      if (d && d.exitCode === null) { try { process.kill(-d.pid, "SIGTERM"); } catch { d.kill("SIGTERM"); } }
      if (homes[e]) try { fs.rmSync(homes[e], { recursive: true, force: true }); } catch { /* left for the OS */ }
    }
  }
  console.log(`\n${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
