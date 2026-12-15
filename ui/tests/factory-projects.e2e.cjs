/*
 * Browser e2e for TR-733 and TR-1831: the factory Projects list (/projects).
 *
 * Every software factory project is one row (name, goal, the tag of its own status, repos, when it last
 * moved or was closed, the bar and its count line) from one read of the cell (GET /api/factory/projects).
 * The tabs are Draft, Open, Later, Done and All, from the project's own status, with the filter in the
 * address (?state=); Open, the default, leaves the finished ones behind a "Show n finished" link. Only a
 * draft, later or done row has a tag. There is no Close button, no builders count, no milestone line and
 * nothing about what waits. A project that is not a factory project is left out. A name or goal with
 * markup shows as text. Every state shows only words from words.json and none scrolls sideways at 390 px.
 *
 * Seeds a scratch factory cell (tests/seed-factory-projects.py, invented names), then runs the real
 * daemon on it, serving the built console. The sample states (?sample=<name>, with the sample flag
 * in localStorage) need no data.
 * Run:  npm run build && node tests/factory-projects.e2e.cjs     (from ui/, tares installed in ../.venv)
 * Set SHOTS_DIR to keep a screenshot of every state at 1440 and 390 px.
 * TARES_E2E_CHROME points Playwright at another Chrome binary when its own download is missing.
 */
const http = require("http");
const { spawn, execFileSync } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

const UI_DIR = path.resolve(__dirname, "..");
const REPO = path.resolve(UI_DIR, "..");
const { chromium } = require("./browser.cjs");
const { checkWords, expectOneCall } = require("./words.cjs");

const PORT = Number(process.env.TARES_E2E_PORT || 8843);
const BASE = `http://127.0.0.1:${PORT}`;
const SHOTS = process.env.SHOTS_DIR;
const SAMPLES = ["busy", "empty", "many", "long", "load", "err"];
const ROUTE = "/api/factory/projects";

let pass = 0, fail = 0;
const ck = (label, cond, detail = "") => {
  cond ? pass++ : fail++;
  console.log((cond ? "  ok   " : "  FAIL ") + label + (cond ? "" : `   ${detail}`));
};

async function waitFor(url, tries = 100) {
  for (; tries > 0; tries--) {
    const ok = await new Promise((res) => http.get(url, (r) => { r.resume(); res(true); }).on("error", () => res(false)));
    if (ok) return true;
    await new Promise((r) => setTimeout(r, 200));
  }
  return false;
}

// "2 Nov": the day and month of today in UTC, as the cell words a finish date
const today = () => {
  const d = new Date();
  return `${d.getUTCDate()} ${d.toLocaleString("en", { month: "short", timeZone: "UTC" })}`;
};

