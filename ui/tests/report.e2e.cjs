/*
 * Browser e2e for TR-1667 (the factory Report page's frame), TR-1668 (its Delivered section),
 * TR-1669 (its Time section), TR-1670 (its Review section), TR-1672 (its Merges section), TR-1673
 * (its Architecture section), TR-1675 (the paragraph at the top), TR-1676 (its Project health section),
 * TR-1684 (its Budget section) and TR-1681 (its Outside the queue section).
 *
 * A scratch factory cell seeded by tests/seed-factory-report.py (8 weeks hold 9 merged tickets, 4 weeks
 * 5). Checked: the menu entry; the page from one read of GET /api/factory/report; the nine section
 * headings, the "cannot see" line and the "API-equivalent" label; each range and each kind of scope
 * changing the address and the figures; Merges' ledger, weekly counts by level, current levels, CSV
 * download and empty state, and the repos it marks for a direct push; Outside the queue's weekly
 * counts by repo, its weeks and repos not read, a repo that cannot be read, the commits with their
 * links, CSV download and empty states; a copied address opening the same view; two dates; a range with
 * no merged ticket; Delivered's six tiles, their change on the weeks before, the lines under them and
 * the two weekly charts, also with reviews and no merge and with nothing delivered; when the pull
 * request facts were last read and the repos the cell cannot read (TR-1679); Time's stage table,
 * its two weekly charts, the start-to-merge histogram and "stuck now" with its links to the question
 * (inside "Waiting for others" on the project page) and to the ticket, also empty; Review's two tiles
 * and two weekly charts, its findings table sorted by each column, its projects with the weeks before,
 * and its recurring findings with the accepted rule marked, also empty and before the first pass;
 * Architecture's weekly table by repo, the Rising mark, the decisions by repo and of none, its empty
 * states and how it is counted (from a response made in the suite); the paragraph without a model key,
 * every number in it a link that brings its figure into view, also from a range that does not hold the
 * week before; a paragraph a model wrote, writing it again and how long the page asks (from responses
 * made in the suite); Budget's rows per project and month against the budget set now, with the reply
 * with no price, one project's alone and the empty state; a scope or a date the cell refuses; a read
 * that fails; at 1440 and 390 wide, and embedded in the desktop (?embed=desktop).
 * Printed (TR-1677), under print media at an A4 page's width: the Save as PDF button; the console and the
 * controls hidden; the head with scope, dates and time, set up to repeat on each page; the "cannot see"
 * line and the cost label; every week of 8, 13 and 62 weeks, in blocks of 8 on one scale; nothing past
 * the page or scrolling; what is kept whole; the light paper from dark, restored after; beforeprint and
 * afterprint; embedded. Where the browser breaks the pages is not checked here.
 * Last, with six projects seeded by tests/seed-factory-health.py: Project health's
 * rows, states, order and rule, whatever the range, none of it on Home or a project page.
 * Run:  npm run build && TARES_E2E_PORT=<free port> node tests/report.e2e.cjs
 * (tares installed in ../.venv or on PATH). Set SHOTS_DIR to keep screenshots. TARES_E2E_PORT
 * (default 8883), MCP port +1. TARES_E2E_CHROME points Playwright at another Chrome binary.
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

const PORT = Number(process.env.TARES_E2E_PORT || 8883);
const BASE = `http://127.0.0.1:${PORT}`;
const SHOTS = process.env.SHOTS_DIR;
const ROUTE = "/api/factory/report";
const SECTIONS = ["health:Project health", "delivered:Delivered", "time:Time", "review:Review", "cost:Cost", "budget:Budget", "merges:Merges",
  "outside_queue:Outside the queue", "architecture:Architecture"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const waited = (n) => `Waiting on a person: ${n}% of stage time.`;
const CANNOT_SEE = "What this report cannot see: Work done outside Tares. "
  + "Your bill: cost is API-equivalent (list prices), not what a subscription charges.";
// after that line, what the page says about the pull request reads (TR-1679)
const lastRead = (at) => `PR facts were last read ${at}.`;
const NOT_READ = "PR facts have not been read yet.";
const cannotRead = (repo) => `The cell cannot read ${repo}, so those PR figures may be missing or old.`;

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

function cleanEnv(extra) {
  const keep = ["PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SHELL", "USER"];
  const env = {};
  for (const k of keep) if (process.env[k] !== undefined) env[k] = process.env[k];
  return { ...env, ...extra };
}

/** A UTC day as the address writes it, and as the page says it. */
const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
const said = (day) => { const d = new Date(`${day}T00:00:00Z`); return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()}, ${d.getUTCFullYear()}`; };
const plus = (day, days) => iso(Date.parse(`${day}T00:00:00Z`) + days * 86_400_000);

(async () => {
  const bin = path.join(REPO, ".venv/bin");
  const tares = fs.existsSync(path.join(bin, "tares")) ? path.join(bin, "tares") : "tares";
  const python = fs.existsSync(path.join(bin, "python")) ? path.join(bin, "python") : "python3";
  const dist = process.env.TARES_UI_DIST || path.join(UI_DIR, "dist");
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "tares-report-e2e-"));
  const base = { PYTHONPATH: REPO, TARES_HOME: home, TARES_PORT: String(PORT), TARES_MCP_PORT: String(PORT + 1),
                 TARES_UI_DIST: dist, TARES_OTLP_GRPC_PORT: "off", TARES_EDITION: "factory",
                 TARES_PR_SYNC_SECONDS: "off" };     // the seed holds the pull request facts: nothing asks GitHub
  const ids = JSON.parse(execFileSync(python, [path.join(__dirname, "seed-factory-report.py"), home, String(PORT),
    String(PORT + 1), dist, tares], { cwd: REPO, encoding: "utf8", env: cleanEnv(base) }).trim().split("\n").pop());
  ck("seeded 3 projects and 2 leads", ["project-a", "project-b", "project-c", "Ada", "Bo"].every((k) => ids[k]), JSON.stringify(ids));

  const daemon = spawn(tares, ["up", "--port", String(PORT), "--data-dir", home], { cwd: REPO, stdio: "ignore",
    env: cleanEnv(base), detached: true });
  console.log(`  daemon: pid ${daemon.pid}, port ${PORT}`);
  let browser;
  try {
    ck("daemon up", await waitFor(`${BASE}/health`));
    browser = await chromium.launch(process.env.TARES_E2E_CHROME ? { executablePath: process.env.TARES_E2E_CHROME } : {});
    const errors = [];
    const fresh = async (width) => {
      const ctx = await browser.newContext({ viewport: { width, height: width === 390 ? 844 : 900 } });
      const page = await ctx.newPage();
      page.on("pageerror", (e) => errors.push(e.message));
      const asked = [];
      page.on("request", (r) => { const u = new URL(r.url()); if (u.pathname === ROUTE) asked.push(u.searchParams); });
      return { ctx, page, asked };
    };
    const overflow = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    // what a chart's own sideways scroll box holds may reach past the window; the box may not
    const inside = (page) => page.evaluate(() => {
      const w = document.documentElement.clientWidth;
      return [...document.querySelectorAll("main *")].every((e) => e.getBoundingClientRect().right <= w + 1
        || !!e.parentElement.closest('[data-week-chart] [role="region"], [data-testid^="merges-"] [role="region"], '
          + '[data-testid^="outside-"] [role="region"], [data-testid="architecture-weeks"] [role="region"], [data-testid="budget-months"] [role="region"], '
          + '[data-testid="health-table"]'));
    });
    const shot = async (page, name) => {
      if (SHOTS) await page.screenshot({ path: path.join(SHOTS, `report-${name}.png`), fullPage: true });
    };
    const text = async (page, id) => (await page.getByTestId(id).innerText()).replace(/\s+/g, " ").trim();
    const count = (page, id) => page.getByTestId(id).count();
    const attr = (page, a) => page.evaluate((n) => document.documentElement.getAttribute(n), a);
    const query = (page) => Object.fromEntries(new URL(page.url()).searchParams);
    const same = (a, b) => JSON.stringify(Object.entries(a).sort()) === JSON.stringify(Object.entries(b).sort());
    const sections = (page) => page.locator('[data-testid^="report-section-"]')
      .evaluateAll((els) => els.map((e) => `${e.dataset.testid.replace("report-section-", "")}:${e.querySelector("h2")?.textContent.trim()}`));
    const pick = async (page, id, name) => {
      await page.getByTestId(id).click();
      await page.getByRole("option", { name, exact: true }).click();
    };
    /** The summary line, once it holds `part`; what it holds after 5 seconds when it never does. */
    const summary = async (page, part) => {
      const found = page.getByTestId("report-summary").filter({ hasText: part });
      try { await found.waitFor({ timeout: 5000 }); } catch { /* the check says what is there */ }
      return (await count(page, "report-summary")) ? text(page, "report-summary") : "(no summary)";
    };
    const says = async (page, label, start) => {
      const got = await summary(page, start);
      ck(label, got.startsWith(start), got);
    };
    /** The address of the one week `back` weeks before this one. */
    const days = (back) => `/report?range=dates&from=${plus(ids.monday, -7 * back)}&to=${plus(ids.monday, -7 * back + 6)}`;
    const open = async (page, to) => {
      await page.goto(`${BASE}${to}`, { waitUntil: "load" });
      await page.getByTestId("factory-report").waitFor();
      await page.waitForLoadState("networkidle");
    };

    // ---- from the menu, and the frame
    {
      const { ctx, page } = await fresh(1440);
      await page.goto(`${BASE}/`, { waitUntil: "load" });
      await page.getByTestId("menu-report").click();
      await page.getByTestId("report-read").waitFor();
      ck("menu: the Report entry opens /report", new URL(page.url()).pathname === "/report"
         && (await text(page, "menu-report")) === "Report", page.url());
      await ctx.close();
    }
    {
      const { ctx, page, asked } = await fresh(1440);
      const oneCall = expectOneCall(page, ROUTE);
      await open(page, "/report");
      await page.getByTestId("report-read").waitFor();
      await oneCall(ck, "frame");
      ck("frame: the title is Report", (await page.locator("h1").first().innerText()).trim() === "Report");
      ck("frame: 8 weeks of the whole factory by default, with a bare address",
         (await text(page, "report-range")) === "Last 8 weeks" && (await text(page, "report-scope")) === "The whole factory"
         && new URL(page.url()).search === "" && asked[0].get("scope") === "factory" && !asked[0].has("from") && !asked[0].has("to"),
         `${page.url()} ${asked[0]}`);
      const first = plus(ids.monday, -49);
      await says(page, "frame: the summary counts the merged tickets and says which weeks",
                 `9 tickets merged. ${waited(14)} ${said(first)} to ${said(plus(ids.monday, 6))}, in weeks that start on Monday (UTC). This week is not over yet.`);
      ck("frame: what the report cannot see, in full, then the last read and the repo the cell cannot read",
         (await text(page, "report-cannot-see")) === `${CANNOT_SEE} ${lastRead(ids.pr_read)} ${cannotRead(ids.vault)}`,
         await text(page, "report-cannot-see"));
      const stamp = page.getByTestId("report-pr-reads").locator("time");
      ck("frame: the last read is a UTC stamp with how long ago in its tooltip",
         (await stamp.count()) === 1 && (await stamp.innerText()).trim() === ids.pr_read
         && /^(just now|\d+\w* ago)$/.test((await stamp.getAttribute("title")) || ""),
         `${await stamp.count()} ${await stamp.getAttribute("title").catch(() => "")}`);
      ck("frame: the repo's name is marked as a person's words",
         (await page.getByTestId("report-pr-reads").locator("[data-user-text]").allInnerTexts()).join() === ids.vault);
      ck("frame: nine section headings in order", (await sections(page)).join("|") === SECTIONS.join("|"), (await sections(page)).join("|"));
      ck("frame: no empty line while tickets were merged", (await count(page, "report-empty")) === 0);
      ck("frame: every section is built",
         (await page.locator('[data-testid^="report-section-"]').filter({ hasText: "This section is not built yet." }).count()) === 0
         && (await count(page, "architecture-counted")) === 1);
      ck("frame: the Cost section says what its amounts are",
         (await text(page, "cost-label")) === "API-equivalent cost: list prices from tares/pricing.py. A subscription crew pays a flat fee.",
         await text(page, "cost-label"));
      ck("frame: no date fields until two dates are asked for", (await count(page, "report-from")) === 0);
      await checkWords(page, ck, "frame @1440");
      ck("frame @1440: no horizontal scroll", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      await shot(page, "frame-1440");

      // ---- range and scope live in the address
      await pick(page, "report-range", "Last 4 weeks");
      await says(page, "range: 4 weeks count 5 merged tickets", `5 tickets merged. ${waited(16)} ${said(plus(ids.monday, -21))}`);
      ck("range: the address says 4 weeks and the read starts three Mondays back or later",
         same(query(page), { range: "4w" }) && asked.at(-1).get("from") >= plus(ids.monday, -21), `${page.url()} ${asked.at(-1)}`);

      await pick(page, "report-scope", "Project: project-b");
      await says(page, "scope: one project counts its own", "2 tickets merged.");
      ck("scope: the address names the project and keeps the range",
         same(query(page), { range: "4w", scope: `project:${ids["project-b"]}` }) && asked.at(-1).get("scope") === `project:${ids["project-b"]}`, page.url());

      const copied = page.url();
      const seen = await text(page, "report-read");
      {
        const other = await fresh(1440);
        await open(other.page, copied.slice(BASE.length));
        await says(other.page, "copied address: the same figures", "2 tickets merged.");
        ck("copied address: the same range, scope and page",
           (await text(other.page, "report-range")) === "Last 4 weeks" && (await text(other.page, "report-scope")) === "Project: project-b"
           && (await text(other.page, "report-read")) === seen, await text(other.page, "report-read"));
        await other.ctx.close();
      }

      await page.goBack();
      await says(page, "back: the view before", "5 tickets merged.");
      ck("back: the address and the pickers follow", same(query(page), { range: "4w" })
         && (await text(page, "report-scope")) === "The whole factory", page.url());

      await pick(page, "report-scope", "Team led by Ada");
      await says(page, "scope: a team counts what its lead's projects merged", "5 tickets merged.");
      ck("scope: the address names the team", same(query(page), { range: "4w", scope: `team:${ids.Ada}` })
         && asked.at(-1).get("scope") === `team:${ids.Ada}`, page.url());

      await pick(page, "report-scope", "My projects");
      await says(page, "scope: my projects on an open cell are all of them", "5 tickets merged.");
      ck("scope: the address says mine", query(page).scope === "mine" && asked.at(-1).get("scope") === "mine", page.url());
      await pick(page, "report-scope", "Team led by Ada");
      await says(page, "scope: back to the team", "5 tickets merged.");

      const now = new Date();
      const quarter = Date.UTC(now.getUTCFullYear(), Math.floor(now.getUTCMonth() / 3) * 3, 1);
      const quarterMonday = iso(quarter - ((new Date(quarter).getUTCDay() + 6) % 7) * 86_400_000);
      await pick(page, "report-range", "This quarter");
      const got = await summary(page, `${said(quarterMonday)} to `);
      ck("range: this quarter starts in the week of its first day and runs to this week",
         got.includes(`${said(quarterMonday)} to ${said(plus(ids.monday, 6))}`) && query(page).range === "quarter"
         && asked.at(-1).get("from") === iso(quarter), `${got} ${asked.at(-1)}`);

      // ---- two dates
      await pick(page, "report-range", "Last 4 weeks");
      await says(page, "dates: starting from 4 weeks", "5 tickets merged.");
      await pick(page, "report-range", "Two dates");
      await page.getByTestId("report-from").waitFor();
      const start = query(page);
      ck("dates: the two fields start from the weeks in view and end today at the latest",
         start.range === "dates" && start.from === plus(ids.monday, -21) && start.to <= iso(Date.now()) && start.to >= ids.monday
         && (await page.getByTestId("report-from").inputValue()) === start.from
         && (await page.getByTestId("report-to").inputValue()) === start.to, JSON.stringify(start));
      await page.getByTestId("report-from").fill(ids.old_monday);
      await says(page, "dates: an earlier first date counts the old ticket too", `10 tickets merged. ${waited(13)} ${said(ids.old_monday)}`);
      ck("dates: the address holds the new date", query(page).from === ids.old_monday, page.url());
      await page.getByTestId("report-to").fill(plus(ids.old_monday, 2));
      await says(page, "dates: one week long, one ticket, said in the singular",
                 `1 ticket merged. ${waited(0)} ${said(ids.old_monday)} to ${said(plus(ids.old_monday, 6))}, in weeks that start on Monday (UTC).`);
      ck("dates: a past range does not say this week is running",
         !(await text(page, "report-summary")).includes("not over"), await text(page, "report-summary"));
      {
        const other = await fresh(1440);
        await open(other.page, page.url().slice(BASE.length));
        await says(other.page, "copied dates: the same figures", "1 ticket merged.");
        ck("copied dates: the same two dates in the fields",
           (await other.page.getByTestId("report-from").inputValue()) === ids.old_monday
           && (await other.page.getByTestId("report-to").inputValue()) === plus(ids.old_monday, 2)
           && (await text(other.page, "report-range")) === "Two dates");
        await other.ctx.close();
      }
      {
        const to = page.getByTestId("report-to");
        const away = () => page.getByRole("heading", { name: "Report", exact: true }).click();
        await to.focus();
        await page.keyboard.press("Delete");
        await away();
        await page.waitForTimeout(300);
        ck("dates: a half-typed date changes nothing and the field comes back",
           query(page).to === plus(ids.old_monday, 2) && (await to.inputValue()) === plus(ids.old_monday, 2),
           `${page.url()} ${await to.inputValue()}`);
        await to.focus();
        for (let part = 0; part < 3; part++) {
          await page.keyboard.press("Delete");
          await page.keyboard.press("ArrowRight");
        }
        await away();
        await says(page, "dates: a last date cleared by hand means today again", `10 tickets merged. ${waited(13)} ${said(ids.old_monday)}`);
        ck("dates: and it leaves the address", !("to" in query(page)) && query(page).from === ids.old_monday, page.url());
        await page.getByTestId("report-from").fill("");
        await says(page, "dates: an emptied first date means the usual weeks", `9 tickets merged. ${waited(14)} ${said(plus(ids.monday, -49))} to `);
        ck("dates: and it leaves the address too", same(query(page), { range: "dates", scope: `team:${ids.Ada}` }), page.url());
      }
      await pick(page, "report-range", "Last 8 weeks");
      await says(page, "range: a preset again, 8 weeks of Ada's team", "9 tickets merged.");
      ck("range: a preset drops the two dates from the address",
         same(query(page), { range: "8w", scope: `team:${ids.Ada}` }) && (await count(page, "report-from")) === 0, page.url());

      // ---- nothing merged
      await pick(page, "report-scope", "Team led by Bo");
      await page.getByTestId("report-empty").waitFor();
      ck("empty: a scope with no merged ticket says so",
         (await text(page, "report-empty")).includes("No ticket was merged in these weeks")
         && !(await text(page, "report-summary")).includes("merged.")
         && !(await text(page, "report-summary")).includes("Waiting on a person"), await text(page, "report-summary"));
      ck("empty: the nine sections stay under that line", (await sections(page)).join("|") === SECTIONS.join("|")
         && await page.evaluate(() => {
           const line = document.querySelector('[data-testid="report-empty"]');
           const first = document.querySelector('[data-testid^="report-section-"]');
           return !!(line && first && line.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING);
         }), (await sections(page)).join("|"));
      ck("empty: the dates and what it cannot see stay, and a scope never read says so",
         (await text(page, "report-summary")).includes("in weeks that start on Monday (UTC).")
         && (await text(page, "report-cannot-see")) === `${CANNOT_SEE} ${NOT_READ} ${cannotRead(ids.vault)}`,
         await text(page, "report-cannot-see"));
      await checkWords(page, ck, "empty @1440");
      await shot(page, "empty-1440");
      await ctx.close();
    }

    // ---- addresses the cell refuses, and ones it reads past
    {
      const { ctx, page } = await fresh(1440);
      await open(page, "/report?scope=project:uc_nope&range=4w");
      await page.getByTestId("report-refused").waitFor();
      ck("refused: an unknown project says so and shows no figure",
         (await text(page, "report-refused")).includes("The report did not load. That project or team does not exist, or you cannot see it.")
         && (await count(page, "report-read")) === 0 && (await text(page, "report-scope")) === "Pick a scope",
         await text(page, "report-refused"));
      await checkWords(page, ck, "refused @1440");
      await shot(page, "refused-1440");
      await page.getByTestId("report-refused").getByRole("button", { name: "Start over" }).click();
      await says(page, "refused: Start over opens the default view", "9 tickets merged.");
      ck("refused: with a bare address", new URL(page.url()).search === "", page.url());

      await open(page, "/report?range=dates&from=2026-13-01");
      await page.getByTestId("report-refused").waitFor();
      ck("refused: a date that is none is said in the cell's words",
         (await text(page, "report-refused")).includes("A date is written as year-month-day, for example 2026-11-25."),
         await text(page, "report-refused"));
      await checkWords(page, ck, "bad date @1440");

      await open(page, "/report?range=forever");
      await says(page, "an unknown range reads the default 8 weeks", "9 tickets merged.");
      ck("an unknown range shows as the default", (await text(page, "report-range")) === "Last 8 weeks", await text(page, "report-range"));
      await ctx.close();
    }

    // ---- a read that fails, and "mine" with no project
    {
      const { ctx, page } = await fresh(1440);
      const failing = /\/api\/factory\/report\?/;
      await page.route(failing, (r) => r.fulfill({ status: 500, contentType: "application/json", body: "{}" }));
      await open(page, "/report");
      await page.getByTestId("report-error").waitFor();
      ck("failed read: says so with Retry", (await text(page, "report-error")).includes("The report did not load. The cell did not answer. Try again in a moment.")
         && (await count(page, "report-read")) === 0, await text(page, "report-error"));
      await checkWords(page, ck, "failed read @1440");
      await page.unroute(failing);
      await page.getByTestId("report-error").getByRole("button", { name: "Retry" }).click();
      await says(page, "failed read: Retry reads again", "9 tickets merged.");

      // the open cell's "mine" is every project, so the answer for someone with none is made here
      await page.route(failing, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        body.scope = { ...body.scope, value: "mine", count: 0 };
        body.range = { ...body.range, merged: 0 };
        await r.fulfill({ response: res, json: body });
      });
      await open(page, "/report?scope=mine");
      await page.getByTestId("report-none-mine").waitFor();
      ck("mine with no project: says what mine means, with no section",
         (await text(page, "report-none-mine")).includes("No project here is yours")
         && (await text(page, "report-none-mine")).includes("Mine means the projects you lead or hold a ticket in. Pick the whole factory to see everything.")
         && (await sections(page)).length === 0 && (await count(page, "report-empty")) === 0, await text(page, "report-none-mine"));
      await checkWords(page, ck, "mine with no project @1440");
      await ctx.close();
    }

    // ---- the paragraph at the top (TR-1675): no model key here, so plain sentences, every number a link
    {
      const last = plus(ids.monday, -7), before = plus(ids.monday, -14);
      const WORDS = "3 tickets were merged, from 2 in the week before. The median time from start to merge was 3 hours, "
        + "from 1 day 2 hours the week before. First-round review pass was 50%, from 100% the week before; the number of "
        + "review rounds per ticket was 1.5, from 1 the week before. API-equivalent cost was $17.00, from at least $6.00 "
        + "the week before. Stuck now, as of the last pass: 7 tickets were in a stage and 6 blocking project questions "
        + "were open. The biggest change against the week before: median time from start to merge.";
      const LINKS = [["3", "merged", last], ["2", "merged", before], ["3 hours", "start_to_merge", last],
        ["1 day 2 hours", "start_to_merge", before], ["50%", "first_pass", last], ["100%", "first_pass", before],
        ["1.5", "rounds", last], ["1", "rounds", before], ["$17.00", "cost", last], ["$6.00", "cost", before],
        ["7", "stuck_tickets", null], ["6", "stuck_questions", null]];
      const PART = { merged: "delivered-merged-weeks", start_to_merge: "delivered-p50-weeks", first_pass: "review-pass-weeks",
        rounds: "review-rounds-weeks", cost: "cost-weeks", stuck_tickets: "stuck-tickets", stuck_questions: "stuck-questions" };
      const words = (page) => text(page, "report-paragraph-text");
      const links = (page) => page.getByTestId("report-paragraph-text").locator("a");
      const link = (page, figure, week) => page.getByTestId("report-paragraph-text")
        .locator(`a[data-figure="${figure}"]${week ? `[data-figure-week="${week}"]` : ""}`);
      /** The figure the page marked: which, in what part, of which week, what it says, and whether it is in view. */
      const reached = async (page) => {
        try { await page.locator("[data-figure-reached]").first().waitFor({ timeout: 5000 }); } catch { /* the check says so */ }
        return page.evaluate(() => {
          const all = document.querySelectorAll("[data-figure-reached]");
          const el = all[0];
          if (!el) return { marked: 0 };
          const row = el.closest("tr");
          const heads = el.closest("table")?.querySelectorAll("thead th[data-week]");
          const week = row?.dataset.week
            ?? (row?.dataset.series ? heads[[...row.querySelectorAll("td")].indexOf(el)]?.dataset.week : null) ?? null;
          const r = el.getBoundingClientRect();
          const at = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height / 2, 20));
          return { marked: all.length, figure: el.dataset.figureReached, part: el.closest("[data-testid]")?.dataset.testid,
            week, series: row?.dataset.series ?? null, says: el.innerText.replace(/\s+/g, " ").trim(),
            focused: document.activeElement === el,
            seen: r.width > 0 && r.top >= 0 && r.top < innerHeight && r.left >= 0 && r.right <= innerWidth + 1 && el.contains(at) };
        });
      };
      /** Whether the marked figure is the one a link names: its part, its week, its number, marked alone,
       *  focused and in view. Stuck lists say how many there are in all. */
      const lands = (label, got, [said_, figure, week]) => ck(label,
        got.marked === 1 && got.figure === figure && got.part === PART[figure] && got.week === week && got.focused && got.seen
        && (week === null ? /5 of 7/.test(got.says) : got.says.includes(said_)), JSON.stringify(got));

      const { ctx, page, asked } = await fresh(1440);
      const oneCall = expectOneCall(page, ROUTE);
      await open(page, "/report");
      await page.getByTestId("report-paragraph").waitFor();
      await oneCall(ck, "paragraph");
      const box = page.getByTestId("report-paragraph");
      ck("paragraph: plain sentences on the last full week, above the summary",
         (await words(page)) === WORDS && (await box.getAttribute("data-week")) === last
         && (await box.getAttribute("data-source")) === "template:no-key" && (await box.getAttribute("data-writing")) === "false"
         && await page.evaluate(() => !!(document.querySelector('[data-testid="report-paragraph"]')
           .compareDocumentPosition(document.querySelector('[data-testid="report-summary"]')) & Node.DOCUMENT_POSITION_FOLLOWING)),
         await words(page));
      ck("paragraph: says who wrote it and that no model key is set, with no button",
         (await text(page, "report-paragraph-state")) === "Written by Tares from these figures."
         && (await text(page, "report-paragraph-why")) === "No model key is set, so these are plain sentences. Set a model key in Settings"
         && (await count(page, "report-paragraph-again")) === 0 && (await count(page, "report-paragraph-stale")) === 0,
         `${await text(page, "report-paragraph-state")} | ${await text(page, "report-paragraph-why")}`);
      const outside = await page.getByTestId("report-paragraph-text").evaluate((p) => {
        const rest = p.cloneNode(true);
        rest.querySelectorAll("a").forEach((a) => a.remove());
        return rest.textContent;
      });
      ck("paragraph: every digit is inside a link", !/\d/.test(outside), outside);
      const found = await links(page).evaluateAll((els) => els.map((a) => [a.textContent, a.dataset.figure, a.dataset.figureWeek ?? null]));
      ck("paragraph: each number links to its figure and week", JSON.stringify(found) === JSON.stringify(LINKS), JSON.stringify(found));
      ck("paragraph: a link says which week's figure it shows",
         (await links(page).first().getAttribute("title")) === `Show the figure for the week of ${said(last)}`,
         await links(page).first().getAttribute("title"));
      await shot(page, "paragraph-1440");
      for (const [i, want] of LINKS.entries()) {
        await page.evaluate(() => scrollTo(0, 0));
        await links(page).nth(i).click();
        await page.waitForFunction((f) => document.querySelector("[data-figure-reached]")?.dataset.figureReached === f, want[1],
                                   { timeout: 5000 }).catch(() => {});
        lands(`paragraph: "${want[0]}" brings ${want[1]}${want[2] ? ` of ${want[2]}` : ""} into view`, await reached(page), want);
        const url = new URL(page.url());
        ck(`paragraph: and the address names it`, url.search === "" && url.hash === `#figure=${want[1]}${want[2] ? `@${want[2]}` : ""}`, page.url());
      }
      await page.evaluate(() => scrollTo(0, 0));
      await links(page).nth(LINKS.length - 1).click();
      lands("paragraph: the same number pressed again brings it back into view", await reached(page), LINKS.at(-1));
      await links(page).first().focus();
      await page.keyboard.press("Enter");
      lands("paragraph: the keyboard follows a number too", await reached(page), LINKS[0]);
      await page.waitForTimeout(300);
      ck("paragraph: figures on the page are reached without another read", asked.length === 1, `${asked.length} reads`);
      await checkWords(page, ck, "paragraph @1440");
      await page.getByTestId("report-paragraph-why").getByRole("link", { name: "Set a model key in Settings" }).click();
      await page.waitForURL(/\/settings/, { timeout: 5000 }).catch(() => {});
      ck("paragraph: the key link opens the model keys in Settings",
         new URL(page.url()).pathname === "/settings" && new URL(page.url()).search === "?tab=providers", page.url());

      // one week on the page: the week before is not there, so its numbers open both weeks
      const oneWeek = days(1);
      const twoWeeks = { range: "dates", from: before, to: plus(last, 6) };
      for (const want of LINKS.filter((l) => l[2] === before)) {
        await open(page, oneWeek);
        await page.getByTestId("report-paragraph").waitFor();
        await link(page, want[1], before).click();
        await page.waitForURL((u) => u.searchParams.get("from") === before, { timeout: 5000 }).catch(() => {});
        lands(`paragraph, one week: "${want[0]}" of the week before opens both weeks at that figure`, await reached(page), want);
        ck("paragraph, one week: the address holds both weeks and the figure, the paragraph is the same",
           same(query(page), twoWeeks) && new URL(page.url()).hash === `#figure=${want[1]}@${before}` && (await words(page)) === WORDS,
           `${page.url()} ${await words(page)}`);
      }
      await page.goBack();
      await page.waitForURL((u) => u.searchParams.get("from") === last, { timeout: 5000 }).catch(() => {});
      ck("paragraph, one week: Back returns to the one week", query(page).from === last, page.url());
      await open(page, oneWeek);
      await page.getByTestId("report-paragraph").waitFor();
      const readsBefore = asked.length;
      await link(page, "merged", last).click();
      lands("paragraph, one week: a number of that week stays on the page", await reached(page), LINKS[0]);
      await page.waitForTimeout(300);
      ck("paragraph, one week: with no other read", asked.length === readsBefore && query(page).from === last, page.url());
      {
        const other = await fresh(1440);
        await open(other.page, `/report#figure=cost@${before}`);
        lands("paragraph: a copied address opens at its figure", await reached(other.page), LINKS[9]);
        await other.ctx.close();
      }
      await open(page, days(0));
      await page.getByTestId("report-read").waitFor();
      ck("paragraph: none for a range with no finished week", (await count(page, "report-paragraph")) === 0);
      await ctx.close();

      {
        const phone = await fresh(390);
        await open(phone.page, "/report");
        await phone.page.getByTestId("report-paragraph").waitFor();
        ck("paragraph @390: fits the window", (await overflow(phone.page)) <= 0 && await inside(phone.page),
           `${await overflow(phone.page)}px over`);
        await shot(phone.page, "paragraph-390");
        for (const want of [LINKS[2], LINKS[9], LINKS[10]]) {
          await phone.page.evaluate(() => scrollTo(0, 0));
          await link(phone.page, want[1], want[2]).click();
          lands(`paragraph @390: "${want[0]}" brings ${want[1]} into view`, await reached(phone.page), want);
        }
        ck("paragraph @390: the page still does not scroll sideways", (await overflow(phone.page)) <= 0, `${await overflow(phone.page)}px over`);
        await checkWords(phone.page, ck, "paragraph @390");
        await phone.ctx.close();
      }
    }

    // ---- the paragraph a model wrote, written again: the answers are made here, the cell has no key
    {
      const REWRITE = /\/api\/factory\/report\/paragraph\/rewrite/;
      const READ = /\/api\/factory\/report\?/;
      const at = `${plus(ids.monday, 0)}T06:05:00Z`;
      const stamp = `${plus(ids.monday, 0)} 06:05Z`;
      const made = (text_, more = {}) => ({ week: plus(ids.monday, -7), writing: false, source: "model", written_at: at,
        can_rewrite: true, stale: false, segments: [{ text: text_ }, { text: "3", figure: "merged", week: plus(ids.monday, -7) },
          { text: " <b>merged</b>." }], ...more });
      const serve = async (page, state) => {
        await page.route(READ, async (r) => {
          state.reads++;
          if (state.fail) {
            state.fail--;
            return r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "made to fail" }) });
          }
          const res = await r.fetch();
          const body = await res.json();
          body.sections.paragraph = state.paragraph;
          await r.fulfill({ response: res, json: body });
        });
      };
      const shown = async (page, part) => {
        const found_ = page.getByTestId("report-paragraph-text").filter({ hasText: part });
        try { await found_.waitFor({ timeout: 8000 }); } catch { /* the check says what is there */ }
        return text(page, "report-paragraph-text");
      };
      {
        const { ctx, page } = await fresh(1440);
        const state = { reads: 0, paragraph: made("First text: ", { stale: true }) };
        const posted = [];
        let answer = { status: 403, json: { detail: "a person asks for the paragraph again, not a station" } };
        await serve(page, state);
        await page.route(REWRITE, async (r) => {
          posted.push(`${r.request().method()} ${new URL(r.request().url()).search}`);
          if (answer.status === 202) state.paragraph = made("First text: ", { writing: true });
          await r.fulfill({ status: answer.status, contentType: "application/json", body: JSON.stringify(answer.json) });
        });
        await open(page, "/report?range=4w");
        await page.getByTestId("report-paragraph").waitFor();
        ck("written: the text as plain text, who wrote it and when, and that figures changed",
           (await text(page, "report-paragraph-text")) === "First text: 3 <b>merged</b>."
           && (await page.getByTestId("report-paragraph-text").locator("b").count()) === 0
           && (await text(page, "report-paragraph-state")) === `Written by Tares from these figures, ${stamp}`
           && (await text(page, "report-paragraph-stale")) === "Some figures changed since it was written."
           && (await count(page, "report-paragraph-why")) === 0, await text(page, "report-paragraph"));
        await checkWords(page, ck, "written paragraph @1440");
        await shot(page, "paragraph-written-1440");
        await page.getByTestId("report-paragraph-again").click();
        await page.getByTestId("report-paragraph-error").waitFor();
        ck("written: a refused ask says the cell's words",
           (await text(page, "report-paragraph-error")) === "a person asks for the paragraph again, not a station",
           await text(page, "report-paragraph-error"));
        answer = { status: 202, json: made("First text: ", { writing: true }) };
        const asks = new URLSearchParams(posted[0].split(" ")[1]);
        await page.getByTestId("report-paragraph-again").click();
        await page.getByTestId("report-paragraph-again").waitFor({ state: "detached", timeout: 5000 }).catch(() => {});
        ck("written: Write again asks once for these weeks and this scope", posted.length === 2 && posted[1].startsWith("POST ")
           && asks.get("scope") === "factory" && asks.get("from") >= plus(ids.monday, -21), posted.join(" | "));
        ck("written: while it is written the old text stays, with no button and no old refusal",
           (await text(page, "report-paragraph-state")) === `Written by Tares from these figures, ${stamp}. Writing it again.`
           && (await count(page, "report-paragraph-again")) === 0 && (await count(page, "report-paragraph-error")) === 0,
           await text(page, "report-paragraph"));
        const sofar = state.reads;
        await page.waitForTimeout(4600);
        ck("written: the page reads again while it is written", state.reads >= sofar + 2, `${state.reads - sofar} reads`);
        state.fail = 1;
        for (let i = 0; i < 50 && state.fail; i++) await page.waitForTimeout(100);
        await page.waitForTimeout(500);
        ck("written: a read that fails meanwhile leaves the page as it is",
           !state.fail && (await count(page, "report-paragraph")) === 1 && (await count(page, "report-error")) === 0,
           `${state.fail} left to fail, ${await count(page, "report-error")} error banners`);
        state.paragraph = made("Second text: ");
        ck("written: the new text arrives by itself", (await shown(page, "Second text")) === "Second text: 3 <b>merged</b>.",
           await text(page, "report-paragraph-text"));
        await page.getByTestId("report-paragraph-again").waitFor({ timeout: 5000 }).catch(() => {});
        const done = state.reads;
        await page.waitForTimeout(4600);
        ck("written: and the page stops reading", state.reads === done && (await count(page, "report-paragraph-again")) === 1,
           `${state.reads - done} more reads`);
        await page.emulateMedia({ media: "print" });
        ck("written: Write again is not printed", !(await page.getByTestId("report-paragraph-again").isVisible()));
        await page.emulateMedia({ media: "screen" });

        for (const [label, more, why] of [
          ["template:rejected", { source: "template:rejected" },
           "The model's text held a number that is not in the figures, so these are plain sentences."],
          ["template", { source: "template" }, "The model did not answer, so these are plain sentences."],
          ["a week not worked out yet", { source: "template", written_at: null, can_rewrite: false },
           "Tares writes this paragraph once it has worked out the week's figures. Until then these are plain sentences."]]) {
          state.paragraph = made("Plain: ", more);
          await open(page, "/report?range=4w");
          await page.getByTestId("report-paragraph-why").waitFor();
          ck(`written: ${label} says why`, (await text(page, "report-paragraph-why")) === why, await text(page, "report-paragraph-why"));
        }
        await ctx.close();
      }
      {
        // a write that never ends, on a clock the suite moves
        const { ctx, page } = await fresh(1440);
        await page.clock.install();
        const state = { reads: 0, paragraph: made("Plain: ", { writing: true, source: "template:no-key", written_at: null }) };
        await serve(page, state);
        await open(page, "/report?range=4w");
        await page.getByTestId("report-paragraph").waitFor();
        ck("writing: says Tares is writing, with plain sentences until then",
           (await text(page, "report-paragraph-state")) === "Tares is writing this paragraph. Until then these are plain sentences."
           && (await count(page, "report-paragraph-why")) === 0, await text(page, "report-paragraph-state"));
        await page.clock.fastForward(121_000);
        const slow = page.getByTestId("report-paragraph-state").filter({ hasText: "longer than usual" });
        await slow.waitFor({ timeout: 5000 }).catch(() => {});
        await page.waitForLoadState("networkidle");
        const stopped = state.reads;
        for (let i = 0; i < 5; i++) { await page.clock.runFor(2500); await page.waitForTimeout(100); }
        ck("writing: after two minutes the page says so and stops reading",
           (await text(page, "report-paragraph-state")) === "Writing is taking longer than usual. Reload the page to see it."
           && state.reads === stopped, `${await text(page, "report-paragraph-state")} ${state.reads - stopped} more reads`);
        await ctx.close();
      }
    }

    // ---- Delivered: the six tiles and the two charts
    {
      const { ctx, page, asked } = await fresh(1440);
      const TILES = ["merged", "prs-merged", "prs-open", "milestones", "projects", "start-to-merge"];
      const NOW = "Open now, whatever the range";
      /** Each tile's lines as read: the label (shown in capitals), the value, then what is under it;
       * nothing for a tile that is not there. */
      const lines = async (id) =>
        ((await count(page, `delivered-${id}`)) ? await page.getByTestId(`delivered-${id}`).innerText() : "")
          .split("\n").map((l) => l.trim()).filter(Boolean);
      const tiles = () => Promise.all(TILES.map(lines));
      const is = async (label, ...want) => {
        const got = await tiles();
        ck(label, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
      };
      /** A chart's value for each week, oldest first; "-" for a week with none. */
      const weekly = (id) => page.getByTestId(`delivered-${id}-weeks`).locator("tr[data-series] td")
        .evaluateAll((cells) => cells.map((c) => (c.querySelector(".sr-only") ? "-" : c.textContent.replace(/\s+/g, " ").trim())));
      const marks = (id, mark) => page.getByTestId(`delivered-${id}-weeks`).locator(`[data-plot] ${mark}`).count();
      const view = async (to) => {
        await open(page, to);
        await page.getByTestId("report-section-delivered").waitFor();
      };
      await view("/report");
      await is("delivered: 8 weeks, with nothing in the 8 weeks before",
        ["TICKETS MERGED", "9", "No figures for the 8 weeks before", "67% passed first review, of 3 tickets first reviewed"],
        ["PRS MERGED", "4", "No figures for the 8 weeks before"],
        ["PRS OPEN", "1", NOW],
        ["MILESTONES ACCEPTED", "3", "No figures for the 8 weeks before"],
        ["PROJECTS WITH A MERGE", "2", "No figures for the 8 weeks before"],
        ["START TO MERGE, P50", "1 hour 30 minutes", "p90 10 hours 36 minutes", "from 8 of 9 merged tickets",
         "No figures for the 8 weeks before", "1.3 review rounds per ticket reviewed"]);
      ck("delivered: a change line on each tile but the open pull requests, and nowhere else",
         (await page.getByTestId("report-section-delivered").locator("[data-change]").count()) === 5
         && (await page.locator("[data-change]").count()) === 5
         && (await page.getByTestId("delivered-prs-open").locator("[data-change]").count()) === 0);
      const tops = await Promise.all(TILES.map(async (id) =>
        Math.round((await page.getByTestId(`delivered-${id}`).boundingBox()).y)));
      ck("delivered: the six tiles sit three to a row",
         tops[0] === tops[1] && tops[1] === tops[2] && tops[3] === tops[4] && tops[4] === tops[5] && tops[3] > tops[0],
         tops.join());
      const series = await page.getByTestId("delivered-merged-weeks").locator("tr[data-series]")
        .evaluateAll((trs) => trs.map((tr) => tr.dataset.series));
      ck("delivered: tickets merged, pull requests merged and opened per week, 0 in a week without one",
         series.join("|") === "Tickets merged|PRs merged|PRs opened"
         && (await weekly("merged")).join("|") === ["0|4|0|0|0|2|3|0", "0|1|0|0|0|1|2|0", "0|1|0|0|1|1|2|0"].join("|")
         && (await marks("merged", "[data-bar]")) === 10,
         `${series} ${await weekly("merged")} ${await marks("merged", "[data-bar]")}`);
      ck("delivered: start to merge per week, no point in a week without a merge",
         (await weekly("p50")).join("|") === "-|1 hour|-|-|-|1 day 2 hours|3 hours|-" && (await marks("p50", "[data-dot]")) === 3,
         `${await weekly("p50")} ${await marks("p50", "[data-dot]")}`);
      const charts = await page.getByTestId("report-section-delivered").locator("[data-week-chart]")
        .evaluateAll((els) => els.map((e) => `${e.dataset.weekChart}:${e.querySelector("figcaption").textContent}`));
      ck("delivered: bars for merged, a line for start to merge",
         charts.join("|") === "bars:Merged and opened per week|lines:Start to merge, p50 per week", charts.join("|"));
      ck("delivered: the running week's column says so far in both charts",
         (await page.getByTestId("report-section-delivered").locator(`th[data-week="${ids.monday}"]`).filter({ hasText: "so far" }).count()) === 2);
      ck("delivered: the whole page still comes from one read", asked.length === 1, `${asked.length} reads`);
      await shot(page, "delivered-8w-1440");

      await view("/report?range=4w");
      await is("delivered: 4 weeks against the 4 weeks before",
        ["TICKETS MERGED", "5", "+1 on the 4 weeks before", "67% passed first review, of 3 tickets first reviewed"],
        ["PRS MERGED", "3", "+2 on the 4 weeks before"],
        ["PRS OPEN", "1", NOW],
        ["MILESTONES ACCEPTED", "1", "-1 on the 4 weeks before"],
        ["PROJECTS WITH A MERGE", "2", "+1 on the 4 weeks before"],
        ["START TO MERGE, P50", "3 hours 30 minutes", "p90 19 hours 24 minutes", "from 4 of 5 merged tickets",
         "+2 hours 30 minutes on the 4 weeks before", "1.3 review rounds per ticket reviewed"]);
      ck("delivered: the running week is said to be unfinished once, in the summary",
         (await text(page, "report-summary")).endsWith("This week is not over yet.")
         && (await page.getByText("This week is not over yet.").count()) === 1,
         `${await page.getByText("This week is not over yet.").count()} times`);
      await checkWords(page, ck, "delivered @1440");
      await shot(page, "delivered-4w-1440");

      await view(`/report?range=4w&scope=project:${ids["project-b"]}`);
      await is("delivered: one project's own figures, the same count, and one of each in the singular",
        ["TICKETS MERGED", "2", "-2 on the 4 weeks before", "100% passed first review, of 1 ticket first reviewed"],
        ["PRS MERGED", "1", "Same as the 4 weeks before"],
        ["PRS OPEN", "1", NOW],
        ["MILESTONES ACCEPTED", "0", "-1 on the 4 weeks before"],
        ["PROJECTS WITH A MERGE", "1", "Same as the 4 weeks before"],
        ["START TO MERGE, P50", "1 day 2 hours", "p90 1 day 2 hours", "from 1 of 2 merged tickets",
         "+1 day 1 hour on the 4 weeks before", "1 review round per ticket reviewed"]);

      await view(`/report?range=4w&scope=project:${ids["project-a"]}`);
      const reads = (await count(page, "report-pr-reads")) ? await text(page, "report-pr-reads") : "(nothing about reads)";
      ck("delivered: a project whose repo is read says only when", reads === lastRead(ids.pr_read), reads);
      await is("delivered: every ticket with a start, and earlier weeks with no merge",
        ["TICKETS MERGED", "3", "+3 on the 4 weeks before", "50% passed first review, of 2 tickets first reviewed"],
        ["PRS MERGED", "2", "+2 on the 4 weeks before"],
        ["PRS OPEN", "0", NOW],
        ["MILESTONES ACCEPTED", "1", "Same as the 4 weeks before"],
        ["PROJECTS WITH A MERGE", "1", "+1 on the 4 weeks before"],
        ["START TO MERGE, P50", "3 hours", "p90 3 hours 48 minutes", "No figures for the 4 weeks before",
         "1.5 review rounds per ticket reviewed"]);

      await view(days(1));
      ck("delivered: one week against the one before it",
         (await tiles())[0][2] === "+1 on the week before", JSON.stringify((await tiles())[0]));
      ck("delivered: a past range says nothing about this week",
         (await page.getByText("This week is not over yet.").count()) === 0 && !(await text(page, "report-section-delivered")).includes("so far"));

      await view(days(30));
      await is("delivered: reviews and no merge read 0 and no value",
        ["TICKETS MERGED", "0", "No figures for the week before", "0% passed first review, of 1 ticket first reviewed"],
        ["PRS MERGED", "0", "No figures for the week before"],
        ["PRS OPEN", "1", NOW],
        ["MILESTONES ACCEPTED", "0", "No figures for the week before"],
        ["PROJECTS WITH A MERGE", "0", "No figures for the week before"],
        ["START TO MERGE, P50", "no value", "No figures for the week before", "1 review round per ticket reviewed"]);
      ck("delivered: and the charts hold a 0 and no point",
         (await weekly("merged")).join("|") === "0|0|0" && (await marks("merged", "[data-bar]")) === 0
         && (await marks("p50", "[data-dot]")) === 0);
      await checkWords(page, ck, "delivered with no merge @1440");
      await shot(page, "delivered-no-merge-1440");

      await view(`/report?scope=team:${ids.Bo}`);
      ck("delivered: an empty range says nothing was delivered, with no tile and no chart",
         (await count(page, "delivered-empty")) === 1 && (await text(page, "delivered-empty")) === "Nothing was delivered in these weeks."
         && (await count(page, "delivered-merged")) === 0 && (await page.locator("[data-week-chart]").count()) === 0,
         await text(page, "report-section-delivered"));

      await view(`/report?range=dates&from=${plus(ids.monday, -7 * 4)}&to=${plus(ids.monday, -7 * 3 + 6)}`);
      await is("delivered: nothing in these weeks after merges in the weeks before reads as the drop",
        ["TICKETS MERGED", "0", "-4 on the 2 weeks before"],
        ["PRS MERGED", "0", "-1 on the 2 weeks before"],
        ["PRS OPEN", "1", NOW],
        ["MILESTONES ACCEPTED", "0", "-2 on the 2 weeks before"],
        ["PROJECTS WITH A MERGE", "0", "-1 on the 2 weeks before"],
        ["START TO MERGE, P50", "no value"]);
      ck("delivered: and the drop keeps its charts, with no sentence",
         (await count(page, "delivered-empty")) === 0 && (await weekly("merged")).join("|") === "0|0|0|0|0|1"
         && (await marks("p50", "[data-dot]")) === 0, await text(page, "report-section-delivered"));
      await checkWords(page, ck, "delivered after a drop to nothing @1440");
      await shot(page, "delivered-drop-1440");

      // earlier medians the seed has none of: a longer one, and one seconds away; then no merge now
      const reading = /\/api\/factory\/report\?/;
      await page.route(reading, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        body.sections.delivered.previous = { merged: 0, prs_merged: 0, milestones_accepted: 0, projects_merged: 0,
          start_to_merge: { p50: null, p90: null, tickets: 0 }, first_pass: { passed: 0, reviewed: 0 }, rounds_per_ticket: null };
        await r.fulfill({ response: res, json: body });
      });
      await view(`/report?scope=team:${ids.Bo}`);
      ck("delivered: earlier figures with nothing delivered still read as nothing delivered",
         (await count(page, "delivered-empty")) === 1 && (await count(page, "delivered-merged")) === 0,
         await text(page, "report-section-delivered"));
      await page.unroute(reading);
      // an accepted milestone is a delivery: with no merge and no review the figures still show
      await page.route(reading, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        body.sections.delivered.milestones_accepted = 1;
        body.sections.delivered.previous = { merged: 0, prs_merged: 0, milestones_accepted: 0, projects_merged: 0,
          start_to_merge: { p50: null, p90: null, tickets: 0 }, first_pass: { passed: 0, reviewed: 0 }, rounds_per_ticket: null };
        await r.fulfill({ response: res, json: body });
      });
      await view(`/report?scope=team:${ids.Bo}`);
      await is("delivered: an accepted milestone and nothing else shows the figures",
        ["TICKETS MERGED", "0", "Same as the 8 weeks before"],
        ["PRS MERGED", "0", "Same as the 8 weeks before"],
        ["PRS OPEN", "0", NOW],
        ["MILESTONES ACCEPTED", "1", "+1 on the 8 weeks before"],
        ["PROJECTS WITH A MERGE", "0", "Same as the 8 weeks before"],
        ["START TO MERGE, P50", "no value", "No figures for the 8 weeks before"]);
      ck("delivered: and a milestone alone keeps the charts, with no empty sentence",
         (await count(page, "delivered-empty")) === 0
         && (await page.getByTestId("report-section-delivered").locator("[data-week-chart]").count()) === 2,
         await text(page, "report-section-delivered"));
      await page.unroute(reading);
      // a pull request alone is something to show: merged, open now, opened in a week, or merged before
      const nothingBefore = { merged: 0, prs_merged: 0, milestones_accepted: 0, projects_merged: 0,
        start_to_merge: { p50: null, p90: null, tickets: 0 }, first_pass: { passed: 0, reviewed: 0 }, rounds_per_ticket: null };
      for (const [label, alter] of [
        ["delivered: a merged pull request and nothing else shows the figures", (d) => { d.prs_merged = 1; }],
        ["delivered: an open pull request and nothing else shows the figures", (d) => { d.prs_open = 1; }],
        ["delivered: an opened pull request and nothing else shows the figures", (d) => { d.weeks[2].prs_opened = 1; }],
        ["delivered: a pull request merged only in the weeks before reads as the drop",
         (d) => { d.previous = { ...nothingBefore, prs_merged: 1 }; }],
      ]) {
        await page.route(reading, async (r) => {
          const res = await r.fetch();
          const body = await res.json();
          alter(body.sections.delivered);
          await r.fulfill({ response: res, json: body });
        });
        await view(`/report?scope=team:${ids.Bo}`);
        ck(label, (await count(page, "delivered-empty")) === 0 && (await count(page, "delivered-prs-merged")) === 1,
           await text(page, "report-section-delivered"));
        await page.unroute(reading);
      }
      // a scope with no pull request has nothing to say about reads; the seed has one in every team
      await page.route(reading, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        body.pr_facts = null;
        await r.fulfill({ response: res, json: body });
      });
      await view("/report");
      ck("delivered: with no pull request in scope the page says nothing about reads",
         (await count(page, "report-pr-reads")) === 0 && (await text(page, "report-cannot-see")) === CANNOT_SEE,
         await text(page, "report-cannot-see"));
      await page.unroute(reading);
      for (const [label, alter, want] of [
        ["delivered: a shorter start to merge reads as a minus", (d) => { d.previous.start_to_merge.p50 = 30.5; },
         "-1 day 3 hours on the 4 weeks before"],
        ["delivered: under a minute apart reads the same", (d) => { d.previous.start_to_merge.p50 = 3.505; },
         "Same as the 4 weeks before"],
        ["delivered: earlier figures and no start time now give no change line",
         (d) => { d.start_to_merge = { p50: null, p90: null, tickets: 0 }; }, undefined],
      ]) {
        await page.route(reading, async (r) => {
          const res = await r.fetch();
          const body = await res.json();
          // an answer with nothing earlier passes as it is and fails the check: a throw in here
          // would end the process with the daemon still running
          if (body.sections.delivered.previous) alter(body.sections.delivered);
          await r.fulfill({ response: res, json: body });
        });
        await view("/report?range=4w");
        const line = page.getByTestId("delivered-start-to-merge").locator("[data-change]");
        const got = (await line.count()) ? (await line.innerText()).trim() : undefined;
        ck(label, got === want, `${got}`);
        await page.unroute(reading);
      }
      await ctx.close();
    }

    // ---- Time: where the stage time went, how long a ticket took, and what is stuck now
    {
      const { ctx, page, asked } = await fresh(1440);
      const view = async (to) => {
        await open(page, to);
        await page.getByTestId("time-stuck").waitFor();
      };
      const flat = (s) => s.replace(/\s+/g, " ").trim();
      /** The rows of a table as read, a "|" between cells; "-" for a cell with no value. */
      const table = (id, rows) => page.getByTestId(id).locator(rows).evaluateAll((trs) => trs.map((tr) =>
        [...tr.cells].map((c) => (c.querySelector(".sr-only") ? "-" : c.textContent.trim())).join("|")));
      const rows = async (id) => (await page.getByTestId(`stuck-${id}-row`).allInnerTexts()).map(flat);
      const of = async (id) => ((await count(page, `stuck-${id}-count`)) ? text(page, `stuck-${id}-count`) : "(no count)");
      const q = ids.questions, t = ids.tickets;

      await view("/report");
      ck("time: the four stages with share, time and the split",
         JSON.stringify(await table("time-stages", "tbody tr")) === JSON.stringify([
           "In progress|67%|1 day 2 hours|0%|100%", "In review|6%|2 hours 30 minutes|20%|80%",
           "Changes asked|1%|30 minutes|0%|100%", "Blocked|26%|10 hours|50%|50%"]), JSON.stringify(await table("time-stages", "tbody tr")));
      ck("time: headed as shares of these four stages, with the note on agent time",
         (await page.getByRole("table", { name: "Share of time in these four stages" }).count()) === 1
         && (await text(page, "time-agent-note")) === "Agent time: Everything not covered by an answered question, including checks and queues. Unfinished stages are not counted.",
         await text(page, "time-agent-note"));
      const share = await table("time-share-weeks", "tr[data-series]");
      ck("time: share per week, a gap in a week with nothing", JSON.stringify(share) === JSON.stringify([
        "In progress|-|100%|-|-|-|62%|67%|-", "In review|-|0%|-|-|-|0%|28%|-",
        "Changes asked|-|0%|-|-|-|0%|5%|-", "Blocked|-|0%|-|-|-|38%|0%|-"]), JSON.stringify(share));
      const held = await table("time-waiting-weeks", "tr[data-series]");
      ck("time: waiting per week and stage, no value where a stage had no time", JSON.stringify(held) === JSON.stringify([
        "In progress|-|0%|-|-|-|0%|0%|-", "In review|-|-|-|-|-|-|20%|-",
        "Changes asked|-|-|-|-|-|-|0%|-", "Blocked|-|-|-|-|-|50%|-|-"]), JSON.stringify(held));
      ck("time: all four lines are drawn in both charts, and the running week says so",
         (await page.getByTestId("time-share-weeks").locator("[data-plot] [data-line]").count()) === 4
         && (await page.getByTestId("time-waiting-weeks").locator("[data-plot] [data-line]").count()) === 4
         && (await page.getByTestId("report-section-time").locator(`th[data-week="${ids.monday}"]`).filter({ hasText: "so far" }).count()) === 2);
      const buckets = await table("time-histogram", "tr[data-bucket]");
      ck("time: one histogram for the range", JSON.stringify(buckets) === JSON.stringify(
        ["Under 1 h||0", "1 to 4 h||6", "4 to 24 h||1", "1 to 3 days||1", "Over 3 days||0"]), JSON.stringify(buckets));
      const bars = await page.getByTestId("time-histogram").locator("rect").evaluateAll((r) => r.map((e) => Math.round(e.getBoundingClientRect().width)));
      ck("time: the histogram's bars follow its counts", bars[0] === 0 && bars[1] > 100 && bars[2] === bars[3]
         && Math.abs(bars[1] - 6 * bars[2]) <= 6 && bars[4] === 0, JSON.stringify(bars));
      ck("time: and says how many merged tickets it holds", (await text(page, "time-histogram-of")) === "from 8 of 9 merged tickets",
         await text(page, "time-histogram-of"));
      ck("time: no change line and no second word about the unfinished week",
         (await page.getByTestId("report-section-time").locator("[data-change]").count()) === 0
         && !(await text(page, "report-section-time")).includes("not over"));
      ck("stuck: as of the last pass, as a stamp, how long ago in the tooltip",
         /^As of \d{4}-\d{2}-\d{2} \d{2}:\d{2}Z$/.test(await text(page, "stuck-as-of"))
         && /^(just now|\d+\w* ago)$/.test((await page.getByTestId("stuck-as-of").getAttribute("title")) || ""),
         `${await text(page, "stuck-as-of")} ${await page.getByTestId("stuck-as-of").getAttribute("title")}`);
      const asking = await rows("questions");
      ck("stuck: the five oldest blocking questions, none addressed to someone else",
         asking.map((r) => (r.match(/(D\d+) · /) || [])[1]).join() === [100, 80, 55, 30, 10].map((h) => q[h]).join()
         && (await of("questions")) === "5 of 7", `${await of("questions")} ${JSON.stringify(asking)}`);
      ck("stuck: a question shows its text, number, project and age",
         asking[0] === `May the crew rotate the signing key? ${q[100]} · No project · Asked 4 days ago`
         && asking[1] === `Which database should the page read? ${q[80]} · project-a · Asked 3 days ago`, JSON.stringify(asking.slice(0, 2)));
      const longest = await rows("tickets");
      ck("stuck: the five tickets longest in one stage",
         longest.map((r) => r.split(" ")[0]).join() === [190, 150, 120, 90, 50].map((h) => t[h]).join()
         && (await of("tickets")) === "5 of 7", `${await of("tickets")} ${JSON.stringify(longest)}`);
      ck("stuck: a ticket shows its number, title, project, stage and age",
         longest[0] === `${t[190]} Move the sync project-a · Moved to in progress 7 days ago`
         && longest[1] === `${t[150]} Read the logs project-b · Moved to review 6 days ago`, JSON.stringify(longest.slice(0, 2)));
      ck("stuck: a question of no project links to Home's row by its desk label, whatever Home files it as (TR-1856)",
         (await page.getByTestId("stuck-questions-row").first().getAttribute("href")) === `/?item=desk:${q[100]}`,
         await page.getByTestId("stuck-questions-row").first().getAttribute("href"));
      ck("time: the whole page still comes from one read", asked.length === 1, `${asked.length} reads`);
      await checkWords(page, ck, "time @1440");
      ck("time @1440: no horizontal scroll", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      await shot(page, "time-8w-1440");

      await view(`/report?scope=project:${ids["project-a"]}`);
      ck("stuck: one project shows its own questions and tickets",
         (await rows("questions")).map((r) => (r.match(/(D\d+) · /) || [])[1]).join() === [80, 30, 5].map((h) => q[h]).join()
         && (await of("questions")) === "3 of 3"
         && (await rows("tickets")).map((r) => r.split(" ")[0]).join() === [190, 120, 50, 5].map((h) => t[h]).join()
         && (await of("tickets")) === "4 of 4", `${JSON.stringify(await rows("questions"))} ${JSON.stringify(await rows("tickets"))}`);

      await view(days(30));
      ck("time: a past range with no stage ended says so, with no table, chart or histogram",
         (await count(page, "time-empty")) === 1 && (await text(page, "time-empty")) === "No stage ended in these weeks."
         && (await count(page, "time-stages")) === 0 && (await count(page, "time-share-weeks")) === 0
         && (await count(page, "time-histogram")) === 0, await text(page, "report-section-time"));
      ck("time: and still shows what is stuck now", (await rows("questions")).length === 5 && (await rows("tickets")).length === 5,
         await text(page, "report-section-time"));

      await view(`/report?scope=team:${ids.Bo}`);
      ck("time: a scope with nothing says all three, with no row and no count",
         (await text(page, "time-empty")) === "No stage ended in these weeks."
         && (await text(page, "stuck-questions")).endsWith("No blocking question is open.")
         && (await text(page, "stuck-tickets")).endsWith("No ticket is in a stage now.")
         && (await count(page, "stuck-questions-row")) === 0 && (await count(page, "stuck-tickets-row")) === 0
         && (await of("questions")) === "(no count)" && (await of("tickets")) === "(no count)",
         await text(page, "report-section-time"));
      await checkWords(page, ck, "time with nothing @1440");
      await shot(page, "time-empty-1440");

      // before the cell's first pass there is no list to show; made here, the seed has passed
      const reading = /\/api\/factory\/report\?/;
      await page.route(reading, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        if (body.sections.time) body.sections.time.stuck = null;
        await r.fulfill({ response: res, json: body });
      });
      await open(page, "/report?range=4w");
      const none = (await count(page, "stuck-not-yet")) ? await text(page, "stuck-not-yet") : "(no line)";
      ck("stuck: before the first pass it says it is not worked out, not that nothing is stuck",
         none === "Stuck now is not worked out yet." && (await count(page, "stuck-questions")) === 0
         && (await count(page, "stuck-as-of")) === 0, none);
      await ctx.close();
    }

    // ---- Review: pass rate and rounds, findings by kind and severity, projects, what keeps coming back
    {
      const { ctx, page, asked } = await fresh(1440);
      const rulesRead = [];     // the page asks for no rules: the report says which row is marked
      page.on("request", (r) => { const u = new URL(r.url()); if (u.pathname === "/api/rule-proposals") rulesRead.push(u.search); });
      const view = async (to) => {
        await open(page, to);
        await page.getByTestId("review-recurring").waitFor();
      };
      const eq = (label, got, want) => ck(label, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
      const split = (s) => s.split("\n").map((l) => l.trim()).filter(Boolean);
      const lines = async (id) => ((await count(page, id)) ? split(await page.getByTestId(id).innerText()) : []);
      const tiles = async () => [await lines("review-first-pass"), await lines("review-rounds")];
      /** A chart's value for each week, oldest first; "-" for a week with none. */
      const weekly = (id) => page.getByTestId(`review-${id}-weeks`).locator("tr[data-series] td")
        .evaluateAll((cells) => cells.map((c) => (c.querySelector(".sr-only") ? "-" : c.textContent.replace(/\s+/g, " ").trim())));
      /** The findings table's rows as a screen reader hears them, a "|" between columns. */
      const findings = () => page.getByTestId("review-findings").locator("[data-finding]")
        .evaluateAll((rows) => rows.map((row) => [...row.children].map((c) => c.textContent.trim()).join("|")));
      /** The sorted column's header: its title, its arrow and what a screen reader hears. */
      const sortedBy = () => page.getByTestId("review-findings").locator("[data-sort][data-sorted]")
        .evaluateAll((buttons) => buttons.map((b) => b.textContent.trim()));
      const press = (column) => page.getByTestId("review-findings").locator(`[data-sort="${column}"]`).click();
      const projects = async () => (await page.getByTestId("review-project-row").allInnerTexts()).map(split);
      const recurring = async () => (await page.getByTestId("recurring-row").allInnerTexts()).map((s) => s.replace(/\s+/g, " ").trim());
      /** A findings row from "Kind|Severity|fixed|open". */
      const row = (s) => { const [kind, severity, fixed, open] = s.split("|"); return `${kind}|${severity}|Fixed ${fixed}|Still open ${open}`; };
      const rows = (...s) => s.map(row);

      await view("/report");
      const REPEATED = ["Error handling example-org/web · 3 tickets", "Missing test example-org/web · 3 tickets · Rule accepted"];
      eq("review: the pass rate and rounds of the range", await tiles(),
         [["PASSED FIRST REVIEW", "67%", "of 3 tickets first reviewed"], ["REVIEW ROUNDS PER TICKET", "1.3"]]);
      eq("review: pass rate per week, no value in a week without a first review", await weekly("pass"),
         ["-", "-", "-", "-", "-", "100%", "50%", "-"]);
      eq("review: rounds per week, no value in a week without a first review", await weekly("rounds"),
         ["-", "-", "-", "-", "-", "1", "1.5", "-"]);
      const charts = await page.getByTestId("report-section-review").locator("[data-week-chart]")
        .evaluateAll((els) => els.map((e) => `${e.dataset.weekChart}:${e.querySelector("figcaption").textContent}`));
      eq("review: two lines, the running week saying so far", [charts,
         await page.getByTestId("report-section-review").locator(`th[data-week="${ids.monday}"]`).filter({ hasText: "so far" }).count()],
         [["lines:Passed first review per week", "lines:Review rounds per ticket per week"], 2]);

      eq("findings: four columns", await page.getByTestId("review-findings").locator("[data-sort]")
         .evaluateAll((buttons) => buttons.map((b) => b.dataset.sort)), ["kind", "severity", "fixed", "open"]);
      eq("findings: by kind and severity, fixed and still open, most open first", [await findings(), await sortedBy()],
         [rows("Missing test|P2|1|2", "Error handling|P3|0|2", "Security|P1|0|1", "Error handling|P2|0|1"),
          ["Still open↓, sorted descending"]]);
      await press("open");
      eq("findings: the sorted column again turns it round, equal rows in the same order", [await findings(), await sortedBy()],
         [rows("Security|P1|0|1", "Error handling|P2|0|1", "Missing test|P2|1|2", "Error handling|P3|0|2"),
          ["Still open↑, sorted ascending"]]);
      await press("kind");
      eq("findings: sorted by kind, A first", [await findings(), await sortedBy()],
         [rows("Error handling|P3|0|2", "Error handling|P2|0|1", "Missing test|P2|1|2", "Security|P1|0|1"),
          ["Kind↑, sorted ascending"]]);
      await press("severity");
      eq("findings: sorted by severity, P1 first", [await findings(), await sortedBy()],
         [rows("Security|P1|0|1", "Missing test|P2|1|2", "Error handling|P2|0|1", "Error handling|P3|0|2"),
          ["Severity↑, sorted ascending"]]);
      await press("fixed");
      eq("findings: sorted by fixed, most first", [await findings(), await sortedBy()],
         [rows("Missing test|P2|1|2", "Error handling|P3|0|2", "Security|P1|0|1", "Error handling|P2|0|1"),
          ["Fixed↓, sorted descending"]]);
      await press("fixed");
      eq("findings: and fewest first", [await findings(), await sortedBy()],
         [rows("Error handling|P3|0|2", "Security|P1|0|1", "Error handling|P2|0|1", "Missing test|P2|1|2"),
          ["Fixed↑, sorted ascending"]]);

      eq("projects: lowest pass rate first, each with the weeks before", await projects(), [
        ["project-a", "50% passed first review · 1.5 review rounds per ticket reviewed · 2 tickets first reviewed",
         "The 8 weeks before: no ticket first reviewed"],
        ["project-b", "100% passed first review · 1 review round per ticket reviewed · 1 ticket first reviewed",
         "The 8 weeks before: no ticket first reviewed"]]);

      eq("recurring: highest count first, its repo, the accepted rule marked and the open one not", await recurring(), REPEATED);
      ck("recurring: headed as the last 30 days, as of the last pass",
         (await page.getByRole("heading", { level: 3, name: "Recurring findings, last 30 days", exact: true }).count()) === 1
         && /^As of \d{4}-\d{2}-\d{2} \d{2}:\d{2}Z$/.test(await text(page, "recurring-as-of")), await text(page, "review-recurring"));
      eq("review: one report read and no read of the rules, sorting included", [asked.length, rulesRead.length], [1, 0]);
      await checkWords(page, ck, "review @1440");
      ck("review @1440: no horizontal scroll", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      await shot(page, "review-8w-1440");

      await view(`/report?range=dates&from=${plus(ids.monday, -7 * 19)}`);
      eq("projects: the weeks before with figures, and without", await projects(), [
        ["project-a", "50% passed first review · 1.5 review rounds per ticket reviewed · 2 tickets first reviewed",
         "The 20 weeks before: no ticket first reviewed"],
        ["project-b", "100% passed first review · 1 review round per ticket reviewed · 1 ticket first reviewed",
         "The 20 weeks before: 0% passed first review · 1 review round per ticket reviewed · 1 ticket first reviewed"]]);

      await view(days(30));
      eq("review: a past week with a review and no finding", [await tiles(), await count(page, "review-findings"),
         (await count(page, "review-no-findings")) ? await text(page, "review-no-findings") : "(no line)", await projects()],
         [[["PASSED FIRST REVIEW", "0%", "of 1 ticket first reviewed"], ["REVIEW ROUNDS PER TICKET", "1"]], 0,
          "No review finding was first raised in these weeks.",
          [["project-b", "0% passed first review · 1 review round per ticket reviewed · 1 ticket first reviewed",
            "The week before: no ticket first reviewed"]]]);
      eq("recurring: the same list whatever range is picked", await recurring(), REPEATED);

      await view(`/report?scope=project:${ids["project-a"]}`);
      eq("recurring: counted over the scope's projects, here under 3 tickets for every kind",
         [(await lines("review-first-pass"))[1], await recurring(), (await count(page, "recurring-none"))], ["50%", [], 1]);

      await view(`/report?scope=team:${ids.Bo}`);
      eq("review: a scope with nothing says all three, with no tile, chart, table or project",
         [await text(page, "review-empty"), await text(page, "review-no-findings"), await text(page, "recurring-none"),
          await count(page, "review-first-pass"), await page.getByTestId("report-section-review").locator("[data-week-chart]").count(),
          await count(page, "review-findings"), await count(page, "review-projects")],
         ["No ticket had its first review in these weeks.", "No review finding was first raised in these weeks.",
          "No finding kind came back on 3 or more tickets in the last 30 days.", 0, 0, 0, 0]);
      await checkWords(page, ck, "review with nothing @1440");
      await shot(page, "review-empty-1440");

      // before the cell's first pass there is no list to show; made here, the seed has passed
      const reading = /\/api\/factory\/report\?/;
      await page.route(reading, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        if (body.sections.review) body.sections.review.recurring = null;
        await r.fulfill({ response: res, json: body });
      });
      await open(page, "/report?range=4w");
      eq("recurring: before the first pass it says it is not worked out, not that nothing came back",
         [(await count(page, "recurring-not-yet")) ? await text(page, "recurring-not-yet") : "(no line)",
          await count(page, "recurring-none"), await count(page, "recurring-row"), await count(page, "recurring-as-of")],
         ["Recurring findings are not worked out yet.", 0, 0, 0]);
      await ctx.close();
    }
    {
      const { ctx, page } = await fresh(390);
      await open(page, "/report");
      await page.getByTestId("review-findings").waitFor();
      const within = await inside(page);
      const widths = await page.getByTestId("review-findings").locator("[data-findings-head], [data-finding]")
        .evaluateAll((els) => els.map((e) => [e.scrollWidth, e.clientWidth]));
      ck("390: the review tiles, findings table, projects and recurring findings fit",
         (await overflow(page)) <= 0 && within && widths.length === 5 && widths.every(([s, c]) => s <= c),
         `${await overflow(page)}px over, inside ${within}, rows ${JSON.stringify(widths)}`);
      await checkWords(page, ck, "review @390");
      await shot(page, "review-8w-390");
      await ctx.close();
    }

    // ---- the Cost section
    {
      const { ctx, page } = await fresh(1440);
      const eq = (label, got, want) => ck(label, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
      const flat = (s) => s.replace(/\s+/g, " ").trim();
      const said_ = async (id) => ((await count(page, id)) ? text(page, id) : "(not there)");
      const rows = async (id) => (await page.getByTestId(id).locator("tbody tr").allInnerTexts()).map(flat);
      const week = async (id, back) => flat((await page.getByTestId(id)
        .locator(`tr[data-week="${plus(ids.monday, -7 * back)}"]`).locator("td").allInnerTexts()).join(" | "));
      const top = async (id) => (await page.getByTestId(`cost-top-${id}-row`).allInnerTexts()).map(flat);
      const view = async (to) => { await open(page, to); await page.getByTestId("cost-counted").waitFor(); };
      const [second, first, third] = ids.costed;
      const a = ids["project-a"], b = ids["project-b"];

      await view("/report");
      eq("cost: the total counts a reply with no price beside it",
         [(await said_("cost-total")).toLowerCase(), await count(page, "cost-narrow"), await count(page, "cost-empty")],
         ["api-equivalent cost at least $23.00 1 reply with no price", 0, 0]);
      eq("cost: the amounts are labelled API-equivalent, with the reason", await said_("cost-label"),
         "API-equivalent cost: list prices from tares/pricing.py. A subscription crew pays a flat fee.");
      eq("cost: spend per week, with the projects in it",
         [await week("cost-weeks", 1), await week("cost-weeks", 2), await week("cost-weeks", 3),
          await page.getByTestId("cost-weeks").locator(`tr[data-week="${plus(ids.monday, -7)}"] [data-bar]`).count(),
          await page.getByTestId("cost-weeks").locator("tbody tr").count()],
         ["project-a $17.00 | $17.00", "project-b at least $3.75 No project $2.25 | at least $6.00", "| $0", 1, 8]);
      eq("cost: spend by project, highest first, adding up to the total", await rows("cost-projects"),
         ["project-a $17.00", "project-b at least $3.75 1 reply with no price", "No project $2.25",
          "Total at least $23.00 1 reply with no price"]);
      eq("cost: spend by role, adding up to the total", await rows("cost-roles"),
         ["Builder at least $18.00 1 reply with no price", "Reviewer $1.50", "Orchestrator $0.5000", "Releaser $0.2500",
          "Own sessions $0.7500", "Other $2.00", "Total at least $23.00 1 reply with no price"]);
      eq("cost: per merged ticket per week, no value in a week with none",
         [await week("cost-per-ticket", 1), await week("cost-per-ticket", 2), await week("cost-per-ticket", 6),
          (await page.getByTestId("cost-per-ticket").locator(`tr[data-week="${plus(ids.monday, -21)}"] td`).first().innerText()).trim()],
         ["3 | $5.67", "2 | at least $1.50 1 ticket with replies with no price", "4 | $0", "0"]);
      eq("cost: per accepted milestone, and what is tied to no ticket",
         [(await said_("cost-per-milestone")).toLowerCase().includes("$5.67 3 milestones accepted in these weeks"),
          (await said_("cost-untied")).toLowerCase().includes("not tied to a ticket, api-equivalent cost $3.00"),
          await said_("cost-no-project")], [true, true, "No project: $2.25"]);
      eq("cost: the most expensive merged tickets, with rounds and time", await top("tickets"), [
        `${second} Add a page project-a · $10.00 · 1 review round · 3 hours from first start to merge`,
        `${first} Add a page project-a · $7.00 · 2 review rounds · 2 hours from first start to merge`,
        `${third} Add a page project-b · at least $3.00 · 1 reply with no price · 1 review round · 1 day 2 hours from first start to merge`]);
      eq("cost: the most expensive milestones", await top("milestones"),
         ["Step 1 project-a · $17.00 · 2 tickets · 3 review rounds · 3 hours from first start to acceptance"]);
      const counted = await said_("cost-counted");
      ck("cost: how it is counted says it is approximate, and the rules",
         ["approximate", "in progress or with changes asked", "A reviewer's reply is split", "open to everyone and in its own project",
          "misses crew replies that carry no project", "mean cost of the tickets first merged that week"].every((p) => counted.includes(p)),
         counted);
      ck("cost: every figure says what it cannot see",
         (await page.getByTestId("report-section-cost").locator("[data-note]").count()) === 8
         && (await page.getByTestId("report-section-cost").locator("[data-note]").evaluateAll((els) => els.every((e) => e.textContent.trim().length > 20))),
         `${await page.getByTestId("report-section-cost").locator("[data-note]").count()}`);
      await checkWords(page, ck, "cost @1440");
      ck("cost @1440: no horizontal scroll", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      if (SHOTS) await page.getByTestId("report-section-cost").screenshot({ path: path.join(SHOTS, "report-cost-1440.png") });

      await page.getByTestId("cost-top-tickets-row").first().click();
      await page.getByTestId("ticket-title").waitFor();
      eq("cost: an expensive ticket opens the ticket", new URL(page.url()).pathname, `/projects/${a}/tickets/${second}`);
      await view("/report");
      await page.getByTestId("cost-top-milestones-row").first().click();
      const row = page.locator(`#milestone-${ids.step}`);
      try { await row.waitFor({ state: "visible", timeout: 5000 }); } catch { /* the check says what is there */ }
      eq("cost: an expensive milestone opens its row on the milestones page",
         [new URL(page.url()).pathname, new URL(page.url()).hash, await row.isVisible()],
         [`/projects/${a}/milestones`, `#milestone-${ids.step}`, true]);

      await view(`/report?scope=project:${b}`);
      eq("cost: one project leaves out what has no project, and says what it misses",
         [await said_("cost-narrow"), await rows("cost-projects"), await count(page, "cost-no-project"),
          (await said_("cost-untied")).includes("$0.7500"), (await top("tickets")).length, await count(page, "cost-top-milestones-row")],
         ["This scope misses crew replies that carry no project.",
          ["project-b at least $3.75 1 reply with no price", "Total at least $3.75 1 reply with no price"], 0, true, 1, 0]);

      await view(`/report?scope=team:${ids.Bo}`);
      eq("cost: a scope with nothing spent says so, with no table of spend and no ticket",
         [await said_("cost-empty"), await count(page, "cost-total"), await count(page, "cost-weeks"),
          await count(page, "cost-roles"), await count(page, "cost-top-tickets-row"), await count(page, "cost-top-milestones-row"),
          (await said_("cost-per-milestone")).toLowerCase().includes("no value 0 milestones accepted")],
         ["No spend was received for these weeks.", 0, 0, 0, 0, 0, true]);
      await checkWords(page, ck, "cost with nothing @1440");

      // before the cell's first pass there are no ticket costs; made here, the seed has passed
      await page.route(/\/api\/factory\/report\?/, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        if (body.sections.cost) body.sections.cost.by_ticket = null;
        await r.fulfill({ response: res, json: body });
      });
      await view("/report?range=4w");
      eq("cost: before the first pass it says ticket costs are not worked out, with the spend shown",
         [await said_("cost-not-yet"), await count(page, "cost-tickets"), await count(page, "cost-total")],
         ["Ticket and milestone costs are not worked out yet.", 0, 1]);
      await ctx.close();
    }
    {
      const { ctx, page } = await fresh(390);
      await open(page, "/report");
      await page.getByTestId("cost-top-milestones-row").first().waitFor();
      const tables = await page.getByTestId("report-section-cost").locator('figure [role="region"]')
        .evaluateAll((els) => els.map((e) => [e.scrollWidth, e.clientWidth]));
      ck("390: the cost tiles, tables and expensive lists fit",
         (await overflow(page)) <= 0 && await inside(page) && tables.length === 4 && tables.every(([s, c]) => s <= c),
         `${await overflow(page)}px over, tables ${JSON.stringify(tables)}`);
      await checkWords(page, ck, "cost @390");
      if (SHOTS) await page.getByTestId("report-section-cost").screenshot({ path: path.join(SHOTS, "report-cost-390.png") });
      await ctx.close();
    }

    // ---- the Budget section
    {
      const { ctx, page } = await fresh(1440);
      const eq = (label, got, want) => ck(label, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
      const flat = (s) => s.replace(/\s+/g, " ").trim();
      const said_ = async (id) => ((await count(page, id)) ? text(page, id) : "(not there)");
      const rows = async () => (await page.getByTestId("budget-months").locator("tbody tr").allInnerTexts()).map(flat);
      const view = async (to) => { await open(page, to); await page.getByTestId("budget-label").waitFor(); };
      const today = iso(Date.now());
      const months = [];     // every calendar month of the default 8 weeks, up to today's
      for (let m = plus(ids.monday, -49).slice(0, 7); m <= today.slice(0, 7); m = plus(`${m}-28`, 7).slice(0, 7)) months.push(m);
      // each project spent in one month: 1 week ago (project-a) and 2 weeks ago (project-b)
      const rowsOf = (name, budget, spentIn, spent) => months.map((m) => `${name} ${MONTHS[Number(m.slice(5)) - 1]} ${m.slice(0, 4)}`
        + `${m === today.slice(0, 7) ? " so far" : ""} ${budget} ${m === spentIn ? spent : "$0.00 0% Within budget"}`);
      const rowsA = rowsOf("project-a", "$20.00", plus(ids.monday, -5).slice(0, 7), "$17.00 85% Warning");
      const rowsB = rowsOf("project-b", "$3.00", plus(ids.monday, -12).slice(0, 7),
                           "$3.75 1 reply with no price, not counted 125% Budget reached");

      await view("/report");
      eq("budget: the amounts are labelled API-equivalent, by calendar month in UTC", await said_("budget-label"),
         "Spend against each project's monthly budget, API-equivalent, by calendar month in UTC.");
      ck("budget: it says when the spend was read", /^As of \d{4}-\d{2}-\d{2} \d{2}:\d{2}Z$/.test(await said_("budget-as-of")),
         await said_("budget-as-of"));
      eq("budget: a row per budgeted project and month, with its share used, its state and the reply with no price",
         await rows(), [...rowsA, ...rowsB]);
      ck("budget: it says each month is compared with the budget set now",
         (await page.getByTestId("report-section-budget").locator("[data-note]").innerText())
           .includes("Each month is compared with the budget set now, not the budget it had then."));
      await checkWords(page, ck, "budget @1440");
      ck("budget @1440: no horizontal scroll", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      if (SHOTS) await page.getByTestId("report-section-budget").screenshot({ path: path.join(SHOTS, "report-budget-1440.png") });

      await view(`/report?scope=project:${ids["project-b"]}`);
      eq("budget: one project's scope has that project's rows alone", await rows(), rowsB);

      await view(`/report?scope=project:${ids["project-c"]}`);
      eq("budget: a project with no budget says so, with no table",
         [await said_("budget-empty"), await count(page, "budget-months")],
         ["No project here has a budget with spend kept for these months. A project's budget is set in its Settings.", 0]);
      await ctx.close();
    }
    {
      const { ctx, page } = await fresh(390);
      await open(page, "/report");
      await page.getByTestId("budget-months").waitFor();
      ck("390: the budget table stays inside the page", (await overflow(page)) <= 0 && await inside(page),
         `${await overflow(page)}px over`);
      await checkWords(page, ck, "budget @390");
      if (SHOTS) await page.getByTestId("report-section-budget").screenshot({ path: path.join(SHOTS, "report-budget-390.png") });
      await ctx.close();
    }

    // ---- the Merges section
    {
      const { ctx, page } = await fresh(1440);
      const eq = (label, got, want) => ck(label, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
      const flat = (s) => s.replace(/\s+/g, " ").trim();
      const said_ = async (id) => ((await count(page, id)) ? text(page, id) : "(not there)");
      const view = async (to) => { await open(page, to); await page.getByTestId("merges-counted").waitFor(); };
      const [unrecorded, second, first, third] = ids.merged;
      const a = ids["project-a"], b = ids["project-b"];
      const lines = page.getByTestId("merges-ledger").locator("tbody tr");
      const keys = () => lines.evaluateAll((els) => els.map((e) => e.dataset.merge.replace("example-org/web", "")));
      const column = async (name) => (await lines.locator(`[data-${name}]`).allInnerTexts()).map(flat);
      const levels = async () => (await page.getByTestId("merges-levels").locator("li").allInnerTexts()).map(flat);
      const byWeek = async (back) => flat((await page.getByTestId("merges-weeks")
        .locator(`tr[data-week="${plus(ids.monday, -7 * back)}"] td`).allInnerTexts()).join(" | "));

      await view("/report");
      eq("merges: newest first, one line for each merge through the queue", await keys(), ["#4", "#2", "#1", "#3"]);
      eq("merges: each change names its ticket, project and pull request", await column("merged-ticket"), [
        `${unrecorded} Add a page project-b example-org/web #4`, `${second} Add a page project-a example-org/web #2`,
        `${first} Add a page project-a example-org/web #1`, `${third} Add a page project-b example-org/web #3`]);
      eq("merges: the level of each merge, as it was then", await column("level"),
         ["Level not recorded", "L4: merges alone", "L3: a person approves", "L3: a person approves"]);
      eq("merges: the gate on the reviewed commit, and what CI said", await column("gate"),
         ["not recorded", "Reviewer's pass, No CI", "Reviewer's pass, CI passed", "Merged outside Tares, CI passed"]);
      eq("merges: the reviewed and the merged commit", await column("commits"),
         ["reviewed not recorded merged not recorded", "reviewed abc1234 merged fee0002",
          "reviewed abc1234 merged fee0001", "reviewed abc1234 merged fee0003"]);
      eq("merges: review rounds", await column("rounds"), ["not recorded", "1", "2", "not recorded"]);
      eq("merges: who approved", await column("approver"),
         ["Approver not recorded", "None needed", "Ada", "Approver not recorded"]);
      eq("merges: merges per week by level",
         [await byWeek(0), await byWeek(1), await byWeek(2), await byWeek(3),
          await page.getByTestId("merges-weeks").locator("tbody tr").count(),
          await page.getByTestId("merges-weeks").locator(`tr[data-week="${ids.monday}"] th`).filter({ hasText: "so far" }).count()],
         ["0 | 0 | 1", "1 | 1 | 0", "1 | 0 | 0", "0 | 0 | 0", 8, 1]);
      eq("merges: the count, with no empty text", [await said_("merges-shown"), await count(page, "merges-empty")],
         ["4 merges in these weeks, newest first.", 0]);
      eq("merges: each handed-over project's level now", await levels(), ["project-a · L4: merges alone"]);
      eq("merges: the ledger's header names the repo with direct pushes and how many",
         [await said_("merges-pushes"), await page.getByTestId("merges-ledger").getByTestId("merges-pushes").count()],
         ["Direct pushes in these weeks, past the merge queue: example-org/web (2).", 1]);
      const counted = await said_("merges-counted");
      ck("merges: how it is counted says what is left out and what each column means",
         ["listed under Outside the queue", "can differ from Delivered", "the one that passed the gate", "At L4 no approval is needed"]
           .every((p) => counted.includes(p)), counted);

      const [file] = await Promise.all([page.waitForEvent("download", { timeout: 10000 }),
                                        page.getByTestId("merges-csv").click()]);
      const csv = fs.readFileSync(await file.path(), "utf8").trim().split(/\r?\n/);
      ck("merges: the CSV downloads with a header and every merge, whole commit ids included",
         /^merges-\d{4}-\d{2}-\d{2}-to-\d{4}-\d{2}-\d{2}\.csv$/.test(file.suggestedFilename()) && csv.length === 5
         && csv[0].startsWith("Merged at (UTC),Project,Ticket,Title,Repository,Pull request,Level,Gate,")
         && csv[3].includes(`project-a,${first},Add a page,example-org/web,1,`)
         && csv[3].includes(`${"abc1234".padEnd(40, "0")},${"fee0001".padEnd(40, "0")},2,Ada`),
         `${file.suggestedFilename()} ${JSON.stringify(csv)}`);
      await checkWords(page, ck, "merges @1440");
      ck("merges @1440: no horizontal scroll", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      if (SHOTS) await page.getByTestId("report-section-merges").screenshot({ path: path.join(SHOTS, "report-merges-1440.png") });

      await lines.filter({ hasText: "#1" }).getByRole("link", { name: first }).click();
      await page.getByTestId("ticket-title").waitFor();
      eq("merges: a ticket opens the ticket", new URL(page.url()).pathname, `/projects/${a}/tickets/${first}`);

      await view("/report?range=4w");
      eq("merges: the mark counts the pushes of the weeks in view", await said_("merges-pushes"),
         "Direct pushes in these weeks, past the merge queue: example-org/web (1).");
      await view(days(5));
      eq("merges: a push is marked in weeks with no merge through the queue too",
         [await said_("merges-pushes"), await count(page, "merges-empty"), await count(page, "merges-ledger")],
         ["Direct pushes in these weeks, past the merge queue: example-org/web (1).", 1, 0]);
      await view(days(2));
      eq("merges: no mark in weeks with no direct push", await count(page, "merges-pushes"), 0);

      await view(`/report?scope=project:${b}`);
      eq("merges: one project's own merges, and no level for a project not handed over",
         [await keys(), await count(page, "merges-levels"), await count(page, "merges-pushes")], [["#4", "#3"], 0, 0]);

      await view(`/report?scope=team:${ids.Bo}`);
      eq("merges: a scope with no merge says so, with no table and no download",
         [await said_("merges-empty"), await count(page, "merges-ledger"), await count(page, "merges-weeks"),
          await count(page, "merges-csv"), await count(page, "merges-levels")],
         ["Nothing was merged through the merge queue in these weeks.", 0, 0, 0, 0]);
      await checkWords(page, ck, "merges with nothing @1440");

      // more merges than the page lists
      await page.route(/\/api\/factory\/report\?/, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        if (body.sections.merges) body.sections.merges.total = 1234;
        await r.fulfill({ response: res, json: body });
      });
      await view("/report?range=4w");
      eq("merges: when there are more than the page lists, it says so", await said_("merges-shown"),
         "Showing the newest 4 of 1,234 merges. The CSV holds all of them.");
      await ctx.close();
    }
    {
      const { ctx, page } = await fresh(390);
      await open(page, "/report");
      await page.getByTestId("merges-ledger").waitFor();
      const box = await page.getByTestId("merges-ledger").locator('[role="region"]')
        .evaluate((e) => [e.scrollWidth, e.clientWidth]);
      const button = await page.getByTestId("merges-csv").boundingBox();
      ck("390: the ledger scrolls inside its own box and the CSV button is in the window",
         (await overflow(page)) <= 0 && await inside(page) && box[0] > box[1]
         && !!button && button.x >= 0 && button.x + button.width <= 390,
         `${await overflow(page)}px over, box ${JSON.stringify(box)}, button ${JSON.stringify(button)}`);
      await checkWords(page, ck, "merges @390");
      if (SHOTS) await page.getByTestId("report-section-merges").screenshot({ path: path.join(SHOTS, "report-merges-390.png") });
      await ctx.close();
    }

    // ---- the Outside the queue section
    {
      const { ctx, page } = await fresh(1440);
      const csvAsked = [];       // each request for the file, which the page makes only on the button
      page.on("request", (r) => { if (r.url().includes("/api/factory/report/outside-queue.csv")) csvAsked.push(r.url()); });
      const eq = (label, got, want) => ck(label, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
      const flat = (s) => s.replace(/\s+/g, " ").trim();
      const said_ = async (id) => ((await count(page, id)) ? text(page, id) : "(not there)");
      const view = async (to) => { await open(page, to); await page.getByTestId("outside-counted").waitFor(); };
      const a = ids["project-a"], b = ids["project-b"];
      const repo = (name) => page.locator(`[data-outside-repo="${name}"]`);
      const line = async (name, selector) => ((await repo(name).locator(selector).count())
        ? flat(await repo(name).locator(selector).innerText()) : "(not there)");
      const week = async (back) => (await repo("example-org/web")
        .locator(`tr[data-week="${plus(ids.monday, -7 * back)}"] td`).allInnerTexts()).map(flat).join(" | ");
      const total = async () => (await repo("example-org/web").locator("tr[data-total] td").allInnerTexts()).map(flat).join(" | ");
      const commits = page.getByTestId("outside-commits").locator("tbody tr");
      const column = async (name) => (await commits.locator(name).allInnerTexts()).map(flat);
      const full = (start) => start.padEnd(40, "0");
      /** The Wednesday `back` weeks before this week's, as a day. */
      const wed = (back) => plus(ids.monday, 2 - 7 * back);

      await view("/report");
      eq("outside: the repos of the projects in scope, by name",
         await page.locator("[data-outside-repo]").evaluateAll((els) => els.map((e) => e.dataset.outsideRepo)),
         ["example-org/api", "example-org/app", "example-org/web"]);
      eq("outside: a repo that cannot be read is named, with why, and has no counts",
         [(await line("example-org/api", "[data-error]")).replace(/Tried \d+m ago/, "Tried Nm ago"),
          await repo("example-org/api").locator("table").count()],     // the minutes run on while the suite does
         ["This repo could not be read: GitHub shows no such repository to this credential. Tried Nm ago.", 0]);
      const tried = await line("example-org/api", "[data-error]");
      eq("outside: a repo not read yet says so",
         [await line("example-org/app", "[data-unread]"), await repo("example-org/app").locator("table").count()],
         ["Not read yet. Tares reads it within 15 minutes.", 0]);
      ck("outside: a repo that was read says when", /^Read \d+m ago\.$/.test(await line("example-org/web", "[data-read]")),
         `${await line("example-org/web", "[data-read]")} / ${tried}`);
      eq("outside: commits per week by how they got to the default branch, the weeks before the first read not read",
         [await week(7), await week(6), await week(5), await week(4), await week(3), await week(2), await week(1), await week(0)],
         ["Not read", "Not read", "0 | 0 | 1", "0 | 0 | 0", "0 | 1 | 0", "0 | 1 | 0", "2 | 0 | 1", "0 | 0 | 0"]);
      eq("outside: the totals of the weeks that were read", await total(), "2 | 2 | 2");
      eq("outside: the first week read says from which day, and this week is not over",
         [(await repo("example-org/web").locator(`tr[data-week="${plus(ids.monday, -35)}"] th`).innerText()).includes(`from ${said(wed(5))}`),
          (await repo("example-org/web").locator(`tr[data-week="${ids.monday}"] th`).innerText()).includes("so far")],
         [true, true]);
      eq("outside: the commits outside the queue, newest first, with no commit of the queue",
         await commits.evaluateAll((els) => els.map((e) => e.dataset.commit)),
         [full("ccc0001"), full("fee0003"), full("bbb0041"), full("ccc0002")]);
      eq("outside: the short id of each commit", await column("[data-sha]"), ["ccc0001", "fee0003", "bbb0041", "ccc0002"]);
      eq("outside: who wrote each, and when that is not known", await column("[data-author]"),
         ["ada-example", "ada-example", "bo-example", "not recorded"]);
      eq("outside: the first line of each message", (await column("[data-subject]")).slice(0, 3),
         ["Change the header by hand", "Add a page (#3)", "=SUM(1) is not a total (#41)"]);
      eq("outside: the kind in words, and the pull request",
         await commits.evaluateAll((els) => els.map((e) => [e.querySelector("[data-kind]").textContent,
           e.querySelector("[data-pr]")?.textContent ?? ""].join(" ").trim())),
         ["Direct push", "Pull request merged outside the queue #3", "Pull request merged outside the queue #41", "Direct push"]);
      eq("outside: the commit time in UTC", (await commits.first().locator("th").innerText()).trim(), `${wed(1)} 09:00Z`);
      eq("outside: each commit links to its page on GitHub",
         await commits.locator("[data-sha] a").evaluateAll((els) => els.map((e) => e.href)),
         ["ccc0001", "fee0003", "bbb0041", "ccc0002"].map((s) => `https://github.com/example-org/web/commit/${full(s)}`));
      eq("outside: the count, with no empty text", [await said_("outside-shown"), await count(page, "outside-empty")],
         ["4 commits outside the merge queue in these weeks, newest first.", 0]);
      const counted = await said_("outside-counted");
      ck("outside: how it is counted says the rule, the three kinds, the time, how far back and which repos",
         ["first-parent line", "Merge queue means", "merged outside the queue means", "Direct push means", "commit date",
          "goes back 26 weeks", "The repos are those on the lists"].every((p) => counted.includes(p)), counted);

      const askedBefore = csvAsked.length;
      const [file] = await Promise.all([page.waitForEvent("download", { timeout: 10000 }),
                                        page.getByTestId("outside-csv").click()]);
      const csv = fs.readFileSync(await file.path(), "utf8").trim().split(/\r?\n/);
      eq("outside: the page's read carries no file: it is asked for once, on the button, for the scope and range shown",
         [askedBefore, csvAsked.length, /[?&]scope=factory(&|$)/.test(csvAsked[0] || "")
          && /[?&]from=\d{4}-\d{2}-\d{2}/.test(csvAsked[0] || "") && /[?&]to=\d{4}-\d{2}-\d{2}/.test(csvAsked[0] || "")],
         [0, 1, true]);
      ck("outside: the CSV downloads with a header and every commit outside the queue, a formula held back",
         /^outside-queue-\d{4}-\d{2}-\d{2}-to-\d{4}-\d{2}-\d{2}\.csv$/.test(file.suggestedFilename()) && csv.length === 5
         && csv[0] === "Committed at (UTC),Repository,Commit,Author,First line,Kind,Pull request"
         && csv[1].endsWith(`,example-org/web,${full("ccc0001")},ada-example,Change the header by hand,Direct push,none`)
         && csv[3].includes(`,bo-example,'=SUM(1) is not a total (#41),Pull request merged outside the queue,41`)
         && csv[4].includes(`,${full("ccc0002")},not recorded,`),
         `${file.suggestedFilename()} ${JSON.stringify(csv)}`);
      // the file cannot be made: no download, and the person is told why
      const refusing = /\/api\/factory\/report\/outside-queue\.csv/;
      await page.route(refusing, (r) => r.fulfill({ status: 400, contentType: "application/json",
                                                    body: JSON.stringify({ detail: "A scope is mine, factory, team:<id> or project:<id>." }) }));
      let downloaded = false;
      const sawDownload = () => { downloaded = true; };
      page.on("download", sawDownload);
      await page.getByTestId("outside-csv").click();
      await page.getByTestId("outside-csv-error").waitFor({ timeout: 10000 });
      ck("outside: a file that cannot be made says why and saves nothing",
         !downloaded && flat(await text(page, "outside-csv-error")).startsWith("The file could not be made: A scope is mine"),
         `${downloaded} ${await text(page, "outside-csv-error")}`);
      page.off("download", sawDownload);
      await page.unroute(refusing);
      await checkWords(page, ck, "outside @1440");
      ck("outside @1440: no horizontal scroll", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      if (SHOTS) await page.getByTestId("report-section-outside_queue").screenshot({ path: path.join(SHOTS, "report-outside-1440.png") });

      await view(`/report?scope=project:${a}`);
      eq("outside: one project's own repos", await page.locator("[data-outside-repo]").count(), 3);
      await view(`/report?scope=project:${b}`);
      eq("outside: a scope whose projects list no repo says so, with no table and no download",
         [await said_("outside-no-repos"), await count(page, "outside-repos"), await count(page, "outside-commits"),
          await count(page, "outside-csv"), await count(page, "outside-empty")],
         ["No project in this scope lists a repo, so there is no commit to count.", 0, 0, 0, 0]);
      await checkWords(page, ck, "outside with no repo @1440");

      await view(days(0));
      eq("outside: weeks with nothing outside the queue say so",
         [await said_("outside-empty"), await total(), await count(page, "outside-commits"), await count(page, "outside-csv")],
         ["No commit outside the merge queue in the weeks that were read.", "0 | 0 | 0", 0, 0]);
      await view(days(7));
      eq("outside: a week before the first read is not read, never zero or empty",
         [await week(7), await total(), await count(page, "outside-empty"), await count(page, "outside-commits")],
         ["Not read", "Not read", 0, 0]);

      // a read that failed after good ones, more commits than the page lists, and no address to link to
      await page.route(/\/api\/factory\/report\?/, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        const d = body.sections.outside_queue;
        if (d) {
          d.total = 1234;
          d.rows = d.rows.map((c) => ({ ...c, url: null }));
          for (const x of d.repos) if (x.repo === "example-org/web") x.error = "GitHub answered 502";
        }
        await r.fulfill({ response: res, json: body });
      });
      await view("/report?range=4w");
      ck("outside: a later read that failed says why and keeps the counts of the reads before",
         /^This repo could not be read: GitHub answered 502\. Tried \d+m ago\. The counts are from the reads before that\.$/
           .test(await line("example-org/web", "[data-error]")) && (await total()) === "2 | 2 | 1",
         `${await line("example-org/web", "[data-error]")} / ${await total()}`);
      eq("outside: when there are more than the page lists, it says so", await said_("outside-shown"),
         "Showing the newest 3 of 1,234 commits. The CSV holds all of them.");
      await page.unroute(/\/api\/factory\/report\?/);
      await page.route(/\/api\/factory\/report\?/, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        const d = body.sections.outside_queue;
        if (d) { d.total = 12345; d.csv_limit = 10000; d.rows = d.rows.map((c) => ({ ...c, url: null })); }
        await r.fulfill({ response: res, json: body });
      });
      await view("/report?range=4w");
      eq("outside: past what the CSV holds, it says the CSV has the newest of them", await said_("outside-shown"),
         "Showing the newest 3 of 12,345 commits. The CSV holds the newest 10,000.");
      eq("outside: a commit with no known address is not a link",
         [await commits.locator("[data-sha] a").count(), (await column("[data-sha]"))[0]], [0, "ccc0001"]);
      await ctx.close();
    }
    {
      const { ctx, page } = await fresh(390);
      await open(page, "/report");
      await page.getByTestId("outside-commits").waitFor();
      const box = await page.getByTestId("outside-commits").locator('[role="region"]')
        .evaluate((e) => [e.scrollWidth, e.clientWidth]);
      const button = await page.getByTestId("outside-csv").boundingBox();
      ck("390: the commit list scrolls inside its own box and its CSV button is in the window",
         (await overflow(page)) <= 0 && await inside(page) && box[0] > box[1]
         && !!button && button.x >= 0 && button.x + button.width <= 390,
         `${await overflow(page)}px over, box ${JSON.stringify(box)}, button ${JSON.stringify(button)}`);
      await checkWords(page, ck, "outside @390");
      if (SHOTS) await page.getByTestId("report-section-outside_queue").screenshot({ path: path.join(SHOTS, "report-outside-390.png") });
      await ctx.close();
    }

    // ---- the links of "stuck now", on a phone so the row has to be scrolled to
    {
      const { ctx, page } = await fresh(390);
      const q = ids.questions, t = ids.tickets;
      const project = `/projects/${ids["project-a"]}`;
      await open(page, "/report");
      await page.getByTestId("stuck-tickets").waitFor();
      ck("390: the stage table, histogram and stuck lists fit",
         (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      const broken = await page.getByTestId("time-stages").locator("th, td").evaluateAll((cells) => cells.flatMap((c) => {
        const out = [];
        const walk = document.createTreeWalker(c, NodeFilter.SHOW_TEXT);
        for (let n = walk.nextNode(); n; n = walk.nextNode()) {
          if (n.parentElement.closest(".sr-only")) continue;
          for (const m of n.textContent.matchAll(/\S+/g)) {
            const r = document.createRange();
            r.setStart(n, m.index);
            r.setEnd(n, m.index + m[0].length);
            if (r.getClientRects().length > 1) out.push(m[0]);
          }
        }
        return out;
      }));
      ck("390: no word of the stage table is split over two lines", broken.length === 0, broken.join(" "));
      await shot(page, "time-8w-390");

      await page.goto(`${BASE}${project}`, { waitUntil: "networkidle" });
      await page.getByTestId("waiting-others-toggle").waitFor();
      ck("links: the project page starts with Waiting for others closed",
         (await page.getByTestId("waiting-other-row").filter({ visible: true }).count()) === 0);

      await open(page, "/report");
      await page.getByTestId("stuck-questions-row").filter({ hasText: `${q[30]} · ` }).click();
      const row = page.locator(`[data-desk~="${q[30]}"]`);
      let shown = false;
      try {
        await row.waitFor({ state: "visible", timeout: 5000 });
        await page.waitForFunction((label) => {
          const el = document.querySelector(`[data-desk~="${label}"]`);
          const r = el?.getBoundingClientRect();
          // gone to the row (near the top, or the page scrolls no further), and not under the top bar
          return !!r && (r.top < 120 || document.documentElement.scrollHeight - innerHeight - scrollY <= 1)
            && r.top < innerHeight - 40 && el.contains(document.elementFromPoint(r.left + 4, r.top + 2));
        }, q[30], { timeout: 5000 });
        shown = true;
      } catch { /* the check says where it ended */ }
      ck("links: a question opens its project page at the row, clear of the top bar",
         new URL(page.url()).pathname === project && new URL(page.url()).hash === `#desk-${q[30]}` && shown
         && (await row.innerText()).includes("May the crew delete"),
         `${page.url()} ${JSON.stringify(await row.count() ? await row.boundingBox() : null)}`);
      await shot(page, "link-question-390");
      ck("links: the opened rows fit a phone, a long unbroken name included",
         (await page.getByTestId("waiting-other-row").filter({ visible: true }).count()) === 3
         && (await overflow(page)) <= 0, `${await overflow(page)}px over`);

      await open(page, "/report");
      await page.getByTestId("stuck-tickets-row").filter({ hasText: "Move the sync" }).click();
      await page.getByTestId("ticket-title").waitFor();
      ck("links: a ticket opens the ticket",
         new URL(page.url()).pathname === `${project}/tickets/${t[190]}` && (await text(page, "ticket-title")) === "Move the sync",
         `${page.url()} ${await text(page, "ticket-title")}`);

      await open(page, "/report");
      await page.getByTestId("stuck-questions-row").first().click();
      // Home answers a question of no project in place (TR-1856): the link opens Home at its row
      const marked = page.getByTestId("home-focus-label");
      try { await marked.waitFor({ timeout: 10000 }); } catch { /* the check says what is there */ }
      ck("links: a question of no project opens Home at that question",
         new URL(page.url()).pathname === "/" && new URL(page.url()).searchParams.get("item") === `desk:${q[100]}`
         && await marked.isVisible(),
         `${page.url()} ${JSON.stringify(await page.locator("h1").allInnerTexts())}`);
      await ctx.close();
    }

    // ---- Architecture: drawn from a section made here, so each case is on one page
    {
      const four = (...counts) => counts.map((n, i) => ({ week: plus(ids.monday, -7 * (3 - i)), count: n }));
      const long = "acme/a-repository-whose-name-has-no-break-in-it-and-is-longer-than-a-phone-is-wide";
      const day = plus(ids.monday, -7);
      const decision = (question, more = {}) => ({ project: ids["project-a"], name: "project-a", question,
        answer: "Keep them apart", person: { id: ids.Ada, name: "Ada" }, at: `${day}T12:00:00Z`, tickets: ["T1", "T2"],
        ...more });
      const row = (repo, rising, weeks, decisions = [], decided = decisions.length) => ({ repo, rising, weeks,
        total: weeks.reduce((sum, w) => sum + w.count, 0), decisions, decisions_total: decided });
      const NONE = { decisions: [], decisions_total: 0 };
      const FULL = {
        repos: [row("acme/api", true, four(1, 2, 3, 0), [1, 2, 3, 4, 5].map((n) => decision(`Question ${n}?`)), 7),
                row(long, false, four(0, 0, 1500, 0)),
                row(null, false, four(0, 0, 2, 0))],
        unplaced: { decisions: [decision("Which name?", { answer: "", person: null, tickets: [] })], decisions_total: 1 },
      };
      const drawn = async (width, architecture) => {
        const opened = await fresh(width);
        await opened.page.route(/\/api\/factory\/report\?/, async (r) => {
          const res = await r.fetch();
          const body = await res.json();
          body.sections.architecture = architecture;
          await r.fulfill({ response: res, json: body });
        });
        await open(opened.page, "/report?range=4w");
        await opened.page.getByTestId("architecture-counted").waitFor();
        return opened;
      };

      {
        const { ctx, page } = await drawn(1440, FULL);
        const section = page.getByTestId("report-section-architecture");
        const table = page.getByTestId("architecture-weeks");
        const heads = await table.locator("th[data-week]").allTextContents();
        ck("architecture: a column for each week, the running one marked so far",
           JSON.stringify(heads) === JSON.stringify([21, 14, 7].map((n) => said(plus(ids.monday, -n))).concat(`${said(ids.monday)}so far`)),
           JSON.stringify(heads));
        const rows = await table.locator("tbody tr").evaluateAll((trs) => trs.map((tr) => [...tr.children].map((c) => c.textContent)));
        ck("architecture: a row per repo with its weeks, total and decisions, no decision count for no repo",
           JSON.stringify(rows) === JSON.stringify([
             ["acme/apiRising", "1", "2", "3", "0", "6", "7"],
             [long, "0", "0", "1,500", "0", "1,500", "0"],
             ["Repo not recorded", "0", "0", "2", "0", "2", "-no value"]]), JSON.stringify(rows));
        ck("architecture: Rising marks the rising repo alone", (await table.locator("[data-rising]").count()) === 1
           && (await table.locator('tr[data-repo="acme/api"] [data-rising]').count()) === 1);
        const groups = await section.locator("[data-decisions]").evaluateAll((els) => els.map((e) =>
          [e.querySelector("h3").textContent, e.querySelectorAll("[data-decision]").length, e.querySelector("[data-shown]")?.textContent || ""]));
        ck("decisions: by repo, then those tied to none, a long list saying how many there are",
           JSON.stringify(groups) === JSON.stringify([["acme/api", 5, "Showing the newest 5 of 7 decisions."],
                                                      ["Not tied to a repo", 1, ""]]), JSON.stringify(groups));
        const lines = (at) => section.locator("[data-decision]").nth(at)
          .locator("[data-question], [data-answer], [data-made]").allTextContents();
        const first = await lines(0);
        ck("decisions: the question, the answer, who, when, the project and its tickets",
           JSON.stringify(first) === JSON.stringify(["Question 1?", "Answer: Keep them apart", `Ada · ${said(day)} · project-a · T1 · T2`]),
           JSON.stringify(first));
        const bare = await lines(5);
        ck("decisions: no answer and no person are said",
           JSON.stringify(bare) === JSON.stringify(["Which name?", "No answer recorded", `Person not recorded · ${said(day)} · project-a`]),
           JSON.stringify(bare));
        const link = await section.locator("[data-decision]").first().getByRole("link", { name: "T2" }).getAttribute("href");
        ck("decisions: a ticket links to the ticket", link === `/projects/${ids["project-a"]}/tickets/T2`, link);
        const counted = await page.getByTestId("architecture-counted").locator("p").allTextContents();
        ck("architecture: how it is counted, older findings and access included", counted.length === 9
           && counted.includes("Findings recorded before this kind existed are not counted, so the first weeks can look like a rise.")
           && counted.includes("Only projects you can open are counted and named."), JSON.stringify(counted));
        ck("architecture: how it is counted, a newer ticket's decision being listed apart until the next pass, and stored weeks after an upgrade",
           counted.includes("A decision's repo is as of the cell's last pass, made about every 5 minutes, so a decision on a newer ticket or pull request is under Not tied to a repo until the next one. After an upgrade, stored weeks read Repo not recorded until the first pass, about 30 seconds after the cell starts."),
           JSON.stringify(counted));
        await checkWords(page, ck, "architecture @1440");
        await shot(page, "architecture-1440");
        await ctx.close();
      }

      const PARTS = ["empty", "no-findings", "weeks", "decisions", "no-decisions"];
      for (const [label, architecture, want, line, words] of [
        ["nothing at all", { repos: [], unplaced: NONE }, ["empty"], "empty",
         "No architecture finding was first raised in these weeks, and there is no decision to list."],
        ["decisions and no finding", { repos: [], unplaced: FULL.unplaced }, ["no-findings", "decisions"], "no-findings",
         "No architecture finding was first raised in these weeks."],
        ["findings and no decision", { repos: [FULL.repos[2]], unplaced: NONE }, ["weeks", "no-decisions"], "no-decisions",
         "There is no decision to list for these weeks."],
      ]) {
        const { ctx, page } = await drawn(1440, architecture);
        const counts = await Promise.all(PARTS.map((part) => count(page, `architecture-${part}`)));
        const there = PARTS.filter((_, at) => counts[at] > 0);
        const got = there.includes(line) ? await text(page, `architecture-${line}`) : "";
        ck(`architecture empty: ${label}`, JSON.stringify(there) === JSON.stringify(want) && got === words, `${there} ${got}`);
        await ctx.close();
      }

      {
        const { ctx, page } = await drawn(390, { ...FULL, unplaced: { decisions: [decision(long)], decisions_total: 1 } });
        const box = page.getByTestId("architecture-weeks").locator('[role="region"]');
        ck("390: the architecture table scrolls inside its own box and long names stay inside the page",
           await box.evaluate((e) => e.scrollWidth > e.clientWidth) && (await overflow(page)) <= 0 && await inside(page),
           `${await overflow(page)}px over`);
        await checkWords(page, ck, "architecture @390");
        await shot(page, "architecture-390");
        await ctx.close();
      }
    }

    // ---- phone width
    {
      const { ctx, page } = await fresh(390);
      await open(page, "/report?range=4w");
      await says(page, "390: the page reads", "5 tickets merged.");
      ck("390: nine section headings", (await sections(page)).join("|") === SECTIONS.join("|"), (await sections(page)).join("|"));
      ck("390: no horizontal scroll", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      const at = await Promise.all(["merged", "prs-merged", "prs-open", "milestones", "projects", "start-to-merge"]
        .map((id) => page.getByTestId(`delivered-${id}`).boundingBox()));
      ck("390: the tiles sit two to a row",
         at[0].y === at[1].y && at[2].y === at[3].y && at[4].y === at[5].y && at[2].y > at[0].y && at[4].y > at[2].y
         && at[0].x === at[2].x && at[2].x === at[4].x, JSON.stringify(at));
      await page.goto(`${BASE}/report`, { waitUntil: "networkidle" });
      await page.getByTestId("delivered-p50-weeks").waitFor();
      ck("390: 8 weeks of charts scroll inside their own box, not the page",
         await page.locator('[data-week-chart] [role="region"]').evaluateAll((els) => els.length === 6 && els.every((e) => e.scrollWidth > e.clientWidth))
         && (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      ck("390: a start-to-merge value in two units takes two lines and fits its column",
         await page.getByTestId("delivered-p50-weeks").locator("tr[data-series] td").evaluateAll((cells) => {
           const long = cells.find((c) => c.textContent.replace(/\s/g, " ") === "1 day 2 hours");
           return !!long && long.innerText.trim() === "1 day\n2 hours" && cells.every((c) => c.scrollWidth <= c.clientWidth);
         }));
      await shot(page, "delivered-8w-390");
      await page.getByTestId("delivered-p50-weeks").locator('[role="region"]').evaluate((e) => { e.scrollLeft = e.scrollWidth; });
      if (SHOTS) await page.getByTestId("delivered-p50-weeks").screenshot({ path: path.join(SHOTS, "report-p50-390-end.png") });
      await open(page, "/report?range=4w");
      await checkWords(page, ck, "frame @390");
      await shot(page, "frame-390");
      await pick(page, "report-range", "Two dates");
      await page.getByTestId("report-to").waitFor();
      await says(page, "390: two dates", "5 tickets merged.");
      ck("390: two dates fit the window", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      await shot(page, "dates-390");
      await ctx.close();
    }

    // ---- embedded in the desktop
    for (const [width, theme] of [[1440, "dark"], [390, "light"]]) {
      const { ctx, page } = await fresh(width);
      const tag = `embedded @${width}`;
      await open(page, `/report?embed=desktop&theme=${theme}&range=4w`);
      await says(page, `${tag}: the page reads`, "5 tickets merged.");
      ck(`${tag}: no header, the desktop's theme`, (await count(page, "edition-header")) === 0
         && (await attr(page, "data-embed")) === "desktop" && (await attr(page, "data-theme")) === theme);
      ck(`${tag}: the title, pickers and nine headings are there`,
         await page.getByRole("heading", { level: 1, name: "Report", exact: true }).isVisible()
         && await page.getByTestId("report-pickers").isVisible() && (await sections(page)).join("|") === SECTIONS.join("|"));
      if (width === 390) {
        // the ask button shows only on a cell with the Second Brain (TR-1823); this cell has none
        ck(`${tag}: the slim bar keeps Menu, and no ask button without a Second Brain`,
           await page.getByTestId("menu-button").isVisible()
           && (await page.getByTestId("edition-search-button").count()) === 0);
      } else {
        ck(`${tag}: the menu stays, with Report in it`, await page.getByTestId("edition-menu").getByTestId("menu-report").isVisible());
      }
      ck(`${tag}: no horizontal scroll`, (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      await shot(page, `embedded-${width}`);
      await pick(page, "report-range", "Last 8 weeks");
      await says(page, `${tag}: the range changes`, "9 tickets merged.");
      ck(`${tag}: and the page stays embedded`, (await count(page, "edition-header")) === 0
         && (await attr(page, "data-embed")) === "desktop" && query(page).range === "8w", page.url());
      await ctx.close();
    }

    // ---- printed, and saved as a PDF (TR-1677): print media at the width an A4 page leaves inside 12mm margins
    {
      const A4 = 703;
      const head = (page) => page.getByTestId("report-print-head");
      /** Print media at `width` pixels; the head is on the page once the report is drawn for print. */
      const printed = async (page, width = A4) => {
        await page.setViewportSize({ width, height: 1000 });
        await page.emulateMedia({ media: "print" });
        try { await head(page).waitFor({ timeout: 5000 }); } catch { /* the checks say what is there */ }
      };
      const screened = async (page, width = 1440) => {
        await page.emulateMedia({ media: "screen" });
        await page.setViewportSize({ width, height: 900 });
        try { await head(page).waitFor({ state: "detached", timeout: 5000 }); } catch { /* the checks say */ }
      };
      /** Which of these test ids are in view. */
      const visible = async (page, testids) => {
        const out = [];
        for (const id of testids) if (await page.getByTestId(id).isVisible()) out.push(id);
        return out.join(" ");
      };
      const AROUND = ["edition-header", "embed-bar", "edition-menu", "menu-button", "embed-actions",
        "report-pickers", "report-save-pdf", "merges-csv"];
      /** An architecture table with a week for each of the range's, which the seed has none of. */
      const everyWeek = (page) => page.route(/\/api\/factory\/report\?/, async (r) => {
        const res = await r.fetch();
        const body = await res.json();
        const weeks = body.range.weeks.map((week, i) => ({ week, count: i % 3 }));
        body.sections.architecture = { unplaced: { decisions: [], decisions_total: 0 },
          repos: ["acme/api", "acme/a-repository-whose-name-has-no-break-in-it-and-is-longer-than-a-column"].map((repo) => (
            { repo, rising: true, weeks, total: weeks.length, decisions: [], decisions_total: 0 })) };
        await r.fulfill({ response: res, json: body });
      });
      /** What a page would cut: what reaches past its right edge, and boxes that scroll or hold more than they show. */
      const cut = (page) => page.evaluate(() => {
        const width = document.documentElement.clientWidth;
        const drawn = [...document.querySelectorAll('[data-testid="report-read"] *')]
          .filter((e) => e.getClientRects().length && !e.closest(".sr-only"));
        const name = (e) => `${e.tagName} in ${e.closest("[data-testid]").dataset.testid}: ${e.textContent.trim().slice(0, 30)}`;
        const clips = (e) => e instanceof HTMLElement && getComputedStyle(e).overflowX !== "visible";
        return {
          wide: Math.max(document.documentElement.scrollWidth - width, 0),
          past: drawn.filter((e) => e.getBoundingClientRect().right > width + 1).map(name).slice(0, 4),
          scrolls: drawn.filter((e) => clips(e) && (e.matches('[role="region"], table') || e.scrollWidth > e.clientWidth + 1))
            .map(name).slice(0, 4),
        };
      });
      /** Each table with a column per week: its weeks in order, the weeks of each printed block, how many
       *  values it shows and how it may be broken. */
      const columns = (page) => page.evaluate(() => [...document.querySelectorAll('figure[data-week-chart], [data-testid="architecture-weeks"]')]
        .map((f) => {
          const heads = [...f.querySelectorAll("th[data-week]")];
          const blocks = [...f.querySelectorAll("[data-print-block]")];
          const widths = heads.map((th) => th.getBoundingClientRect().width);
          return {
            id: f.dataset.testid, chart: f.hasAttribute("data-week-chart"),
            weeks: heads.filter((th) => th.getClientRects().length).map((th) => th.dataset.week),
            blocks: blocks.map((b) => b.querySelectorAll("th[data-week]").length),
            values: [...f.querySelectorAll("tr[data-series]")].reduce((n, tr) => n + [...tr.querySelectorAll("td")].filter((td) => td.getClientRects().length).length, 0),
            series: new Set([...f.querySelectorAll("tr[data-series]")].map((tr) => tr.dataset.series)).size,
            spread: Math.max(...widths) - Math.min(...widths),
            whole: getComputedStyle(f).breakInside, kept: blocks.map((b) => getComputedStyle(b).breakInside),
            totals: [...f.querySelectorAll("table")].map((t) => [...t.querySelectorAll("thead th")].some((th) => th.textContent === "Total")),
          };
        }));

      {
        const { ctx, page } = await fresh(1440);
        await open(page, "/report");
        await page.getByTestId("report-read").waitFor();
        const screen = await text(page, "report-read");
        const button = page.getByTestId("report-save-pdf");
        ck("screen: the Save as PDF button is there, and no print head",
           await button.isVisible() && (await button.innerText()).trim() === "Save as PDF" && (await head(page).count()) === 0);
        await page.evaluate(() => { window.__printed = 0; window.print = () => { window.__printed += 1; }; });
        await button.click();
        ck("button: Save as PDF opens the browser's print once", (await page.evaluate(() => window.__printed)) === 1);

        await printed(page, 1440);
        const wide = await visible(page, AROUND);
        ck("print, wide: the header, the menu, the pickers, the button and Download CSV are not printed",
           wide === "" && !(await page.getByRole("heading", { level: 1, name: "Report", exact: true }).isVisible()), wide);
        await printed(page);
        const narrow = await visible(page, AROUND);
        ck("print, A4: nothing of the narrow layout is printed either", narrow === "", narrow);
        const first = plus(ids.monday, -49);
        const said8 = (await head(page).count()) ? await text(page, "report-print-head") : "(no head)";
        const line = said8.match(/^(.*) Made (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})Z$/);
        ck("print: the head says the scope, the range's dates and when it was made",
           await head(page).isVisible() && !!line
           && line[1] === `Report · The whole factory · ${said(first)} to ${said(plus(ids.monday, 6))}`
           && Math.abs(Date.parse(`${line[2]}T${line[3]}:00Z`) - Date.now()) < 300_000, said8);
        const repeats = await page.evaluate(() => {
          const h = document.querySelector('[data-testid="report-print-head"]');
          if (!h) return null;
          return { head: getComputedStyle(h).display, inside: getComputedStyle(h).breakInside,
            report: getComputedStyle(h.parentElement).display, first: h.parentElement.firstElementChild === h,
            tall: h.getBoundingClientRect().height };
        });
        ck("print: the head is the report table's header group, whole and short, so each page repeats it",
           !!repeats && repeats.head === "table-header-group" && repeats.inside === "avoid" && repeats.report === "table"
           && repeats.first && repeats.tall > 0 && repeats.tall < 100, JSON.stringify(repeats));
        ck("print: what the report cannot see is printed, in full",
           await page.getByTestId("report-cannot-see").isVisible() && (await text(page, "report-cannot-see")).startsWith(CANNOT_SEE));
        ck("print: the API-equivalent cost label is printed",
           await page.getByTestId("cost-label").isVisible() && (await text(page, "cost-label")).startsWith("API-equivalent cost:"));
        const sorts = await page.locator("[data-sort]").evaluateAll((els) => els.map((e) => ({
          word: e.innerText.trim(), fill: getComputedStyle(e).backgroundColor,
          arrow: [...e.querySelectorAll(':scope > [aria-hidden="true"]')].some((a) => a.getClientRects().length) })));
        ck("print: a sort button prints as its column's name alone",
           sorts.length === 4 && sorts.every((s) => s.word && !s.arrow && s.fill === "rgba(0, 0, 0, 0)"), JSON.stringify(sorts));
        const kept = await page.evaluate(() => {
          const read = document.querySelector('[data-testid="report-read"]');
          const style = (e) => getComputedStyle(e);
          const rows = [...read.querySelectorAll('tr, [data-testid$="-row"], [data-finding]')];
          const titles = [...read.querySelectorAll("section > div:first-child")];
          return {
            rows: rows.length, broken: rows.filter((e) => style(e).breakInside !== "avoid").length,
            titles: titles.map((t) => `${style(t).breakInside} ${style(t).breakAfter} ${style(t).paddingBottom}`),
            captions: [...read.querySelectorAll("figcaption, h3")].filter((e) => style(e).breakAfter !== "avoid").length,
            bodies: [...read.querySelectorAll("section > div + div > *")].filter((e) => style(e).paddingTop !== "0px").length,
            grids: [...read.querySelectorAll(".grid:not(.grid-cols-2, .sm\\:grid-cols-2, [data-finding], [data-findings-head])")]
              .filter((e) => style(e).display === "grid").length,
          };
        });
        ck("print: no table row or list row is cut across pages", kept.rows > 30 && kept.broken === 0, JSON.stringify(kept));
        ck("print: a section's title stays whole and with its body, and so do captions and headings",
           kept.titles.length === 9 && kept.titles.every((t) => t === "avoid avoid 16px") && kept.captions === 0 && kept.bodies === 0,
           JSON.stringify(kept));
        ck("print: the one-column grids are stacked, so nothing is painted over after a page break", kept.grids === 0, `${kept.grids} grids`);

        await screened(page);
        ck("back on screen: no head, the controls again and the page reads as before",
           (await head(page).count()) === 0 && await button.isVisible() && await page.getByTestId("edition-menu").isVisible()
           && (await text(page, "report-read")) === screen, await text(page, "report-read"));

        await page.getByTestId("report-range").click();
        // a list hidden by print is still there, so it is looked for hidden too
        const option = page.getByRole("option", { name: "Last 4 weeks", exact: true, includeHidden: true });
        await option.waitFor();
        // the window keeps its size: a resize would close the list
        await page.emulateMedia({ media: "print" });
        try { await head(page).waitFor({ timeout: 5000 }); } catch { /* the checks say */ }
        const list = { count: await option.count(), visible: await option.isVisible() };
        ck("print: an open list is not printed", list.count === 1 && !list.visible, JSON.stringify(list));
        await page.emulateMedia({ media: "screen" });
        try { await head(page).waitFor({ state: "detached", timeout: 5000 }); } catch { /* the checks say */ }
        await page.keyboard.press("Escape");
        await option.waitFor({ state: "detached" });
        await page.setViewportSize({ width: A4, height: 900 });
        await page.getByTestId("menu-button").click();
        await page.getByTestId("edition-menu").waitFor();
        await printed(page);
        ck("print: an open phone menu is not printed", !(await page.getByTestId("edition-menu").isVisible()));
        await ctx.close();
      }

      for (const [scope, name] of [["mine", "My projects"], [`team:${ids.Ada}`, "Team led by Ada"],
                                   [`project:${ids["project-b"]}`, "Project: project-b"]]) {
        const { ctx, page } = await fresh(1440);
        await open(page, `/report?scope=${scope}`);
        await page.getByTestId("report-read").waitFor();
        await printed(page);
        const got = (await head(page).count()) ? await text(page, "report-print-head") : "(no head)";
        ck(`print: the head names the scope, ${name}`, got.startsWith(`Report · ${name} · `), got);
        await ctx.close();
      }

      for (const [tag, n] of [["8 weeks", 8], ["a quarter", 13], ["62 weeks", 62]]) {
        const { ctx, page } = await fresh(1440);
        await everyWeek(page);
        const from = plus(ids.monday, -7 * (n - 1));
        await open(page, `/report?range=dates&from=${from}`);
        await page.getByTestId("architecture-weeks").waitFor();
        const onScreen = await columns(page);
        ck(`screen, ${tag}: one table a chart, as before printing`,
           onScreen.length === 7 && onScreen.every((c) => c.weeks.length === n && c.blocks.length === 0), JSON.stringify(onScreen.map((c) => c.blocks)));
        await printed(page);
        const got = await columns(page);
        const every = Array.from({ length: n }, (_, i) => plus(from, 7 * i));
        ck(`print, ${tag}: every week of the range is in each chart, with its values, and in the architecture table`,
           got.length === 7 && got.every((c) => JSON.stringify(c.weeks) === JSON.stringify(every) && c.values === c.series * n),
           JSON.stringify(got.map((c) => [c.id, c.weeks.length, c.values, c.series])));
        const parts = n <= 8 ? [] : Array.from({ length: Math.ceil(n / 8) }, (_, i) => Math.min(8, n - 8 * i));
        ck(`print, ${tag}: ${parts.length ? "blocks of up to 8 weeks, a week as wide in each" : "no split"}`,
           got.every((c) => JSON.stringify(c.blocks) === JSON.stringify(parts)) && got.filter((c) => c.chart).every((c) => c.spread <= 1),
           JSON.stringify(got.map((c) => [c.id, c.blocks, c.spread])));
        ck(`print, ${tag}: ${parts.length ? "each block of weeks is kept whole" : "each chart is kept whole"}`,
           got.every((c) => (parts.length ? c.whole === "auto" && c.kept.every((k) => k === "avoid") : c.whole === "avoid")),
           JSON.stringify(got.map((c) => [c.id, c.whole, c.kept])));
        const table = got.find((c) => !c.chart);
        ck(`print, ${tag}: the architecture totals come once, after the last week`,
           JSON.stringify(table.totals) === JSON.stringify(Array.from({ length: parts.length || 1 }, (_, i) => i === (parts.length || 1) - 1)),
           JSON.stringify(table.totals));
        const off = await cut(page);
        ck(`print, ${tag}: nothing reaches past an A4 page, and nothing scrolls or is clipped`,
           off.wide === 0 && off.past.length === 0 && off.scrolls.length === 0, JSON.stringify(off));
        const dates = await text(page, "report-print-head");
        ck(`print, ${tag}: the head has the range's dates`, dates.includes(`${said(from)} to ${said(plus(ids.monday, 6))}`), dates);
        if (n === 13) {
          // a bar's height for each unit of its value, in whichever block it is
          const bars = await page.getByTestId("delivered-merged-weeks").evaluate((f) => [...f.querySelectorAll("[data-print-block]")]
            .flatMap((block, at) => [...block.querySelectorAll("rect[data-bar]")].map((bar) => {
              const row = [...block.querySelectorAll("tr[data-series]")].find((tr) => tr.dataset.series === bar.dataset.bar);
              const value = Number(row.querySelectorAll("td")[Math.floor(Number(bar.getAttribute("x")) / 10)].textContent);
              return { at, value, per: Number(bar.getAttribute("height")) / value };
            })));
          ck("print, a quarter: a chart's blocks share one scale",
             new Set(bars.map((b) => b.at)).size === 2 && Math.max(...bars.map((b) => b.per)) - Math.min(...bars.map((b) => b.per)) < 1e-6,
             JSON.stringify(bars));
        }
        if (SHOTS) await page.screenshot({ path: path.join(SHOTS, `report-print-${n}w.png`), fullPage: true });
        await ctx.close();
      }

      {
        const look = (page) => page.evaluate(() => ({ theme: document.documentElement.getAttribute("data-theme"),
          saved: localStorage.getItem("tares-theme"),
          paper: [document.documentElement, document.body].map((e) => getComputedStyle(e).backgroundColor).join(" ") }));
        const light = await fresh(1440);
        await open(light.page, "/report");
        const paper = (await look(light.page)).paper;
        await light.ctx.close();
        const { ctx, page } = await fresh(1440);
        await page.emulateMedia({ colorScheme: "dark" });
        await open(page, `/report?range=dates&from=${plus(ids.monday, -84)}`);
        await page.getByTestId("report-read").waitFor();
        const before = await look(page);
        await printed(page);
        const during = await look(page);
        ck("dark: printed on the light paper", before.theme === "dark" && before.paper !== paper
           && during.theme === "light" && during.paper === paper, JSON.stringify({ before, during, paper }));
        const exact = await page.locator('[data-testid="report-read"] rect[data-bar]').first()
          .evaluate((e) => getComputedStyle(e).getPropertyValue("-webkit-print-color-adjust"));
        ck("print: fills and swatches keep their colours", exact === "exact", exact);
        await screened(page);
        const after = await look(page);
        ck("dark: the screen is dark again after, and no theme was saved",
           after.theme === "dark" && after.paper === before.paper && during.saved === before.saved && after.saved === before.saved,
           JSON.stringify({ before, during, after }));
        // the browser's Print lays the pages out as soon as the beforeprint listeners return
        const events = await page.evaluate(() => {
          const now = () => ({ head: document.querySelectorAll('[data-testid="report-print-head"]').length,
            theme: document.documentElement.getAttribute("data-theme"),
            blocks: document.querySelectorAll("[data-print-block]").length > 0 });
          window.dispatchEvent(new Event("beforeprint"));
          const during = now();
          window.dispatchEvent(new Event("afterprint"));
          return { during, after: now() };
        });
        ck("beforeprint: the head, the light paper and the blocks are on the page before the listener returns",
           JSON.stringify(events.during) === JSON.stringify({ head: 1, theme: "light", blocks: true }), JSON.stringify(events.during));
        ck("afterprint: the screen is back",
           JSON.stringify(events.after) === JSON.stringify({ head: 0, theme: "dark", blocks: false }), JSON.stringify(events.after));
        await ctx.close();
      }

      {
        const { ctx, page } = await fresh(1440);
        await open(page, "/report?embed=desktop&theme=dark&range=4w");
        await page.getByTestId("report-read").waitFor();
        await printed(page, 1440);
        const wide = await visible(page, AROUND);
        ck("embedded, print: no menu or controls, the head, on the light paper",
           wide === "" && await head(page).isVisible() && (await attr(page, "data-theme")) === "light", wide);
        await screened(page, A4);
        const bar = await page.getByTestId("embed-bar").isVisible();
        await printed(page);
        const narrow = await visible(page, AROUND);
        const off = await cut(page);
        ck("embedded, print: the slim bar is not printed, and nothing is cut",
           bar && narrow === "" && off.wide === 0 && off.past.length === 0 && off.scrolls.length === 0, `${bar} ${narrow} ${JSON.stringify(off)}`);
        await screened(page);
        ck("embedded, after print: the desktop's theme again", (await attr(page, "data-theme")) === "dark");
        await ctx.close();
      }

      {
        const { ctx, page } = await fresh(1440);
        await page.route(/\/api\/factory\/report\?/, (r) => r.fulfill({ status: 500, json: { detail: "no" } }));
        await open(page, "/report");
        await page.getByTestId("report-error").waitFor();
        ck("a read that fails: no Save as PDF button", (await count(page, "report-save-pdf")) === 0);
        await ctx.close();
      }
    }

    // ---- Project health: which projects need attention and why, from records through a full pass
    {
      const health = JSON.parse(execFileSync(python, [path.join(__dirname, "seed-factory-health.py"), home],
        { cwd: REPO, encoding: "utf8", env: cleanEnv(base) }).trim().split("\n").pop());
      const view = `/report?scope=team:${health.Hana}`;
      /** Each row as read: name, state, reason, merged this week, next milestone, spend this week. */
      const rows = (page) => page.getByTestId("health-row").evaluateAll((els) => els.map((r) => {
        const said = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
        const whole = (a) => (r.querySelector(`[data-${a}]`)?.textContent || "").replace(/\s+/g, " ").trim();
        return [said(r.querySelector("th")), whole("state"), whole("reason"), whole("merged"),
                said(r.querySelector("[data-milestone]")), said(r.querySelector("[data-spend]"))];
      }));
      const LONG = "Ship the billing export to every workspace before the audit window closes in December";
      const none = ["0", "No open milestone", "$0"];
      const want = [
        ["Harbor", "stuck", "Blocking question open 3 days", ...none],
        ["Ledger", "stuck", "No ticket moved in N working days", ...none],
        ["Beacon", "slipping", "First-round pass rate fell from 100% to 0%", ...none],
        ["Atlas", "on track", "Nothing stuck or slipping", "1", `${LONG} No target date`, "at least $12.50 1 reply with no price"],
        ["Meadow", "on track", "Finished", ...none],
        ["Quartz", "on track", "Not started", ...none],
      ];
      /** The rows with a month of working days said as N: how many it is depends on today. */
      const steady = (got) => got.map((r) => r.map((c) => c.replace(/^No ticket moved in (1[89]|2[0-3]) working days$/, "No ticket moved in N working days")));
      const names = (got) => got.map((r) => r[0]).join("|");
      const { ctx, page, asked } = await fresh(1440);
      await open(page, view);
      await page.getByTestId("health-table").waitFor();
      let got = await rows(page);
      ck("health: stuck first, then slipping, then on track, by name within each",
         names(got) === want.map((r) => r[0]).join("|"), names(got));
      ck("health: each row's state, reason, merged this week, next milestone and spend this week",
         JSON.stringify(steady(got)) === JSON.stringify(want), JSON.stringify(got));
      const heads = await page.getByTestId("health-table").locator("thead th").evaluateAll((els) => els.map((e) => e.textContent.trim()));
      ck("health: its columns, the spend said to be API-equivalent",
         heads.join("|") === "Project|State|Why|Merged this week|Next milestone|API-equivalent spend this week", heads.join("|"));
      ck("health: a project's name links to its page",
         (await page.getByTestId("health-row").first().getByRole("link").getAttribute("href")) === `/projects/${health.Harbor}`);
      const asOf = await text(page, "health-as-of");
      ck("health: as of the pass, whatever range is picked",
         /^As of .*\d{1,2}:\d{2}.*, whatever range is picked\.$/.test(asOf), asOf);
      const rule = await page.getByTestId("health-rule").locator("p").evaluateAll((els) => els.map((e) => e.textContent.trim()));
      ck("health: the rule is written, stuck, slipping, otherwise on track, one reason",
         rule.length === 5 && rule[0].startsWith("Stuck: a blocking question has been open for more than 24 hours")
         && rule[0].includes("48 hours of Monday to Friday time (UTC) while tickets are open")
         && rule[1].startsWith("Slipping: the next milestone is past its target date")
         && rule[1].includes("fell by a third or more against the 4 weeks before, with at least 3 first reviews on each side")
         && rule[2].startsWith("Otherwise on track.") && rule[3].startsWith("A line gives one reason"), rule.join(" / "));
      ck("health: and says which moves by hand in Linear or GitHub count",
         rule[4] === "In Linear or GitHub Issues, moving a ticket by hand counts as a move only when it closes or cancels "
         + "a ticket that Tares has in a stage. A merged pull request linked to a ticket counts too. "
         + "A team that moves tickets by hand may read stuck.", rule[4]);
      ck("health: the rule sits under the table", await page.evaluate(() => !!(document.querySelector('[data-testid="health-table"]')
         .compareDocumentPosition(document.querySelector('[data-testid="health-rule"]')) & Node.DOCUMENT_POSITION_FOLLOWING)));
      ck("health: it is the first section", (await sections(page))[0] === "health:Project health", (await sections(page)).join("|"));
      ck("health: from the page's one read", asked.length === 1, `${asked.length} reads`);
      await checkWords(page, ck, "health @1440");
      ck("health @1440: no horizontal scroll", (await overflow(page)) <= 0 && await inside(page), `${await overflow(page)}px over`);
      await shot(page, "health-1440");

      await open(page, `${view}&range=dates&from=${plus(ids.monday, -7 * 8)}&to=${plus(ids.monday, -7 * 6 + 6)}`);
      await page.getByTestId("health-table").waitFor();
      ck("health: a range of past weeks shows the same rows", JSON.stringify(await rows(page)) === JSON.stringify(got),
         JSON.stringify(await rows(page)));
      await open(page, `/report?scope=project:${health.Atlas}`);
      await page.getByTestId("health-table").waitFor();
      ck("health: one project in scope is one row", names(await rows(page)) === "Atlas", names(await rows(page)));
      await open(page, "/report");
      await page.getByTestId("health-table").waitFor();
      const states = await page.getByTestId("health-row").locator("[data-state]").evaluateAll((els) => els.map((e) => e.dataset.state));
      const rank = states.map((x) => ["stuck", "slipping", "on_track", ""].indexOf(x));
      ck("health: the whole factory is one table in the same order",
         states.length >= 9 && rank.every((x, i) => x >= 0 && (!i || rank[i - 1] <= x)), states.join("|"));

      // what these records cannot show: a target date, a project the pass has not seen, no pass, no project
      const reading = /\/api\/factory\/report\?/;
      const answering = async (alter) => {
        await page.unroute(reading);
        await page.route(reading, async (r) => {
          const res = await r.fetch();
          const body = await res.json();
          alter(body.sections.health);
          await r.fulfill({ response: res, json: body });
        });
        await open(page, view);
        await page.getByTestId("health-rule").waitFor();
      };
      await answering((h) => {
        h.rows.find((r) => r.project.id === health.Atlas).milestone.target = "2026-12-20";
        const unseen = h.rows.find((r) => r.project.id === health.Quartz);
        Object.assign(unseen, { state: null, state_words: null, reason: "Figures come with the next pass",
                                merged: null, milestone: null, spend: null });
      });
      got = await rows(page);
      ck("health: a milestone's target date", got[3][4] === `${LONG} Target Dec 20, 2026`, got[3][4]);
      ck("health: a project with no figures yet has no state, says why and shows no value",
         got[5][2] === "Figures come with the next pass" && [1, 3, 4, 5].every((i) => /^-\s*no value$/.test(got[5][i]))
         && (await page.getByTestId("health-row").nth(5).locator("[data-state]").getAttribute("data-state")) === "",
         JSON.stringify(got[5]));
      await checkWords(page, ck, "health with no figures yet @1440");
      await answering((h) => { h.rows = []; });
      ck("health: a scope with no software factory project says so",
         (await text(page, "health-empty")) === "No software factory project is in this scope."
         && (await count(page, "health-table")) === 0);
      await answering((h) => { h.at = null; h.rows = []; });
      ck("health: before the first pass it says so, and keeps the rule",
         (await text(page, "health-not-yet")) === "Project health is not worked out yet."
         && (await count(page, "health-table")) === 0 && (await count(page, "health-rule")) === 1);
      await checkWords(page, ck, "health before the first pass @1440");
      await page.unroute(reading);

      for (const [label, to] of [["Home", "/"], ["a project page", `/projects/${health.Harbor}`], ["Projects", "/projects"]]) {
        await page.goto(`${BASE}${to}`, { waitUntil: "networkidle" });
        await page.locator("h1").first().waitFor();
        const body = await page.locator("main").innerText();
        ck(`health: nothing of it on ${label}`,
           (await page.locator('[data-testid^="health-"]').count()) === 0
           && !/Project health|Nothing stuck or slipping|No ticket moved in|Blocking question open/.test(body), body.slice(0, 300));
      }
      await ctx.close();

      const phone = await fresh(390);
      await open(phone.page, view);
      await phone.page.getByTestId("health-table").waitFor();
      ck("health @390: the six rows", names(await rows(phone.page)) === want.map((r) => r[0]).join("|"), names(await rows(phone.page)));
      const box = phone.page.getByTestId("health-table");
      ck("health @390: the table scrolls inside its own box and nothing else overflows",
         await box.evaluate((e) => e.scrollWidth > e.clientWidth) && (await overflow(phone.page)) <= 0 && await inside(phone.page),
         `${await overflow(phone.page)}px over`);
      ck("health @390: the rule fits the window", await phone.page.getByTestId("health-rule").locator("p")
         .evaluateAll((els) => els.every((e) => e.scrollWidth <= e.clientWidth
           && e.getBoundingClientRect().right <= document.documentElement.clientWidth)));
      await shot(phone.page, "health-390");
      await box.evaluate((e) => { e.scrollLeft = e.scrollWidth; });
      if (SHOTS) await box.screenshot({ path: path.join(SHOTS, "report-health-390-end.png") });
      await phone.ctx.close();
    }

    ck("no page error anywhere", errors.length === 0, errors.join(" | "));
  } finally {
    if (browser) await browser.close();
    try { process.kill(-daemon.pid); } catch { try { daemon.kill(); } catch { /* gone */ } }
  }
  console.log(`\n${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