(async () => {
  const bin = path.join(REPO, ".venv/bin");
  const tares = fs.existsSync(path.join(bin, "tares")) ? path.join(bin, "tares") : "tares";
  const python = fs.existsSync(path.join(bin, "python")) ? path.join(bin, "python") : "python3";
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "tares-factory-projects-e2e-"));
  const dist = process.env.TARES_UI_DIST || path.join(UI_DIR, "dist");
  const ids = JSON.parse(execFileSync(python, [path.join(__dirname, "seed-factory-projects.py"), home, String(PORT),
    String(PORT + 1), dist, tares], { cwd: REPO, encoding: "utf8" }).trim().split("\n").pop());
  ck("seeded the projects", !!ids["project-b1"] && !!ids["project-z"] && !!ids["project-d"]);

  const env = { ...process.env, TARES_EDITION: "factory", TARES_HOME: home, TARES_PORT: String(PORT), TARES_MCP_PORT: String(PORT + 1),
                TARES_UI_DIST: dist, TARES_OTLP_GRPC_PORT: "off", PYTHONPATH: REPO };   // the venv installs the main checkout; this runs the code under test
  for (const k of ["TARES_AUTH_TOKEN", "TARES_CATALOG", "TARESD_URL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"]) delete env[k];
  const daemon = spawn(tares, ["up", "--port", String(PORT), "--data-dir", home], { cwd: REPO, stdio: "ignore", env });
  let browser;
  try {
    ck("daemon up", await waitFor(`${BASE}/health`));
    browser = await chromium.launch(process.env.TARES_E2E_CHROME ? { executablePath: process.env.TARES_E2E_CHROME } : {});
    const newPage = async (width, sampleFlag = false) => {
      const ctx = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 900 } });
      if (sampleFlag) await ctx.addInitScript(() => { try { localStorage.setItem("taresSamples", "1"); } catch (e) { /* none */ } });
      return { ctx, page: await ctx.newPage() };
    };
    const shot = async (page, n) => { if (SHOTS) await page.screenshot({ path: path.join(SHOTS, n), fullPage: true }); };
    const overflow = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    const settle = async (page) => { await page.waitForLoadState("networkidle"); await page.waitForTimeout(150); };

    const { ctx, page } = await newPage(1440);
    const rows = page.getByTestId("project-row");
    const names = () => page.getByTestId("project-name").allInnerTexts().then((a) => a.map((t) => t.trim()));
    const row = (name) => rows.filter({ has: page.getByTestId("project-name").filter({ hasText: new RegExp(`^${name}$`) }) });
    const tab = (k) => page.getByTestId(`tab-${k}`);
    const counts = () => page.getByTestId("tab-count").allInnerTexts();
    const states = () => rows.evaluateAll((r) => [...new Set(r.map((x) => x.dataset.state))]);
    const pick = async (k) => { await tab(k).click(); await page.waitForTimeout(100); };
    const apiReads = [];
    page.on("request", (req) => { if (req.method() === "GET" && new URL(req.url()).pathname.startsWith("/api/") && new URL(req.url()).pathname !== "/api/licence") apiReads.push(new URL(req.url()).pathname); });

    // 1. one call feeds the page; Open is the default and hides the finished
    const one = expectOneCall(page, ROUTE);
    await page.goto(`${BASE}/projects`, { waitUntil: "load" });
    await rows.first().waitFor();
    await one(ck, "/projects");
    ck("the page has its heading", await page.getByRole("heading", { name: "Projects", exact: true }).isVisible());
    ck("New project links to /projects/new", (await page.getByTestId("new-project").getAttribute("href")) === "/projects/new");
    ck("Open is the chosen tab", (await tab("open").getAttribute("aria-current")) === "page");
    ck("Open lists the open projects, the one that moved last first",
       JSON.stringify(await names()) === JSON.stringify(["project-b1", "project-b2", "project-w", "project-q", "project-z"]), (await names()).join(","));
    ck("a project that is not a factory project is not listed", !(await page.getByTestId("projects-list").innerText()).includes("project-n"));
    ck("the tabs are in order: Draft, Open, Later, Done, All",
       JSON.stringify(await page.getByTestId("projects-tabs").getByRole("link").evaluateAll((t) => t.map((x) => x.firstChild.textContent.trim()))) ===
       JSON.stringify(["Draft", "Open", "Later", "Done", "All"]));
    ck("each tab has its count", JSON.stringify(await counts()) === JSON.stringify(["1", "5", "1", "2", "9"]), (await counts()).join(","));
    ck("the finished ones are behind a link", (await page.getByTestId("show-finished").innerText()).trim() === "Show 2 finished");
    ck("the address has no filter for Open", !new URL(page.url()).searchParams.has("state"), page.url());

    // 2. no objects column, no Factory badge, none of the parts TR-1831 took away
    const listText = await page.getByTestId("projects-list").innerText();
    ck("no objects column or word", !/objects?/i.test(await page.locator("main").innerText()) && (await page.locator("table, [role=columnheader]").count()) === 0);
    ck("no Factory badge or emoji on a row", !/factory/i.test(listText) && !/\p{Extended_Pictographic}/u.test(listText));
    ck("no builders, milestone, stuck or queued words, and no Close button",
       !/builder|Now on|milestone|stuck|queued|Waiting for you|Building|Not started|Ready to close/i.test(listText)
       && (await page.getByRole("button", { name: "Close" }).count()) === 0, listText);
    ck("an open row has no tag", (await page.getByTestId("project-state").count()) === 0);
    await checkWords(page, ck, "open list");
    await shot(page, "live-open-1440.png");

    // 3. a row: name link, goal, repos and when, bar, counts
    const b1 = row("project-b1");
    ck("a name links to its project", (await b1.getByTestId("project-name").getAttribute("href")) === `/projects/${ids["project-b1"]}`);
    ck("tickets merged, in one count line", (await b1.getByTestId("project-tickets").innerText()).trim() === "1 merged of 4",
       await b1.getByTestId("project-tickets").innerText());
    ck("the bar says what it measures", (await b1.getByRole("progressbar").getAttribute("aria-label")) === "1 merged of 4");
    ck("the repos are listed in full, then when it moved",
       /^example-org\/service-a, example-org\/docs-site · Active \d+ minutes? ago$/.test((await b1.getByTestId("project-meta").innerText()).trim()),
       await b1.getByTestId("project-meta").innerText());
    ck("a quieter project says how long since", /Active 1 day ago$/.test(await row("project-w").getByTestId("project-meta").innerText()));
    ck("every ticket merged reads in full", (await row("project-z").getByTestId("project-tickets").innerText()).trim() === "3 merged of 3");
    ck("the goal is two lines at most", await b1.getByTestId("project-goal").evaluate((e) => getComputedStyle(e).webkitLineClamp === "2" && getComputedStyle(e).overflow === "hidden"));
    ck("name and goal are marked as the person's own text", (await rows.first().locator("[data-testid=project-name][data-user-text]").count()) === 1
       && (await rows.first().locator("[data-testid=project-goal][data-user-text]").count()) === 1);

    // 4. each filter shows only its state, and lives in the address
    const reads0 = apiReads.length;
    for (const [k, state, n, tag] of [["draft", "draft", 1, "Draft"], ["later", "later", 1, "Later"], ["done", "done", 2, "Done"],
                                      ["all", null, 9, null]]) {
      await pick(k);
      const got = await states();
      ck(`${k}: ${n} row${n === 1 ? "" : "s"}, ${state ? "only that state" : "every state"}`,
         (await rows.count()) === n && (state ? got.length === 1 && got[0] === state : got.length === 4), `${await rows.count()} rows, ${got}`);
      if (tag) {
        ck(`${k}: each row is tagged ${tag}`, (await page.getByTestId("project-state").allTextContents()).every((x) => x.trim() === tag)
           && (await page.getByTestId("project-state").count()) === n);
      }
      ck(`${k}: the address has it`, new URL(page.url()).searchParams.get("state") === k, page.url());
      ck(`${k}: no link to the finished`, (await page.getByTestId("show-finished").count()) === 0);
      await checkWords(page, ck, k);
    }
    ck("All: draft, open, later, done in that order",
       JSON.stringify(await names()) === JSON.stringify(["project-y", "project-b1", "project-b2", "project-w", "project-q", "project-z",
                                                         "project-l", "project-d", "project-e"]), (await names()).join(","));
    ck("a filter makes no new read of the cell", apiReads.length === reads0, apiReads.slice(reads0).join(","));
    await pick("draft");
    const y = row("project-y");
    ck("markup in a goal is shown as text", (await y.getByTestId("project-goal").innerText()).startsWith("Let customers <b>connect</b> their own tools <img src=x"), await y.getByTestId("project-goal").innerText());
    ck("and is never run", (await y.locator("b, img").count()) === 0 && (await page.evaluate(() => window.__pwned)) === undefined);
    await pick("done");
    ck("a finished project says when it was closed", (await row("project-d").getByTestId("project-meta").innerText()).trim() === `example-org/service-a · Done ${today()}`
       && (await row("project-e").getByTestId("project-meta").innerText()).trim() === `Done ${today()}`, await row("project-d").getByTestId("project-meta").innerText());
    await shot(page, "live-done-1440.png");
    await pick("open");
    await page.getByTestId("show-finished").click();
    ck("Show 2 finished opens the Done filter", (await tab("done").getAttribute("aria-current")) === "page" && new URL(page.url()).searchParams.get("state") === "done");

    // 5. the filter survives a full load; a filter the page does not know falls back to Open
    await page.goto(`${BASE}/projects?state=later`, { waitUntil: "load" });
    await rows.first().waitFor();
    ck("?state=later opens Later on a full load", (await tab("later").getAttribute("aria-current")) === "page" && (await rows.count()) === 1);
    await page.goto(`${BASE}/projects?state=building`, { waitUntil: "load" });
    await rows.first().waitFor();
    ck("a filter the page no longer has opens Open", (await tab("open").getAttribute("aria-current")) === "page" && (await rows.count()) === 5);

    // 6. search by name or goal, with no read of the cell
    const search = page.getByTestId("projects-search");
    const reads1 = apiReads.length;
    await search.fill("gateway");
    ck("search finds a goal", JSON.stringify(await names()) === JSON.stringify(["project-w"]), (await names()).join(","));
    await search.fill("PROJECT-B");
    ck("search finds a name, in any case", JSON.stringify(await names()) === JSON.stringify(["project-b1", "project-b2"]), (await names()).join(","));
    await search.fill("zzzzzz");
    ck("search with no match says so", (await page.getByTestId("projects-none").innerText()).trim() === "No project matches your search.");
    ck("search makes no read of the cell", apiReads.length === reads1);
    await checkWords(page, ck, "search with no match");
    await search.fill("");
    await ctx.close();

    // 10. 390 px: the live page does not scroll sideways, in any filter
    {
      const { ctx: c, page: p } = await newPage(390);
      await p.goto(`${BASE}/projects`, { waitUntil: "load" });
      await p.getByTestId("project-row").first().waitFor();
      ck("390: Open does not scroll sideways", (await overflow(p)) <= 0, String(await overflow(p)));
      await checkWords(p, ck, "390 open");
      await shot(p, "live-open-390.png");
      await p.goto(`${BASE}/projects?state=all`, { waitUntil: "load" });
      await p.getByTestId("project-row").first().waitFor();
      ck("390: All does not scroll sideways", (await overflow(p)) <= 0, String(await overflow(p)));
      await p.goto(`${BASE}/projects?state=done`, { waitUntil: "load" });
      await p.getByTestId("project-row").first().waitFor();
      await shot(p, "done-390.png");
      ck("390: the tabs wrap instead of scrolling", await p.getByTestId("projects-tabs").evaluate((e) => e.scrollWidth <= e.clientWidth + 1 && getComputedStyle(e).overflowY === "visible"));
      await c.close();
    }
    {
      const { ctx: c, page: p } = await newPage(1440);
      await p.goto(`${BASE}/projects?state=done`, { waitUntil: "load" });
      await p.getByTestId("project-row").first().waitFor();
      await shot(p, "done-1440.png");
      await c.close();
    }

    // 11. the sample states
    for (const name of SAMPLES) {
      for (const width of [1440, 390]) {
        const { ctx: c, page: p } = await newPage(width, true);
        await p.goto(`${BASE}/projects?sample=${name}`, { waitUntil: "load" });
        if (name === "load") await p.getByTestId("projects-loading").waitFor();
        else if (name === "err") await p.getByRole("alert").waitFor();
        else if (name === "empty") await p.getByTestId("projects-empty").waitFor();
        else await p.getByTestId("project-row").first().waitFor();
        await settle(p);
        const label = `${name} ${width}`;
        ck(`${label}: no sideways scroll`, (await overflow(p)) <= 0, String(await overflow(p)));
        await checkWords(p, ck, label);
        const at = p.getByTestId("project-row");
        if (width === 1440) {
          if (name === "busy") {
            ck("busy: Open lists three, with the link to four finished", (await at.count()) === 3 && (await p.getByTestId("show-finished").innerText()).trim() === "Show 4 finished");
          } else if (name === "empty") {
            ck("empty: a title, one sentence and New project", (await p.getByTestId("projects-empty").innerText()).replace(/\s+/g, " ").trim() === "No projects yet Start one and hand it to the crew. New project"
               && (await p.getByTestId("projects-search").count()) === 0 && (await p.getByTestId("projects-tabs").count()) === 0);
          } else if (name === "many") {
            ck("many: 60 projects, 30 of them open", (await at.count()) === 30 && (await counts2(p))[4] === "60", String(await at.count()));
          } else if (name === "long") {
            const long = at.first();
            const goalLen = (await long.getByTestId("project-goal").getAttribute("title")).length;
            ck("long: a 300-character goal stays at two lines", goalLen >= 300 &&
               (await long.getByTestId("project-goal").evaluate((e) => e.clientHeight < e.scrollHeight && e.clientHeight < 2.5 * parseFloat(getComputedStyle(e).lineHeight))), String(goalLen));
            ck("long: the long name wraps inside the row", (await long.getByTestId("project-name").innerText()).length >= 60 &&
               (await long.evaluate((e) => e.scrollWidth <= e.clientWidth)));
          } else if (name === "load") {
            ck("load: the loading rows, and no row", (await at.count()) === 0 && (await p.getByTestId("projects-loading").isVisible()));
          } else if (name === "err") {
            ck("err: the banner and Retry", (await p.getByRole("alert").innerText()).includes("Projects did not load. The workspace did not answer. Try again in a moment.")
               && (await p.getByRole("button", { name: "Retry" }).count()) === 1);
          }
        }
        const shotName = { load: "loading", err: "error" }[name] || name;
        await shot(p, `${shotName}-${width}.png`);
        await c.close();
      }
    }
    // the address alone shows no sample on a live cell
    {
      const { ctx: c, page: p } = await newPage(1440);
      await p.goto(`${BASE}/projects?sample=empty`, { waitUntil: "load" });
      await p.getByTestId("project-row").first().waitFor();
      ck("the sample address alone shows the live cell", (await p.getByTestId("projects-empty").count()) === 0);
      await c.close();
    }
  } finally {
    if (browser) await browser.close();
    daemon.kill();
    fs.rmSync(home, { recursive: true, force: true });
  }
  console.log(`\n${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });

function counts2(page) { return page.getByTestId("tab-count").allInnerTexts(); }
