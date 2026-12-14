/*
 * Browser e2e for TR-736, TR-1856, TR-1859, TR-1860 and TR-1858: the factory Crew page (/crew).
 *
 * Tabs, each read only while it is open, under one person dropdown (the reader's crews by default, in the
 * address as ?person=) that the Crew, Autonomy and Grants tabs follow and the Rules tab hides. Crew: a line per
 * crew, and an opened crew's members by role (the one you talk to, the reviewer, the releaser, the
 * builders on the crew now by project), what each is doing, how heard from, how full its memory is; the
 * reader's Claude plan (TR-1857: the person chosen's, none under All crews of several people), and no standup line (TR-1858). Autonomy (?tab=autonomy): who merges, releases, builders at once, the
 * second check and pacing, the reader's own changed here, another person's read only, All crews the
 * team's ceiling an admin changes; Settings no longer has How it works. A quiet member says
 * what it was last doing and may be marked ended. Proposed rules (?tab=rules): accept or reject
 * from here, and where an accepted rule goes. Grants (?tab=grants, TR-1860; ?tab=allowed opens it too): what the
 * crew may do without asking again, the reader's own added and revoked here, All crews titled the team's, a page
 * at a time with Show more. Standup (?tab=standup, TR-1858), the last tab: the morning status set up, saved and sent
 * there, and the standups sent below it, newest first, 20 at a time with Show older, each text opened on click;
 * its reads are its own, and the Crew tab reads none of them. "Show what it did" opens a member's lines, its terminal
 * command and a way to ask for a new memory reading; those are read only when the fold is opened. No
 * station name shows outside the fold. No finished builder is read or shown.
 * Raw HTML in a line or a rule is shown as text. Pacing shows as a sentence. At 390 px nothing scrolls
 * sideways. Every state shows only words from words.json (the crew's own words are exempt).
 * The page has no questions of its own: Home answers them (TR-1856).
 *
 * Seeds a scratch factory cell (tests/seed-factory-crew.py, invented names), then runs the real daemon
 * on it, serving the built console. The sample states (?sample=<name>, with the sample flag in
 * localStorage) need no data.
 * Run:  npm run build && node tests/factory-crew.e2e.cjs     (from ui/, tares installed in ../.venv)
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

const PORT = Number(process.env.TARES_E2E_PORT || 8851);
const BASE = `http://127.0.0.1:${PORT}`;
const SHOTS = process.env.SHOTS_DIR;
const SAMPLES = ["busy", "fold", "l3", "pace", "quiet", "noreading", "none", "many", "long", "team", "load", "err", "codex", "codexon", "codexteam"];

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

(async () => {
  const bin = path.join(REPO, ".venv/bin");
  const tares = fs.existsSync(path.join(bin, "tares")) ? path.join(bin, "tares") : "tares";
  const python = fs.existsSync(path.join(bin, "python")) ? path.join(bin, "python") : "python3";
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "tares-factory-crew-e2e-"));
  const dist = process.env.TARES_UI_DIST || path.join(UI_DIR, "dist");
  const ids = JSON.parse(execFileSync(python, [path.join(__dirname, "seed-factory-crew.py"), home, String(PORT),
    String(PORT + 1), dist, tares], { cwd: REPO, encoding: "utf8" }).trim().split("\n").pop());
  ck("seeded the projects and the crew", !!ids["project-x"] && !!ids["project-y"] && !!ids["project-d"]);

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
    const member = (page, text) => page.getByTestId("crew-member").filter({ hasText: text });
    // the section headings, a crew line's own heading left out
    const heads = (page) => page.locator("[data-testid=factory-crew] h2").evaluateAll((a) => a
      .filter((e) => !e.parentElement.matches("[data-testid=crew-of-person]")).map((e) => e.textContent.trim()));
    const api = (p, init) => fetch(BASE + p, { headers: { "content-type": "application/json" }, ...init });
    // a tab of the page, by the start of its name (the Rules tab's name ends with its count)
    const tabOf = (page, name) => page.getByTestId("crew-tabs").getByRole("link", { name: new RegExp(`^${name}\\b`) }).first();

    const { ctx, page } = await newPage(1440);

    // 1. two read calls: the tab, and the reader's own crew it opens; the page, in the order of the mock
    const tab = await (await api("/api/factory/crew")).json();
    const crewId = tab.crews[0].id;
    const one = expectOneCall(page, "/api/factory/crew", [`/api/factory/crew/${crewId}`, "/api/factory/crew/people"]);
    const detailCalls = [];
    const pageCalls = [];
    page.on("request", (r) => {
      const u = new URL(r.url());
      if (/\/api\/crew\//.test(u.pathname)) detailCalls.push(`${r.method()} ${u.pathname}${u.search}`);
      if (/^\/api\/factory\/crew/.test(u.pathname)) pageCalls.push(u.pathname);
    });
    await page.goto(`${BASE}/crew`, { waitUntil: "load" });
    await page.getByTestId("crew-builders").waitFor();
    await settle(page);
    await one(ck, "/crew");
    ck("the Crew tab never reads the rules, the grants or the standup", !pageCalls.includes("/api/factory/crew/rules")
       && !pageCalls.includes("/api/factory/crew/grants") && !pageCalls.some((x) => x.startsWith("/api/factory/crew/standup")), pageCalls.join(", "));
    ck("the page has its heading", await page.getByRole("heading", { name: "Crew", exact: true }).isVisible());
    ck("five tabs, Crew the current one, Autonomy second, Grants third, Proposed rules with no count, Standup last",
       (await tabOf(page, "Crew").getAttribute("aria-current")) === "page"
       && /^Crew\s+Autonomy\s+Grants\s+Proposed rules\s+Standup$/.test((await page.getByRole("navigation", { name: "Crew" }).innerText()).trim()),
       await page.getByTestId("crew-tabs").innerText());
    ck("the person dropdown sits on the tabs' line, to the right of the last tab",
       await page.evaluate(() => {
         const f = document.querySelector("[data-testid=crew-person-slot]").getBoundingClientRect();
         const row = document.querySelector("[data-testid=crew-tabs]").getBoundingClientRect();
         const last = [...document.querySelectorAll("[data-testid=crew-tabs] nav a")].pop().getBoundingClientRect();
         return f.left >= last.right && f.top >= row.top && f.bottom <= row.bottom;
       }));
    ck("the tab row draws no scrollbar", await page.getByTestId("crew-tabs").evaluate((e) => getComputedStyle(e).overflowY === "visible" && getComputedStyle(e).overflowX === "visible" && e.scrollWidth <= e.clientWidth));
    ck("no section headings over the members, no Autonomy box and no standup line: only the plan's",
       JSON.stringify(await heads(page)) === JSON.stringify(["Your Claude plan"]), JSON.stringify(await heads(page)));
    const roles = await page.getByTestId("crew-member").evaluateAll((a) => a.map((m) => m.firstElementChild.textContent.trim()));
    ck("each member's row starts with its role, the leads first",
       JSON.stringify(roles) === JSON.stringify(["Orchestrator", "Reviewer", "Releaser", "Builder", "Builder", "Builder"]), JSON.stringify(roles));
    ck("the tab's line counts the crews, and the dropdown is set to the reader's, with no line of its own",
       /^1 crew, [01] active in the last hour\.$/.test((await page.getByTestId("crew-count").innerText()).trim())
       && /Your crews \(1\)/.test(await page.getByTestId("crew-person").innerText())
       && (await page.getByTestId("crew-person-line").count()) === 0, await page.getByTestId("crew-count").innerText());
    ck("the crew line says when it was last active", /^Last active /.test((await page.getByTestId("crew-of-person-line").innerText()).trim()),
       await page.getByTestId("crew-of-person-line").innerText());
    ck("the opened crew has no summary line over its members", (await page.getByTestId("crew-of-person-summary").count()) === 0);
    ck("the menu has Crew, and it is the current one",
       (await page.locator('nav[aria-label="Main"] a[aria-current="page"]').allInnerTexts()).map((t) => t.trim()).join() === "Crew");

    // 2. members
    const lead = page.getByTestId("crew-member").first();
    ck("the one you talk to: working, memory 82% full, said once (no Heard line beside it)",
       (await lead.getAttribute("data-state")) === "working" && /^Orchestrator\s+Working/.test((await lead.innerText()).trim())
       && !/Heard /.test(await lead.innerText()) && (await lead.getByTestId("memory-text").innerText()).trim() === "82%"
       && (await lead.getByTestId("memory-bar").locator("xpath=..").getAttribute("title")) === "Memory 82% full", await lead.innerText());
    ck("a lead doing only what its role does says nothing more", (await member(page, "Reviewer").first().getByTestId("member-doing").count()) === 0
       && !/Reviews every pull request/.test(await page.getByTestId("factory-crew").innerText()));
    ck("the reviewer is idle", /^Reviewer\s+Idle for 1 minute/.test((await member(page, "Reviewer").first().innerText()).trim()), await member(page, "Reviewer").first().innerText());
    ck("the releaser is idle for two hours", /^Releaser\s+Idle for 2 hours/.test((await member(page, "Releaser").first().innerText()).trim()));
    const groups = await page.getByTestId("crew-group").evaluateAll((gs) => gs.map((g) => [...g.firstElementChild.children].map((e) => e.textContent.trim())));
    ck("builders sit in their projects, each counted by state, an idle one in review as in review (TR-1899); no finished builder",
       JSON.stringify(groups) === JSON.stringify([["Builders · project-x", "1 working · 1 in review"], ["Builders · project-y", "1 not heard"]]), JSON.stringify(groups));
    const m1 = member(page, "Working on Footer");
    ck("a working builder with a helper, and what it works on from its own crew's ticket",
       (await m1.count()) === 1 && /1 helper/.test(await m1.innerText()) && (await m1.getAttribute("data-state")) === "working", await m1.innerText());
    const m2 = member(page, "Waiting for the review of Search box");
    ck("an idle builder says what it waits for", (await m2.count()) === 1 && /Idle for 8 minutes/.test(await m2.innerText()));
    const where1 = m1.getByTestId("crew-ticket");
    ck("a working builder says where it works: its ticket, linked to its page, and the repo; no PR yet (TR-1899)",
       (await where1.innerText()).trim() === "T2 in example-org/docs-site"
       && (await where1.locator("a").getAttribute("href")) === `/projects/${ids["project-x"]}/tickets/T2`, await where1.innerText());
    const where2 = m2.getByTestId("crew-ticket");
    ck("a builder in review links its pull request (TR-1899)",
       (await where2.innerText()).trim() === "T3 in example-org/docs-site, PR #41"
       && (await where2.locator("a").nth(1).getAttribute("href")) === "https://github.com/example-org/docs-site/pull/41", await where2.innerText());
    ck("the leads name no ticket", (await page.getByTestId("crew-member").first().getByTestId("crew-ticket").count()) === 0
       && (await member(page, "Reviewer").first().getByTestId("crew-ticket").count()) === 0);
    ck("no finished builder is shown, and nothing to unfold one",
       (await page.getByTestId("crew-member").and(page.locator("[data-state=ended]")).count()) === 0
       && (await page.getByTestId("crew-finished-fold").count()) === 0 && !/Finished its work\./.test(await page.getByTestId("factory-crew").innerText()));
    const y = member(page, "Not heard from in 2 hours");
    ck("a builder not heard from for two hours says so, and what it was last doing",
       (await y.count()) === 1 && (await y.getAttribute("data-state")) === "not heard" && (await y.getByTestId("memory-text").innerText()).trim() === "88%"
       && /Not heard from in 2 hours, last seen working/.test(await y.innerText()), await y.innerText());
    ck("a quiet member has Mark as ended, and the members heard from have none",
       (await y.getByTestId("member-end").count()) === 1 && (await page.getByTestId("member-end").count()) === 1
       && (await page.getByTestId("crew-end").count()) === 0);
    const bars = await page.getByTestId("memory-bar").evaluateAll((b) => b.map((x) => [x.getAttribute("aria-valuenow"), x.className.includes("--warn") ? "warn" : x.className.includes("bg-foreground") ? "ink" : "?"]));
    ck("every memory bar is ink, amber stays for action (TR-1273)", JSON.stringify(bars) === JSON.stringify([["82", "ink"], ["41", "ink"], ["58", "ink"], ["63", "ink"], ["88", "ink"]]), JSON.stringify(bars));
    const loud = await page.getByTestId("memory-bar").evaluateAll((b) => b.map((x) => x.nextElementSibling?.className.includes("text-foreground") ? "ink" : "muted"));
    ck("the words beside a bar at 80% or more are in ink, the rest muted", JSON.stringify(loud) === JSON.stringify(["ink", "muted", "muted", "muted", "ink"]), JSON.stringify(loud));
    const body = await page.getByTestId("factory-crew").innerText();
    ck("no station name, session or version shows outside the fold", !/project-x-build|crew-orchestrator|crew-reviewer|crew-releaser|ctx|claude_version|\bv\d+\.\d+/.test(body)
       && !/\bsession\b/i.test(body), body.slice(0, 200));
    ck("no member's lines were read before a fold was opened", detailCalls.length === 0, detailCalls.join(", "));

    // 3. no Autonomy box, the plan, no standup line
    ck("the Crew tab has no Autonomy box and no Change in Settings link (TR-1859)",
       (await page.getByTestId("crew-how-far").count()) === 0 && (await page.getByRole("link", { name: "Change in Settings" }).count()) === 0);
    const plan = await page.getByTestId("crew-plan").innerText();
    ck("the plan: both limits and the share of each project", /Current 5 hours\s+1% used, resets /.test(plan) && /This week\s+11% used, resets /.test(plan)
       && /\d+%, (\$\d+|under \$1) at API prices/.test(plan), plan);
    ck("no standup line and no link to Settings for it (TR-1858)", (await page.getByTestId("crew-standup").count()) === 0
       && (await page.getByTestId("standup-morning-link").count()) === 0);
    ck("pace and grants are not set here: no switch, no pace control, no pacing banner", (await page.getByRole("switch").count()) === 0
       && (await page.getByRole("checkbox").count()) === 0 && (await page.getByText(/^pace\b/i).count()) === 0 && (await page.getByTestId("crew-pacing").count()) === 0);

    // 4. the Rules tab: its own read only; where accepted rules go; markup is text; reject one, accept the other
    pageCalls.length = 0;
    const tabsAt = (await page.getByTestId("crew-tabs").boundingBox()).y;
    const leadAt = (await page.getByTestId("crew-count").boundingBox()).y;
    await tabOf(page, "Proposed rules").click();
    await page.getByTestId("crew-rules").waitFor();
    await settle(page);
    ck("the Rules tab is in the address and reads only the rules",
       new URL(page.url()).search === "?tab=rules" && JSON.stringify([...new Set(pageCalls)]) === JSON.stringify(["/api/factory/crew/rules"]),
       `${page.url()} ${pageCalls.join(", ")}`);
    ck("the Rules tab hides the person dropdown but keeps its place",
       await page.getByTestId("crew-person-slot").evaluate((e) => getComputedStyle(e).visibility === "hidden" && e.getAttribute("aria-hidden") === "true"));
    ck("nothing above the tab's content moves: the tabs and the tab's first line stay where they were on the Crew tab",
       (await page.getByTestId("crew-tabs").boundingBox()).y === tabsAt && (await page.getByTestId("crew-rules-where").boundingBox()).y === leadAt,
       `${tabsAt} ${leadAt} ${(await page.getByTestId("crew-tabs").boundingBox()).y} ${(await page.getByTestId("crew-rules-where").boundingBox()).y}`);
    const rules = page.getByTestId("crew-rule");
    ck("two rules the reviewer proposes; the tab carries no count", (await rules.count()) === 2
       && /^Proposed rules$/.test((await tabOf(page, "Proposed rules").innerText()).trim()), `${await rules.count()}`);
    const where = page.getByTestId("crew-rules-where");
    ck("a line says where accepted rules go, and links the crew's rules in Docs and memory",
       /^Accepted rules go to the crew's rules in Docs and memory, or to the project's AGENTS\.md\.$/.test((await where.innerText()).trim())
       && /^\/docs(\?doc=.+)?$/.test(await page.getByTestId("crew-rules-link").getAttribute("href")), await where.innerText());
    const markup = rules.filter({ hasText: "on a red check" });
    ck("markup in a rule shows as text", /<i>on a red check<\/i>/.test(await markup.innerText()) && (await markup.locator("i").count()) === 0);
    ck("each rule says where it goes and when (TR-1223)", /For (every project|\S+) · .*6 hours ago/.test(await markup.innerText()), await markup.innerText());
    const forY = rules.filter({ hasText: "missing tests" }).getByRole("link", { name: "For project-y" });
    ck("a rule for one project links that project's Docs and memory", (await forY.getAttribute("href")) === `/projects/${ids["project-y"]}/docs`,
       await rules.filter({ hasText: "missing tests" }).innerText());
    await checkWords(page, ck, "live rules");
    await shot(page, "live-rules-1440.png");
    const rejected = page.waitForResponse((r) => /\/api\/rule-proposals\/.+\/reject$/.test(r.url()) && r.request().method() === "POST");
    await markup.getByRole("button", { name: "Reject" }).click();
    ck("Reject is one POST that answers 200", (await rejected).status() === 200);
    await settle(page);
    ck("the rejected rule is gone", (await rules.count()) === 1 && !/red check/.test(await page.getByTestId("crew-rules").innerText()));
    const accepted = page.waitForResponse((r) => /\/api\/rule-proposals\/.+\/accept$/.test(r.url()) && r.request().method() === "POST");
    await rules.first().getByRole("button", { name: "Accept" }).click();
    ck("Accept is one POST that answers 200", (await accepted).status() === 200);
    await settle(page);
    ck("no rules are left, and it says so", /No rules are proposed\./.test(await page.getByTestId("crew-rules").innerText()) && (await rules.count()) === 0);
    await tabOf(page, "Crew").click();
    await page.getByTestId("crew-builders").waitFor();
    await settle(page);
    await checkWords(page, ck, "live");
    await shot(page, "live-1440.png");

    // 5. the fold
    const fold = m1.getByTestId("member-fold");
    ck("the fold is closed, its button says Show what it did", (await fold.innerText()) === "Show what it did" && (await fold.getAttribute("aria-expanded")) === "false");
    const detailRead = page.waitForResponse((r) => /\/api\/crew\/project-x-build-m1\?recent=0&conversation=200&crew=[^&]+$/.test(r.url()));
    await fold.click();
    ck("opening it reads that member's lines, once, of its own crew (TR-1223)", (await detailRead).status() === 200);
    await m1.getByTestId("member-conversation").waitFor();
    const lines = await m1.getByTestId("member-conversation").innerText();
    ck("it reads as a conversation, its text as text, markup included (TR-1177)",
       lines.includes("<script>alert(1)</script> & more") && (await m1.getByTestId("member-conversation").locator("script").count()) === 0, lines);
    ck("what it said is the person-facing text of the member, exempt from the words rule",
       (await m1.getByTestId("bubble-said").count()) > 0
       && (await m1.getByTestId("bubble-said").first().locator("[data-user-text]").count()) > 0);
    ck("it says how to open the member in a terminal", /Open in a terminal/.test(await m1.getByTestId("member-detail").innerText())
       && (await m1.getByTestId("member-attach").innerText()) === "tares factory crew attach project-x-build-m1");
    ck("the button says Hide what it did", (await fold.innerText()) === "Hide what it did");
    await checkWords(page, ck, "live, fold open");
    await shot(page, "live-fold-1440.png");
    const asked = page.waitForResponse((r) => /\/api\/crew\/project-x-build-m1\/context\?crew=[^&]+$/.test(r.url()) && r.request().method() === "POST");
    await m1.getByRole("button", { name: "Read memory again" }).click();
    ck("Read memory again is one POST that answers 200", (await asked).status() === 200);
    ck("and says it was asked", /Asked\. It answers in a few seconds\./.test(await m1.innerText()));
    await fold.click();
    ck("closing the fold hides the lines", (await m1.getByTestId("member-detail").count()) === 0);
    ck("the lines were read once for the one fold that was opened", detailCalls.filter((c) => c.startsWith("GET")).length === 1, detailCalls.join(", "));

    // 5b. review of PR 602: a full output that does not load is tried once; Show earlier and the live
    // refresh leave no gap (the member's answers are replaced with controlled ones)
    {
      const c = await browser.newContext({ viewport: { width: 1440, height: 900 } });
      const p = await c.newPage();
      const at = (m) => `2026-11-11T10:${String(m % 60).padStart(2, "0")}:00+00:00`;
      const said = (n) => ({ kind: "said", at: at(n), text: `line ${n}` });
      let toolCalls = 0;
      await p.route(/\/api\/crew\/[^/?]+\/tool\//, (r) => { toolCalls++; r.fulfill({ status: 404, contentType: "application/json", body: '{"detail":"no tool call"}' }); });
      let total = 200;
      const asked = [];
      await p.route(/\/api\/crew\/[^/?]+\?/, async (r) => {
        const u = new URL(r.request().url());
        const before = u.searchParams.get("before"), since = u.searchParams.get("since");
        asked.push(before !== null ? `before=${before}` : since !== null ? `since=${since}` : "live");
        const real = await (await r.fetch()).json();
        const end = before !== null ? Number(before) : total;
        const start = since !== null ? Number(since) : Math.max(end - 100, 0);
        const conversation = Array.from({ length: end - start }, (_, i) => said(start + i));
        if (before === null && since === null) conversation.push({ kind: "tool", at: at(1), id: "big1", name: "Bash", summary: "cmd big1", input: "{}", output: "short", failed: false, ms: 100, more: true });
        r.fulfill({ json: { ...real, conversation, conversation_from: start } });
      });
      await p.goto(`${BASE}/crew`, { waitUntil: "load" });
      await p.getByTestId("member-fold").first().click();
      await p.getByText("cmd big1").first().click();
      await p.getByTestId("tool-output-missed").waitFor();
      await p.waitForTimeout(1500);
      ck("a full output that does not load is asked for once, and says so", toolCalls === 1, `${toolCalls} requests`);
      await p.getByTestId("conversation-earlier").click();
      await p.getByText("line 0", { exact: true }).waitFor();
      total = 250;
      await p.waitForTimeout(11000);
      const shown = await p.getByTestId("conversation-scroll").innerText();
      const missing = [];
      for (let n = 0; n < 250; n++) if (!new RegExp(`\\bline ${n}\\b`).test(shown)) missing.push(n);
      ck("Show earlier then a refresh: every line is there, none twice", missing.length === 0
         && (shown.match(/\bline 150\b/g) || []).length === 1, `missing ${missing.slice(0, 5).join(",")}; asked ${asked.join(", ")}`);
      ck("the refresh after Show earlier reads from where the earlier lines end", asked.includes("since=100"), asked.join(", "));
      await c.close();
    }

    // 6. an error, then Retry
    await page.route("**/api/factory/crew", (r) => r.abort());
    await page.goto(`${BASE}/crew`, { waitUntil: "load" });
    await page.getByRole("button", { name: "Retry" }).waitFor();
    ck("a cell that does not answer: the crew did not load, and Retry", /The crew did not load\./.test(await page.getByTestId("factory-crew").innerText()));
    await checkWords(page, ck, "live error");
    await page.unroute("**/api/factory/crew");
    await page.getByRole("button", { name: "Retry" }).click();
    await page.getByTestId("crew-builders").waitFor();
    ck("Retry brings the crew back", (await page.getByRole("button", { name: "Retry" }).count()) === 0 && (await page.getByTestId("crew-member").count()) >= 5);
    await ctx.close();

    // 7. the sample flag is needed: without it the address alone loads the cell
    {
      const { ctx: c, page: p } = await newPage(1440);
      await p.goto(`${BASE}/crew?sample=busy`, { waitUntil: "load" });
      await p.getByTestId("crew-builders").waitFor();
      ck("without the sample flag ?sample= shows the cell's crew", !/Handing out the tickets of project-x/.test(await p.getByTestId("factory-crew").innerText())
         && /Working on Footer/.test(await p.getByTestId("factory-crew").innerText()));
      await c.close();
    }

    // 8. L4 with no releaser and a window at 86%: the sentence, no Releaser, the new words
    {
      const put = await api("/api/crew/settings", { method: "PUT", body: JSON.stringify({ autonomy: "L4-ship", releaser: false, builders_max: 4, pace: true }) });
      ck("the crew's settings are changed", put.status === 200, `${put.status}`);
      const now = new Date();
      const line = { type: "claude_plan", timestamp: now.toISOString(), usage_report: { session: { total_cost_usd: 0 }, rate_limits: { limits: [
        { kind: "session", group: "session", percent: 86, scope: null, resets_at: new Date(now.getTime() + 2 * 3600e3).toISOString(), severity: "normal", is_active: true },
        { kind: "weekly_all", group: "weekly", percent: 61, scope: null, resets_at: new Date(now.getTime() + 2 * 86400e3).toISOString(), severity: "normal", is_active: false }],
        extra_usage: { is_enabled: false, monthly_limit: null } } } };
      const ing = await fetch(`${BASE}/ingest/claude_code`, { method: "POST", headers: { "content-type": "application/x-ndjson" }, body: JSON.stringify(line) + "\n" });
      ck("a plan reading at 86% is sent", ing.status < 300, `${ing.status}`);
      const { ctx: c, page: p } = await newPage(1440);
      await p.goto(`${BASE}/crew`, { waitUntil: "load" });
      await p.getByTestId("crew-pacing").waitFor();
      const t = await p.getByTestId("crew-pacing").innerText();
      ck("pacing is a sentence at the top, naming the window and when it ends", /^Pacing: the 5-hour window is at 86%, so no new builder starts until /.test(t.trim()), t);
      ck("no Releaser now, and the words follow", (await member(p, "Releaser").count()) === 0
         && (await p.getByTestId("crew-how-far").count()) === 0);
      ck("the 5-hour bar at 86% is ink, the pacing sentence says it is full (TR-1273)", await p.getByTestId("crew-plan").locator("[role=progressbar]").first().evaluate((b) => !b.className.includes("--warn") && b.className.includes("bg-foreground")));
      await checkWords(p, ck, "live paced");
      await shot(p, "live-paced-1440.png");
      await c.close();
    }

    // 9. the live page at 390 px
    {
      const { ctx: c, page: p } = await newPage(390);
      await p.goto(`${BASE}/crew`, { waitUntil: "load" });
      await p.getByTestId("crew-builders").waitFor();
      await settle(p);
      ck("390: the page does not scroll sideways", (await overflow(p)) <= 0, `${await overflow(p)}px`);
      const first = p.getByTestId("crew-member").first();
      const pos = await first.evaluate((r) => {
        const role = r.firstElementChild.getBoundingClientRect();
        const state = r.querySelector("[data-testid=member-state]").getBoundingClientRect();
        return { below: state.top >= role.bottom - 1 };
      });
      ck("390: the state sits under the role", pos.below, JSON.stringify(pos));
      await p.getByTestId("member-fold").first().click();
      await p.getByTestId("member-conversation").first().waitFor();
      ck("390: an open fold does not scroll sideways", (await overflow(p)) <= 0, `${await overflow(p)}px`);
      await checkWords(p, ck, "390 live");
      await shot(p, "live-390.png");
      await c.close();
    }

    // 10. every sample state at 1440 and 390: its words, no sideways scroll, a screenshot
    for (const width of [1440, 390]) {
      for (const name of SAMPLES) {
        const { ctx: c, page: p } = await newPage(width, true);
        const tag = `${width} sample ${name}`;
        await p.goto(`${BASE}/crew?sample=${name}`, { waitUntil: "load" });
        if (name === "load") await p.getByTestId("crew-loading").waitFor();
        else if (name === "err") await p.getByRole("button", { name: "Retry" }).waitFor();
        else await p.locator("[data-testid=crew-people], [data-testid=crew-not-started]").first().waitFor();
        await settle(p);
        const text = await p.getByTestId("factory-crew").innerText();
        if (name === "load") ck(`${tag}: it is the loading state, no crew`, (await p.getByTestId("crew-member").count()) === 0 && (await p.getByTestId("crew-loading").isVisible()));
        if (name === "err") ck(`${tag}: it says the crew did not load and offers Retry`, /The crew did not load\./.test(text) && (await p.getByRole("button", { name: "Retry" }).count()) === 1 && (await p.getByTestId("crew-member").count()) === 0, text);
        if (name === "busy") ck(`${tag}: 6 members shown, no finished one, no Releaser`, (await p.getByTestId("crew-member").count()) === 6 && !/Releaser/.test(text), `${await p.getByTestId("crew-member").count()}`);
        if (name === "fold") {
          await p.getByTestId("member-fold").nth(3).click();
          await p.getByTestId("member-conversation").waitFor();
          const convo = p.getByTestId("member-conversation");
          ck(`${tag}: the conversation shows text as text`, /<b>not markup<\/b>/.test(await convo.innerText()) && (await convo.locator("b").count()) === 0);
          const md = convo.getByTestId("bubble-said").filter({ hasText: "Crew on the machine" });
          ck(`${tag}: a message reads as markdown: bold, a list and code, no stars left (TR-1177)`,
             (await md.locator("strong").count()) === 3 && (await md.locator("li").count()) === 2 && (await md.locator("code").count()) === 2
             && !/\*\*/.test(await md.innerText()));
          ck(`${tag}: messages on both sides, tool cards, a failed one, a group and dividers (TR-1177)`,
             (await convo.getByTestId("bubble-said").count()) > 0 && (await convo.getByTestId("bubble-asked").count()) === 2
             && (await convo.getByTestId("bubble-factory").count()) === 1 && (await convo.locator("[data-failed=true]").count()) === 1
             && (await convo.getByTestId("tool-group").count()) === 1 && (await convo.getByTestId("conversation-divider").count()) === 2);
          ck(`${tag}: it opens at the newest and says it follows`,
             (await convo.getByTestId("conversation-following").count()) === 1
             && (await convo.getByTestId("conversation-scroll").evaluate((e) => e.scrollHeight - e.scrollTop - e.clientHeight < 48)));
          const bash = convo.locator("[data-testid=tool-card][data-tool=Bash]").first();
          ck(`${tag}: closed, a Bash card's header says what it does, in words (TR-1317)`,
             (await bash.getByTestId("tool-summary").innerText()) === "Check the frozen kit");
          await convo.getByTestId("tool-head").nth(1).click();
          ck(`${tag}: a Bash card opens to its description, its command and its output with the exit status (TR-1317)`,
             (await bash.getByTestId("tool-description").innerText()) === "Check the frozen kit"
             && (await bash.getByTestId("tool-command").innerText()) === "$ bash tests/factory/claude_update_test.sh"
             && (await bash.getByTestId("tool-mark").innerText()) === "exit 1" && (await bash.getByTestId("tool-mark").getAttribute("data-ok")) === "false"
             && /^FAIL cc_frozen_midround: unknown flag --known/.test(await bash.getByTestId("tool-output").innerText())
             && (await bash.getByTestId("tool-input").count()) === 0 && (await bash.getByTestId("tool-copy").count()) === 2,
             await bash.getByTestId("tool-body").innerText());
          await p.evaluate(() => {
            window.__copied = "";
            Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: (t) => { window.__copied = t; return Promise.resolve(); } } });
          });
          await bash.getByTestId("tool-copy").first().click();
          const copied = await p.evaluate(() => window.__copied);
          ck(`${tag}: the command's Copy copies the call's input as it came`,
             (() => { try { return JSON.parse(copied).description === "Check the frozen kit"; } catch { return false; } })(), copied);
          await bash.getByTestId("tool-raw").click();
          ck(`${tag}: Raw shows the plain Input and Output blocks, each with Copy, and the switch stays`,
             (await convo.getByTestId("tool-input").count()) === 1 && /Exit code 1\nFAIL cc_frozen_midround/.test(await bash.getByTestId("tool-output").innerText())
             && (await bash.getByTestId("tool-copy").count()) === 2 && (await bash.getByTestId("tool-raw").getAttribute("aria-pressed")) === "true");
          const bashInput = convo.getByTestId("tool-input");
          ck(`${tag}: the input is JSON in colour: keys, strings and numbers each their own span`,
             (await bashInput.getAttribute("data-look")) === "json" && (await bashInput.locator("span").count()) >= 4
             && /"command": "bash tests\/factory\/claude_update_test.sh"/.test(await bashInput.innerText()));
          await convo.getByTestId("tool-head").nth(0).click();
          const editIn = convo.getByTestId("tool-input").first();
          ck(`${tag}: an Edit call's input reads as a change, taken out red and put in green`,
             (await editIn.getAttribute("data-look")) === "diff" && /^-check cc_frozen_midround/m.test(await editIn.innerText())
             && /^\+check cc_frozen_midround --known/m.test(await editIn.innerText()));
          ck(`${tag}: an output that is a diff is coloured too, and plain output stays plain`,
             (await convo.getByTestId("tool-output").first().getAttribute("data-look")) === "diff"
             && (await convo.getByTestId("tool-output").nth(1).getAttribute("data-look")) === "plain");
          await convo.getByTestId("tool-head").nth(0).click();
          await bash.getByTestId("tool-formatted").click();
          ck(`${tag}: Formatted brings the Bash body back`, (await bash.getByTestId("tool-command").count()) === 1);
          await convo.getByTestId("tool-head").nth(1).click();

          const plan = convo.locator("[data-testid=tool-card][data-tool=TodoWrite]");
          ck(`${tag}: closed, a TodoWrite card is the plan and counts what is done (TR-1317)`,
             /^Plan/.test(await plan.getByTestId("tool-head").innerText()) && (await plan.getByTestId("tool-summary").innerText()) === "2 of 4 done · Renaming the variable");
          await plan.getByTestId("tool-head").click();
          const stepStates = await plan.getByTestId("plan-step").evaluateAll((a) => a.map((e) => e.dataset.status));
          ck(`${tag}: open, it is a checklist with a progress bar`,
             JSON.stringify(stepStates) === JSON.stringify(["completed", "completed", "in_progress", "pending"])
             && (await plan.locator("[role=img][aria-label='2 of 4 done']").count()) === 1 && (await plan.getByTestId("tool-output").count()) === 0, JSON.stringify(stepStates));
          await plan.getByTestId("tool-head").click();

          const agent = convo.locator("[data-testid=tool-card][data-tool=Agent]");
          ck(`${tag}: closed, an Agent card shows its description and the helper's type (TR-1317)`,
             (await agent.getByTestId("tool-summary").innerText()) === "Find every use of the old name" && (await agent.getByTestId("tool-tag").innerText()) === "Explore");
          await agent.getByTestId("tool-head").click();
          ck(`${tag}: open, the brief and the report read as markdown`,
             (await agent.getByTestId("tool-brief").locator("code").count()) === 3
             && (await agent.getByTestId("tool-report").locator("h2").innerText()) === "Found 2 places"
             && (await agent.getByTestId("tool-report").locator("li").count()) === 2 && !/\*\*/.test(await agent.getByTestId("tool-report").innerText())
             && (await agent.getByTestId("tool-mark").innerText()) === "done");
          await agent.getByTestId("tool-head").click();

          await convo.getByTestId("group-head").click();
          const cut = convo.getByTestId("tool-group").locator("[data-testid=tool-card][data-tool=Bash]").nth(1);
          await cut.getByTestId("tool-head").click();
          ck(`${tag}: a Bash input the list cut short shows the plain blocks, no switch, no error (TR-1317)`,
             (await cut.getByTestId("tool-body").getAttribute("data-shaped")) === "false" && (await cut.getByTestId("tool-input").count()) === 1
             && (await cut.getByTestId("tool-switch").count()) === 0 && /cat > notes\.md/.test(await cut.getByTestId("tool-input").innerText()));
          await cut.getByTestId("tool-head").click();
          const fetchCard = convo.locator("[data-testid=tool-card][data-tool=WebFetch]");
          await fetchCard.getByTestId("tool-head").click();
          ck(`${tag}: a tool with no view of its own looks as it did`,
             (await fetchCard.getByTestId("tool-input").count()) === 1 && (await fetchCard.getByTestId("tool-switch").count()) === 0
             && (await fetchCard.getByTestId("tool-title").innerText()) === "WebFetch"
             && (await fetchCard.getByTestId("tool-summary").innerText()) === "https://docs.glassflow.ai/tares");
          await fetchCard.getByTestId("tool-head").click();

          const send = convo.locator("[data-testid=tool-card][data-tool=SendMessage]");
          ck(`${tag}: closed, a message names who it went to and its first line (TR-1317)`,
             (await send.getByTestId("tool-title").innerText()) === "To crew-reviewer" && (await send.getByTestId("tool-summary").innerText()) === "PR #595 is ready.");
          await send.getByTestId("tool-head").click();
          ck(`${tag}: open, the message reads as markdown and the answer stays in Raw`,
             (await send.getByTestId("tool-message").locator("li").count()) === 2 && (await send.getByTestId("tool-message").locator("strong").innerText()) === "known"
             && (await send.getByTestId("tool-output").count()) === 0);
          await send.getByTestId("tool-head").click();

          const read = convo.locator("[data-testid=tool-card][data-tool=Read]");
          ck(`${tag}: closed, a Read card names the file and the lines (TR-1317)`,
             (await read.getByTestId("tool-summary").innerText()) === "/w/shop/tests/factory/lib.sh · lines 10-14");
          await read.getByTestId("tool-head").click();
          const nums = await read.getByTestId("line-number").allInnerTexts();
          ck(`${tag}: open, the code has its line numbers beside it, not in it`,
             JSON.stringify(nums) === JSON.stringify(["10", "11", "12", "13", "14"])
             && !/\t/.test(await read.getByTestId("tool-lines").innerText().then((x) => x.replace(/^\d+/gm, "")))
             && /check\(\) \{/.test(await read.getByTestId("tool-lines").innerText()), JSON.stringify(nums));
          await read.getByTestId("tool-head").click();

          const grep = convo.locator("[data-testid=tool-card][data-tool=Grep]");
          ck(`${tag}: closed, a Grep card says its pattern, where, and how many files (TR-1317)`,
             (await grep.getByTestId("tool-summary").innerText()) === "KNOWN_DIFFS in /w/shop · 2 files");
          await grep.getByTestId("tool-head").click();
          const found = await grep.getByTestId("match-file").allInnerTexts();
          ck(`${tag}: open, the files it found, relative to where it looked, with their counts`,
             JSON.stringify(found.map((x) => x.replace(/\s+/g, " "))) === JSON.stringify(["tests/factory/claude_update_test.sh 3", "tests/factory/lib.sh 1"]), JSON.stringify(found));
          await grep.getByTestId("tool-head").click();

          const glob = convo.locator("[data-testid=tool-card][data-tool=Glob]");
          ck(`${tag}: a Glob that found nothing says so in the header`,
             (await glob.getByTestId("tool-summary").innerText()) === "docs/**/*.md in /w/shop · no files");
          await glob.getByTestId("tool-head").click();
          ck(`${tag}: and in the body`, (await glob.getByTestId("matches-none").count()) === 1);
          await glob.getByTestId("tool-head").click();
          await convo.getByTestId("group-head").click();
          await convo.getByTestId("group-head").click();
          await convo.getByTestId("tool-group").getByTestId("tool-head").nth(1).click();
          await p.waitForFunction(() => /case 120/.test(document.querySelector("[data-testid=tool-group] [data-testid=tool-output]")?.textContent || ""));
          ck(`${tag}: an output the list cut loads whole when its card opens`, true);
          await convo.getByTestId("conversation-open-all").click();
          ck(`${tag}: Open all tools opens every card`, (await convo.getByTestId("tool-body").count()) === 13);
          await convo.getByTestId("conversation-scroll").evaluate((e) => { e.scrollTop = 0; e.dispatchEvent(new Event("scroll")); });
          await p.waitForTimeout(100);
          ck(`${tag}: scrolled up, it stops following and offers the newest`, (await convo.getByTestId("conversation-newest").count()) === 1);
          ck(`${tag}: open, no sideways scroll`, (await overflow(p)) <= 0, `${await overflow(p)}px`);
          ck(`${tag}: the attach command shows`, /tares factory crew attach /.test(await p.getByTestId("member-attach").innerText()));
          await checkWords(p, ck, `${tag} open`);
          await shot(p, `crew-fold-open-${width}.png`);
        }
        if (name === "l3") ck(`${tag}: a Releaser and a reviewer waiting for you`, /Releaser/.test(text) && /Waiting for you/.test(text), text);
        if (name === "noreading") {
          const plan = await p.getByTestId("crew-plan").innerText();
          ck(`${tag}: no reading yet: the heading, the line and the week, no limits (TR-1857)`,
             /^Your Claude plan/.test(plan.trim()) && (await p.getByTestId("crew-plan-empty").innerText()).trim() === "No Claude plan reading from this crew yet."
             && !/% used/.test(plan) && /project-x\s+100%, \$3 at API prices/.test(plan), plan);
        }
        if (name === "pace") ck(`${tag}: the pacing banner and no switch`, (await p.getByTestId("crew-pacing").isVisible()) && (await p.getByRole("switch").count()) === 0);
        if (name === "quiet") {
          ck(`${tag}: everybody is not heard from and says what it last did`,
             (await p.getByTestId("crew-member").and(p.locator("[data-state='not heard']")).count()) === 4
             && /Not heard from in 2 hours, last seen working/.test(text) && (await p.getByTestId("crew-of-person-summary").count()) === 0, text);
          ck(`${tag}: the crew may be marked ended, and each quiet member too`,
             (await p.getByTestId("crew-end").count()) === 1 && (await p.getByTestId("member-end").count()) === 4);
        }
        if (name === "none") ck(`${tag}: Your crews (0), not started, how to start it, no other section (TR-1859)`, /The crew is not started\./.test(text) && (await p.getByTestId("crew-not-started").locator("code").innerText()) === "tares factory crew up"
           && JSON.stringify(await heads(p)) === JSON.stringify([]) && (await p.getByTestId("crew-member").count()) === 0
           && /Your crews \(0\)/.test(await p.getByTestId("crew-person").innerText())
           && (await p.getByTestId("crew-count").innerText()).trim() === "No crew has reported yet.", JSON.stringify(await heads(p)));
        if (name === "team") {
          const crews = p.getByTestId("crew-of-person");
          ck(`${tag}: All crews of more than one person: no Claude plan section (TR-1857)`, (await p.getByTestId("crew-plan").count()) === 0);
          ck(`${tag}: every crew, with the dropdown on All crews and the tab's line counting the running ones (TR-1856)`,
             /^1 crew, [01] active in the last hour\.$/.test((await p.getByTestId("crew-count").innerText()).trim())
             && /All crews \(3\)/.test(await p.getByTestId("crew-person").innerText()), await p.getByTestId("crew-count").innerText());
          ck(`${tag}: the running crew is a line of its own, the reader's, with its machine and when it was last active`,
             (await crews.count()) === 1 && /^ashish-mbp\s+Ashish \(you\) on ashish-mbp\s+Last active /.test((await crews.nth(0).locator("h2").first().innerText()).trim())
             && /^Last active /.test(await crews.nth(0).getByTestId("crew-of-person-line").innerText())
             && (await p.getByTestId("crew-ended-toggle").innerText()) === "Show 2 ended crews");
          await p.getByTestId("crew-ended-toggle").click();
          ck(`${tag}: Show 2 ended crews shows them, folded, with when each was last active and an unknown machine`,
             (await crews.count()) === 3 && /Last active 1 hour ago/.test(await crews.nth(1).innerText())
             && /on an unknown machine/.test(await crews.nth(2).locator("h2").first().innerText())
             && (await crews.nth(1).getByTestId("crew-of-person-body").count()) === 0 && (await crews.nth(2).getByTestId("crew-of-person-body").count()) === 0);
          ck(`${tag}: the reader's running crew starts open, with its builders`,
             (await crews.nth(0).getByTestId("crew-of-person-body").count()) === 1
             && (await crews.nth(0).getByTestId("crew-builders").getByTestId("crew-member").count()) === 3);
          await crews.nth(1).getByTestId("crew-of-person-toggle").click();
          await crews.nth(1).getByTestId("crew-builders").waitFor();
          ck(`${tag}: opening a folded crew reads and shows only its own members`, /Finished its work\./.test(await crews.nth(1).innerText())
             && !/Finished its work\./.test(await crews.nth(0).innerText())
             && (await crews.nth(1).getByTestId("crew-builders").getByTestId("crew-member").count()) === 0
             && (await crews.nth(1).getByTestId("crew-of-person-toggle").getAttribute("aria-expanded")) === "true");
          await crews.nth(0).getByTestId("crew-of-person-toggle").click();
          ck(`${tag}: the reader's own crew folds too`, (await crews.nth(0).getByTestId("crew-of-person-body").count()) === 0);
          await p.reload({ waitUntil: "load" });
          await p.getByTestId("crew-of-person").first().waitFor();
          await p.getByTestId("crew-ended-toggle").click();
          ck(`${tag}: the folds are kept in this browser after a reload`,
             (await p.getByTestId("crew-of-person").nth(0).getByTestId("crew-of-person-body").count()) === 0
             && (await p.getByTestId("crew-of-person").nth(1).getByTestId("crew-of-person-body").count()) === 1);
          await p.evaluate(() => { try { localStorage.removeItem("taresCrewFolds"); } catch (e) { /* none */ } });
        }
        if (name === "many") ck(`${tag}: four projects`, (await p.getByTestId("crew-group").count()) === 4);
        if (name === "long") ck(`${tag}: long names and texts wrap inside the page`, (await overflow(p)) <= 0);
        ck(`${tag}: no sideways scroll`, (await overflow(p)) <= 0, `${await overflow(p)}px`);
        await checkWords(p, ck, tag);
        await shot(p, `crew-${name}-${width}.png`);
        await c.close();
      }
    }
    // a link to one crew (Home's "Open in Crew", ?crew=<id>&member=<station>) opens that crew, even another
    // person's ended one, which the page would keep folded (review of TR-1856)
    {
      const { ctx: c, page: p } = await newPage(1440, true);
      await p.goto(`${BASE}/crew?sample=team&crew=c2&member=crew-orchestrator`, { waitUntil: "load" });
      await p.locator("[data-crew=c2] [data-testid=crew-of-person-body]").waitFor();
      ck("a link to Adam's ended crew shows the ended crews and opens his, and not the others",
         (await p.locator("[data-crew=c2] [data-testid=crew-of-person-body]").count()) === 1
         && (await p.getByTestId("crew-ended-toggle").getAttribute("aria-expanded")) === "true"
         && (await p.locator("[data-crew=c3] [data-testid=crew-of-person-body]").count()) === 0);
      await c.close();
    }

    // a sample rule is taken off the page (the sample has no cell to write to); each rule says where it goes
    {
      const { ctx: c, page: p } = await newPage(1440, true);
      await p.goto(`${BASE}/crew?sample=busy&tab=rules`, { waitUntil: "load" });
      await p.getByTestId("crew-rules").waitFor();
      const metas = await p.getByTestId("crew-rule-meta").allInnerTexts();
      ck("sample: each rule says where it goes and the tickets it came back in (TR-1223)",
         /^For project-x · 3 tickets · 2 days ago$/.test(metas[0] || "")
         && /^For every project · 6 tickets · 6 hours ago$/.test(metas[1] || ""), JSON.stringify(metas));
      await checkWords(p, ck, "sample rules");
      await shot(p, "crew-rules-1440.png");
      await p.getByTestId("crew-rule").first().getByRole("button", { name: "Reject" }).click();
      await settle(p);
      ck("sample: Reject takes the rule off the page", (await p.getByTestId("crew-rule").count()) === 1);
      await c.close();
    }

    // 11. whose crews: the dropdown, in the address; no questions of its own; Mark as ended
    {
      const { ctx: c, page: p } = await newPage(1440);
      await p.goto(`${BASE}/crew`, { waitUntil: "load" });
      await p.getByTestId("crew-builders").waitFor();
      await p.getByTestId("crew-person").click();
      await p.getByRole("option", { name: "All crews (1)" }).click();
      await p.waitForURL(/\?person=all$/);
      await p.getByTestId("crew-builders").waitFor();
      ck("choosing All crews puts it in the address, and the dropdown says so",
         /All crews \(1\)/.test(await p.getByTestId("crew-person").innerText()));
      await p.reload({ waitUntil: "load" });
      await p.getByTestId("crew-builders").waitFor();
      ck("the choice survives a reload", /All crews \(1\)/.test(await p.getByTestId("crew-person").innerText()));
      await p.goto(`${BASE}/crew#desk-D1`, { waitUntil: "load" });
      await p.getByTestId("crew-builders").waitFor();
      ck("the page has no questions of its own, and an old #desk- link opens it with nothing to scroll to",
         (await p.getByTestId("crew-questions").count()) === 0 && (await p.evaluate(() => window.scrollY)) === 0);
      const quiet = member(p, "Not heard from in 2 hours");
      const ended = p.waitForResponse((r) => /\/api\/crew\/project-y-build-m1\/end\?crew=[^&]+$/.test(r.url()) && r.request().method() === "POST");
      await quiet.getByTestId("member-end").click();
      ck("Mark as ended is one POST to the station's end route that answers 200", (await ended).status() === 200);
      await p.waitForFunction(() => !/Not heard from in 2 hours/.test(document.querySelector("[data-testid=crew-builders]")?.textContent || ""));
      ck("the builder it ended leaves the crew: no finished builder is shown",
         (await p.getByTestId("crew-builders").getByTestId("crew-member").count()) === 2 && (await p.getByTestId("member-end").count()) === 0,
         await p.getByTestId("crew-builders").innerText());
      await checkWords(p, ck, "live after Mark as ended");
      await c.close();
    }

    // 12. the Autonomy tab (TR-1859): its own read and the dropdown's; the reader's own changed here; All
    // crews is the team's ceiling, saved by its own route
    {
      const { ctx: c, page: p } = await newPage(1440);
      const calls = [];
      p.on("request", (r) => { const u = new URL(r.url()); if (/^\/api\/factory\/crew/.test(u.pathname)) calls.push(u.pathname); });
      const reads = expectOneCall(p, "/api/factory/crew/autonomy", ["/api/factory/crew/people"]);
      await p.goto(`${BASE}/crew?tab=autonomy`, { waitUntil: "load" });
      await p.getByTestId("crew-autonomy").waitFor();
      await reads(ck, "/crew?tab=autonomy");
      ck("the Autonomy tab reads no crew, session or rule", !calls.some((x) => !["/api/factory/crew/autonomy", "/api/factory/crew/people"].includes(x)), calls.join(", "));
      ck("Autonomy is the current tab, under the dropdown on Your crews",
         (await tabOf(p, "Autonomy").getAttribute("aria-current")) === "page"
         && /Your crews \(1\)/.test(await p.getByTestId("crew-person").innerText()));
      const au = p.getByTestId("crew-autonomy");
      ck("the cell's own person: their settings are the team's, so no team line, and they change them",
         (await p.getByTestId("crew-autonomy-title").innerText()) === "Your autonomy"
         && (await p.getByTestId("crew-autonomy-team").count()) === 0 && (await p.getByTestId("crew-autonomy-read-only").count()) === 0);
      ck("who merges, releases, builders at once, the second check and pacing, as saved",
         (await p.getByTestId("how-L4-ship").getAttribute("aria-checked")) === "true"
         && /No releases\./.test(await p.getByTestId("row-releases").innerText())
         && (await p.getByTestId("builders-count").innerText()) === "4"
         && (await p.getByTestId("toggle-challenger").getAttribute("aria-checked")) === "false"
         && (await p.getByTestId("toggle-pace").getAttribute("aria-checked")) === "true"
         && /^Pacing is on\. The crew slows down before the plan's limits\.$/m.test(await p.getByTestId("row-pace").innerText()), await au.innerText());
      const put = p.waitForRequest((r) => new URL(r.url()).pathname === "/api/crew/settings" && r.method() === "PUT");
      await p.getByTestId("builders-more").click();
      const sent = await put;
      ck("one more builder is one PUT of that field to the person's own route", sent.postData() === JSON.stringify({ builders_max: 5 }), sent.postData());
      await p.waitForFunction(() => document.querySelector("[data-testid=builders-count]")?.textContent === "5");
      await p.getByTestId("how-L3-review").click();
      await p.waitForFunction(() => document.querySelector("[data-testid=how-L3-review]")?.getAttribute("aria-checked") === "true");
      const saved = await (await api("/api/crew/settings")).json();
      ck("and both are saved", saved.builders_max === 5 && saved.autonomy === "L3-review", JSON.stringify(saved));
      await p.getByTestId("how-L4-ship").click();
      await p.getByTestId("confirm-ship").waitFor();
      ck("letting the crew merge asks first", /Let the crew merge on its own\?/.test(await p.getByTestId("confirm-ship").innerText()));
      await p.getByRole("button", { name: "Keep approving" }).click();
      await checkWords(p, ck, "live autonomy");
      await shot(p, "live-autonomy-1440.png");
      await p.getByTestId("crew-person").click();
      await p.getByRole("option", { name: "All crews (1)" }).click();
      await p.waitForURL(/\?tab=autonomy&person=all$/);
      await p.waitForFunction(() => document.querySelector("[data-testid=crew-autonomy-title]")?.textContent === "The team's ceiling");
      ck("All crews keeps the tab and shows the team's ceiling, with what it holds every person to",
         /^The most any crew may do\. Each person can choose stricter for their own crews\.$/.test(await p.getByTestId("crew-autonomy-lead").innerText()));
      const team = p.waitForRequest((r) => new URL(r.url()).pathname === "/api/crew/settings/team" && r.method() === "PUT");
      await p.getByTestId("toggle-challenger").click();
      const tsent = await team;
      ck("a change there is one PUT to the team's own route", tsent.postData() === JSON.stringify({ challenger: true }), tsent.postData());
      await p.waitForFunction(() => document.querySelector("[data-testid=toggle-challenger]")?.getAttribute("aria-checked") === "true");
      await checkWords(p, ck, "live team autonomy");
      await tabOf(p, "Crew").click();
      await p.getByTestId("crew-of-person").first().waitFor();
      ck("the Crew tab keeps the choice", new URL(p.url()).search === "?person=all", p.url());
      await c.close();
      const { ctx: c2, page: p2 } = await newPage(390);
      await p2.goto(`${BASE}/crew?tab=autonomy`, { waitUntil: "load" });
      await p2.getByTestId("crew-autonomy").waitFor();
      ck("390: the Autonomy tab does not scroll sideways", (await overflow(p2)) <= 0, `${await overflow(p2)}px`);
      await shot(p2, "live-autonomy-390.png");
      await c2.close();
    }

    // 13. the Autonomy tab's samples: another person's is read only, by name; the team's; the L3 crew
    {
      const { ctx: c, page: p } = await newPage(1440, true);
      for (const [q, label] of [["team&person=p2", "another person"], ["team&person=all", "the team"], ["team&person=p1", "held by the team"],
                                ["l3", "L3"], ["codex", "codex"], ["codexon", "codexon"], ["codexteam", "codexteam"], ["load", "loading"], ["err", "failed"]]) {
        await p.goto(`${BASE}/crew?sample=${q}&tab=autonomy`, { waitUntil: "load" });
        if (label === "loading") {
          await p.getByTestId("crew-autonomy-loading").waitFor();
          ck(`sample ${label}: the tab shows it is loading`, true);
          continue;
        }
        if (label === "failed") {
          await p.getByText("The autonomy did not load.").waitFor();
          ck(`sample ${label}: the tab says it did not load, with Retry`, (await p.getByRole("button", { name: "Retry" }).count()) >= 1);
          continue;
        }
        await p.getByTestId("crew-autonomy").waitFor();
        const text = await p.getByTestId("crew-autonomy").innerText();
        if (label === "another person") {
          ck("sample: another person's autonomy is titled with their name, read only, every control off",
             (await p.getByTestId("crew-autonomy-title").innerText()) === "Adam's autonomy"
             && /Only Adam can change these\./.test(text) && /Theirs can be stricter, not looser\./.test(text)
             && (await p.getByTestId("toggle-pace").isDisabled()) && (await p.getByTestId("builders-more").isDisabled())
             && (await p.getByTestId("how-L4-ship").isDisabled()), text);
        }
        if (label === "held by the team") {
          ck("sample: what the team's ceiling forbids is off on your own, and says why",
             (await p.getByTestId("how-L4-ship").isDisabled()) && !(await p.getByTestId("how-L3-review").isDisabled())
             && (await p.getByTestId("toggle-challenger").isDisabled()) && !(await p.getByTestId("toggle-pace").isDisabled())
             && /The team requires you to approve each merge\./.test(text) && /The team requires the second check\./.test(text), text);
        }
        // a factory whose crews start on Codex has no second check (TR-1853), moved here from Settings
        if (label === "codex") ck("sample: on Codex with it off, no Second check row", (await p.getByTestId("row-challenger").count()) === 0 && (await p.getByTestId("row-pace").count()) === 1);
        if (label === "codexon") ck("sample: on Codex and on, the row warns and keeps its switch to turn it off", /reviewer is the only check before the merge gate/.test(await p.getByTestId("row-challenger").innerText()) && (await p.getByTestId("toggle-challenger").getAttribute("aria-checked")) === "true");
        if (label === "codexteam") ck("sample: the team requires it on Codex: the row says so, with no switch", /^Second check\s+Your team requires a second check/.test((await p.getByTestId("row-challenger").innerText()).trim()) && (await p.getByTestId("toggle-challenger").count()) === 0, await p.getByTestId("row-challenger").innerText());
        if (label === "the team") {
          ck("sample: All crews is the team's ceiling, and with no autonomy set neither choice is picked",
             (await p.getByTestId("crew-autonomy-title").innerText()) === "The team's ceiling"
             && (await p.getByTestId("how-L3-review").getAttribute("aria-checked")) === "false"
             && (await p.getByTestId("how-L4-ship").getAttribute("aria-checked")) === "false", text);
          await p.getByTestId("how-L4-ship").click();
          await p.getByTestId("confirm-ship").waitFor();
          ck("sample: on the team's view the confirmation speaks of every crew",
             /Let every crew merge on its own\?/.test(await p.getByTestId("confirm-ship").innerText())
             && /Every crew without a setting of its own will merge a pull request .* without waiting for a person\./.test(await p.getByTestId("confirm-ship").innerText()),
             await p.getByTestId("confirm-ship").innerText());
          await p.getByRole("button", { name: "Keep approving" }).click();
        }
        if (label === "L3") {
          ck("sample: a release profile shows the Releases switch with its words",
             (await p.getByTestId("toggle-releases").count()) === 1 && /The crew may ship a finished milestone when you say so\./.test(text), text);
        }
        await checkWords(p, ck, `sample autonomy ${label}`);
        await shot(p, `crew-autonomy-${label.replace(/ /g, "-")}-1440.png`);
      }
      await c.close();
    }

    // 14. the Grants tab (TR-1860): its own read and the dropdown's; the reader's own added and revoked here;
    // All crews is the team's; ?tab=allowed opens it
    {
      const add = await api("/api/grants", { method: "POST", body: JSON.stringify({ words: "Builders may rebase <b>factory/*</b> branches", scope: "all" }) });
      ck("set up: a grant for every project", add.status === 201, String(add.status));
      const { ctx: c, page: p } = await newPage(1440);
      const calls = [];
      p.on("request", (r) => { const u = new URL(r.url()); if (/^\/api\/factory\/crew/.test(u.pathname)) calls.push(u.pathname); });
      const reads = expectOneCall(p, "/api/factory/crew/grants", ["/api/factory/crew/people"]);
      await p.goto(`${BASE}/crew?tab=grants`, { waitUntil: "load" });
      await p.getByTestId("crew-grants").waitFor();
      await reads(ck, "/crew?tab=grants");
      ck("the Grants tab reads no crew, session or rule", !calls.some((x) => !["/api/factory/crew/grants", "/api/factory/crew/people"].includes(x)), calls.join(", "));
      ck("Grants is the current tab, under the dropdown on Your crews, titled What you allowed",
         (await tabOf(p, "Grants").getAttribute("aria-current")) === "page"
         && /Your crews \(1\)/.test(await p.getByTestId("crew-person").innerText())
         && (await p.getByTestId("crew-grants-title").innerText()) === "What you allowed");
      const g = p.getByTestId("grant");
      ck("the grant shows its words in quotes, where it holds and when, markup as text",
         (await g.count()) === 1 && /“Builders may rebase <b>factory\/\*<\/b> branches”/.test(await g.innerText())
         && /For every project, given today/.test(await g.innerText()) && (await g.locator("b").count()) === 0, await g.innerText());
      await checkWords(p, ck, "live grants");
      await shot(p, "live-grants-1440.png");
      await p.getByTestId("grant-add").click();
      const gd = p.getByTestId("grant-dialog");
      await gd.locator("textarea").fill("Builders may delete merged factory branches");
      await gd.getByRole("button", { name: "Add grant" }).click();
      await gd.waitFor({ state: "hidden" });
      await p.waitForFunction(() => document.querySelectorAll("[data-testid=grant]").length === 2);
      ck("Add a grant adds one, newest first", /delete merged factory branches/.test(await g.first().innerText()));
      await g.first().getByTestId("grant-revoke").click();
      await p.getByTestId("grant-revoke-dialog").waitFor();
      await p.getByTestId("grant-revoke-yes").click();
      await p.waitForFunction(() => document.querySelectorAll("[data-testid=grant]").length === 1);
      const left = await (await api("/api/grants")).json();
      ck("Revoke ends it on the workspace", !left.grants.some((x) => /delete merged factory branches/.test(x.words)), JSON.stringify(left.grants.map((x) => x.words)));
      await p.getByTestId("crew-person").click();
      await p.getByRole("option", { name: "All crews (1)" }).click();
      await p.waitForURL(/\?tab=grants&person=all$/);
      await p.waitForFunction(() => document.querySelector("[data-testid=crew-grants-title]")?.textContent === "What the team allowed");
      ck("All crews keeps the tab and is the team's", true);
      await tabOf(p, "Crew").click();
      await p.getByTestId("crew-of-person").first().waitFor();
      ck("the Crew tab keeps the choice", new URL(p.url()).search === "?person=all", p.url());
      await p.goto(`${BASE}/crew?tab=allowed`, { waitUntil: "load" });
      await p.getByTestId("crew-grants").waitFor();
      ck("?tab=allowed opens the Grants tab", (await tabOf(p, "Grants").getAttribute("aria-current")) === "page");
      await c.close();
      const { ctx: c2, page: p2 } = await newPage(390);
      await p2.goto(`${BASE}/crew?tab=grants`, { waitUntil: "load" });
      await p2.getByTestId("crew-grants").waitFor();
      ck("390: the Grants tab does not scroll sideways", (await overflow(p2)) <= 0, `${await overflow(p2)}px`);
      await shot(p2, "live-grants-390.png");
      await c2.close();
    }

    // 14b. the Grants tab a page at a time: a failed Show more says so and Retry reads it; the pages read stay
    // through a poll
    {
      for (let i = 0; i < 59; i++) {
        await api("/api/grants", { method: "POST", body: JSON.stringify({ words: `Builders may run batch job ${i}`, scope: "all" }) });
      }
      const { ctx: c, page: p } = await newPage(1440);
      await p.goto(`${BASE}/crew?tab=grants`, { waitUntil: "load" });
      await p.getByTestId("crew-grants").waitFor();
      await settle(p);
      const g = p.getByTestId("grant");
      ck("a page of 50, with how many there are", (await g.count()) === 50 && /Showing the newest 50 of 60\./.test(await p.getByTestId("grants-more").innerText()),
         `${await g.count()} ${await p.getByTestId("grants-more").innerText()}`);
      await p.route(/\/api\/factory\/crew\/grants\?.*before=/, (r) => r.fulfill({ status: 500, body: "{}" }));
      await p.getByTestId("grants-show-more").click();
      await p.getByTestId("grants-more-failed").waitFor();
      ck("a Show more that fails says so, and keeps the page", /The next grants did not load\./.test(await p.getByTestId("grants-more-failed").innerText())
         && (await g.count()) === 50);
      await checkWords(p, ck, "grants show more failed");
      await p.unroute(/\/api\/factory\/crew\/grants\?.*before=/);
      await p.getByTestId("grants-more-failed").getByRole("button", { name: "Retry" }).click();
      await p.waitForFunction(() => document.querySelectorAll("[data-testid=grant]").length === 60);
      ck("Retry reads the next page, and the banner goes", (await p.getByTestId("grants-more-failed").count()) === 0
         && (await p.getByTestId("grants-more").count()) === 0);
      const polled = p.waitForRequest((r) => new URL(r.url()).pathname === "/api/factory/crew/grants");
      await p.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));   // the page reads again, as a poll does
      await polled;
      await settle(p);
      ck("a poll keeps the page read with Show more", (await g.count()) === 60, `${await g.count()}`);
      for (const w of ["Builders may run batch job 59", "Builders may run batch job 60"]) {
        await api("/api/grants", { method: "POST", body: JSON.stringify({ words: w, scope: "all" }) });
      }
      const polled2 = p.waitForRequest((r) => new URL(r.url()).pathname === "/api/factory/crew/grants");
      await p.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));   // a poll after 2 were added elsewhere
      await polled2;
      await p.waitForFunction(() => document.querySelectorAll("[data-testid=grant]").length === 62, null, { timeout: 10000 }).catch(() => undefined);
      ck("2 added elsewhere: a poll shows all 62, the 2 new first and none lost or twice",
         (await g.count()) === 62 && /batch job 60/.test(await g.first().innerText())
         && new Set(await g.allInnerTexts()).size === 62, `${await g.count()}`);
      await c.close();
      // a Show more pressed while a poll's re-read is still on its way: the later one has the list, and no
      // grant shows twice
      for (let i = 61; i < 111; i++) {
        await api("/api/grants", { method: "POST", body: JSON.stringify({ words: `Builders may run batch job ${i}`, scope: "all" }) });
      }
      const { ctx: c3, page: p3 } = await newPage(1440);
      await p3.goto(`${BASE}/crew?tab=grants`, { waitUntil: "load" });
      await p3.getByTestId("crew-grants").waitFor();
      await settle(p3);
      const g3 = p3.getByTestId("grant");
      await p3.getByTestId("grants-show-more").click();
      await p3.waitForFunction(() => document.querySelectorAll("[data-testid=grant]").length === 100);
      for (const w of ["Builders may run batch job 111", "Builders may run batch job 112"]) {
        await api("/api/grants", { method: "POST", body: JSON.stringify({ words: w, scope: "all" }) });
      }
      const slow = /\/api\/factory\/crew\/grants\?.*before=/;
      await p3.route(slow, async (r) => { await new Promise((res) => setTimeout(res, 1500)); await r.continue(); });
      const reread = p3.waitForRequest((r) => slow.test(r.url()));
      await p3.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));   // a poll: the first page moved on
      await reread;   // the re-read of the next page is on its way
      await p3.getByTestId("grants-show-more").click();   // and Show more is pressed before it answers
      await p3.waitForTimeout(4000);
      await settle(p3);
      const texts = await g3.allInnerTexts();
      ck("a Show more pressed during a re-read: no grant shows twice", texts.length > 0 && new Set(texts).size === texts.length,
         `${texts.length} shown, ${new Set(texts).size} different`);
      await p3.unroute(slow);
      await c3.close();
    }

    // 15. the Grants tab's samples: nothing allowed, long words, a second page, loading, failed
    {
      const { ctx: c, page: p } = await newPage(1440, true);
      for (const name of ["busy", "none", "long", "many", "load", "err"]) {
        await p.goto(`${BASE}/crew?sample=${name}&tab=grants`, { waitUntil: "load" });
        if (name === "load") {
          await p.getByTestId("crew-grants-loading").waitFor();
          ck("sample load: the tab shows it is loading", true);
          continue;
        }
        if (name === "err") {
          await p.getByText("The grants did not load.").waitFor();
          ck("sample err: the tab says it did not load, with Retry", (await p.getByRole("button", { name: "Retry" }).count()) >= 1);
          continue;
        }
        await p.getByTestId("crew-grants").waitFor();
        const g = p.getByTestId("grant");
        if (name === "busy") {
          const d79 = g.filter({ hasText: "D79 A" });
          ck("sample busy: a grant that only says D79 A shows the question it answers",
             /Answer to: Which branch should the next wave of pull requests target\?/.test(await d79.innerText()), await d79.innerText());
          ck("sample busy: a grant that waits says for whom", /In project-x, waiting for Kim/.test(await p.getByTestId("grants").innerText()));
          ck("sample busy: Revoke only where the reader may", (await p.getByTestId("grant-revoke").count()) === 4, `${await p.getByTestId("grant-revoke").count()}`);
        }
        if (name === "none") ck("sample none: nothing allowed yet", /Nothing allowed yet\. The crew asks when it needs something\./.test(await p.getByTestId("grants").innerText()));
        if (name === "long") ck("sample long: very long words wrap and markup stays text", (await overflow(p)) <= 0 && (await g.first().locator("b, img").count()) === 0);
        if (name === "many") {
          ck("sample many: the first page, and how many there are", (await g.count()) === 7 && /Showing the newest 7 of 12\./.test(await p.getByTestId("grants-more").innerText()));
          await p.getByTestId("grants-show-more").click();
          await p.waitForFunction(() => document.querySelectorAll("[data-testid=grant]").length === 12);
          ck("sample many: Show more reads the next page", (await p.getByTestId("grants-more").count()) === 0);
          await p.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));   // a poll: the first page read again
          await p.waitForTimeout(300);
          ck("sample many: a poll keeps the page read with Show more", (await g.count()) === 12, `${await g.count()}`);
        }
        await checkWords(p, ck, `sample grants ${name}`);
        await shot(p, `crew-grants-${name}-1440.png`);
      }
      await c.close();
    }

    // 16. the Standup tab (TR-1858): its own reads, the person dropdown hidden in its place, the morning status, and the standups sent,
    // newest first, 20 at a time, each text opened on click
    {
      const { ctx: c, page: p } = await newPage(1440);
      const calls = [];
      p.on("request", (r) => { const u = new URL(r.url()); if (/^\/api\//.test(u.pathname)) calls.push(u.pathname + u.search); });
      await p.goto(`${BASE}/crew?tab=standup`, { waitUntil: "load" });
      await p.getByTestId("morning-status").waitFor();
      await p.getByTestId("standup-send").first().waitFor();
      await settle(p);
      const crewCalls = calls.filter((x) => x.startsWith("/api/factory/crew"));
      ck("the Standup tab reads its own two routes and the person dropdown's, nothing else of the crew",
         JSON.stringify([...new Set(crewCalls)].sort()) === JSON.stringify(["/api/factory/crew/people", "/api/factory/crew/standup", "/api/factory/crew/standup/sends"]),
         crewCalls.join(", "));
      ck("Standup is the current tab, the last, with the person dropdown hidden in its place",
         (await tabOf(p, "Standup").getAttribute("aria-current")) === "page"
         && (await p.getByRole("navigation", { name: "Crew" }).getByRole("link").evaluateAll((a) => a.map((x) => x.textContent.trim()).pop())) === "Standup"
         && await p.getByTestId("crew-person-slot").evaluate((e) => getComputedStyle(e).visibility === "hidden"));
      ck("the morning status is there, as on Settings before: the switch, where to send it, the time, Save and Send one now",
         (await p.getByTestId("morning-toggle").count()) === 1 && (await p.getByTestId("morning-send-to").count()) === 1
         && (await p.getByTestId("morning-time").count()) === 1 && (await p.getByTestId("morning-save").count()) === 1
         && (await p.getByTestId("morning-send-now").count()) === 1);
      ck("Last sent comes from the newest standup sent", /^Not sent \w+ \d\d:\d\d\. The report could not be put together\.$/.test(await p.getByTestId("morning-last-result").innerText()),
         await p.getByTestId("morning-last-result").innerText());
      const rows = p.getByTestId("standup-send");
      ck("a page of 20, under Standups sent", (await rows.count()) === 20 && (await p.getByTestId("standup-sends-older").count()) === 1, `${await rows.count()}`);
      ck("newest first: the one that could not be put together, with no text to open",
         /The report could not be put together\./.test(await rows.nth(0).innerText()) && (await rows.nth(0).getByTestId("standup-send-toggle").count()) === 0
         && (await rows.nth(0).getAttribute("data-ok")) === "false", await rows.nth(0).innerText());
      const failed = rows.nth(1);
      ck("then the one sent now that failed on Slack: how, where and the error line",
         /^Send one now/.test(await failed.getByTestId("standup-send-how").innerText())
         && (await failed.getByTestId("standup-send-where").innerText()) === "Slack, channel C0E2E"
         && (await failed.getByTestId("standup-send-failed").innerText()) === "Slack failed: channel_not_found", await failed.innerText());
      ck("each says when, to the minute, in UTC", /^\d{4}-\d\d-\d\d \d\d:\d\dZ$/.test(await failed.getByTestId("standup-send-when").innerText()));
      await failed.getByTestId("standup-send-toggle").click();
      const body = failed.getByTestId("standup-send-text");
      ck("its text opens on click, markup in it as text", /1 thing is waiting on a person\./.test(await body.innerText())
         && /<b>not markup<\/b>/.test(await body.innerText()) && (await body.locator("b").count()) === 0, await body.innerText());
      const timer = rows.nth(2);
      await timer.getByTestId("standup-send-toggle").click();
      const md = timer.getByTestId("standup-send-text");
      ck("a standup's markdown reads as markdown: its heading, bold and list, no marks left",
         (await md.locator("h1").count()) === 1 && (await md.locator("strong").count()) === 1 && (await md.locator("li").count()) === 1
         && !/\*\*|^#/m.test(await md.innerText()), await md.innerText());
      ck("by the timer, and it reached Slack", (await timer.getByTestId("standup-send-how").innerText()) === "The morning timer"
         && (await timer.getAttribute("data-ok")) === "true");
      await checkWords(p, ck, "live standup");
      await shot(p, "live-standup-1440.png");
      calls.length = 0;
      await p.getByTestId("standup-sends-older").click();
      await p.waitForFunction(() => document.querySelectorAll("[data-testid=standup-send]").length === 24);
      ck("Show older reads the next page, by when it went, and is gone at the end",
         calls.filter((x) => x.startsWith("/api/factory/crew/standup/sends?before=")).length === 1
         && (await p.getByTestId("standup-sends-older").count()) === 0, calls.join(", "));
      const ids = await rows.evaluateAll((a) => a.map((x) => x.querySelector("[data-testid=standup-send-when]").textContent));
      ck("newest first, all the way down", JSON.stringify(ids) === JSON.stringify([...ids].sort().reverse()), ids.join(" | "));
      // the older pages stay through a poll and a return to the tab; a new standup starts the list again, and an
      // older page that answers after that is dropped (TR-1858 review)
      const isFirst = (r) => new URL(r.url()).pathname === "/api/factory/crew/standup/sends" && !new URL(r.url()).search;
      const poll = async () => {
        const got = p.waitForResponse(isFirst);
        await p.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
        await got;
        await p.waitForTimeout(250);
      };
      await poll();
      ck("a poll, or coming back to the tab, keeps the older pages", (await rows.count()) === 24
         && (await p.getByTestId("standup-sends-older").count()) === 0, `${await rows.count()}`);
      const addSend = (id, hoursAgo) => execFileSync(python, ["-c", `
import sys, os
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.getcwd())
from tares.store import Store
s = Store(sys.argv[1])
s.add_standup_send({"id": sys.argv[2], "sent_at": datetime.now(timezone.utc) - timedelta(hours=float(sys.argv[3])), "trigger": "timer",
                    "slack_channel": "C0E2E", "text": "Nothing is waiting on anyone."})
s.close()
`, home, id, String(hoursAgo)], { cwd: REPO, encoding: "utf8" });
      addSend("e2e-standup-new", 1);
      await poll();
      ck("a new standup starts the list again on its first page", (await rows.count()) === 20
         && (await p.getByTestId("standup-sends-older").count()) === 1, `${await rows.count()}`);
      let held;
      await p.route("**/api/factory/crew/standup/sends?before=*", (r) => { held = r; });
      await p.getByTestId("standup-sends-older").click();
      for (let i = 0; i < 50 && !held; i++) await p.waitForTimeout(50);
      addSend("e2e-standup-newer", 0.5);
      await poll();
      await held.continue();
      await p.waitForTimeout(500);
      await p.unroute("**/api/factory/crew/standup/sends?before=*");
      ck("an older page that answers after the list started again is dropped", (await rows.count()) === 20
         && /^\d{4}/.test(await rows.first().getByTestId("standup-send-when").innerText())
         && (await p.getByTestId("standup-sends-older").count()) === 1 && !(await p.getByTestId("standup-sends-older").isDisabled()),
         `${await rows.count()}`);
      await c.close();
      const { ctx: c2, page: p2 } = await newPage(390);
      await p2.goto(`${BASE}/crew?tab=standup`, { waitUntil: "load" });
      await p2.getByTestId("standup-send").first().waitFor();
      await p2.getByTestId("standup-send-toggle").first().click();
      await settle(p2);
      ck("390: the Standup tab does not scroll sideways", (await overflow(p2)) <= 0, `${await overflow(p2)}px`);
      await shot(p2, "live-standup-390.png");
      await c2.close();
    }

    // 16b. whoami does not answer: the page says the Standup tab is hidden and offers Retry, which brings it back
    {
      const { ctx: c, page: p } = await newPage(1440);
      await p.route("**/api/whoami", (r) => r.fulfill({ status: 503, body: "{}" }));
      await p.goto(`${BASE}/crew?tab=standup`, { waitUntil: "load" });
      await p.getByTestId("crew-who-failed").waitFor();
      ck("whoami fails: the page says the Standup tab is not shown, and why",
         /^The Standup tab is not shown\. The workspace did not say whether this key may change settings\. Try again in a moment\./.test((await p.getByTestId("crew-who-failed").innerText()).trim())
         && (await p.getByTestId("crew-tab-standup").count()) === 0 && (await p.getByTestId("morning-status").count()) === 0,
         await p.getByTestId("crew-who-failed").innerText());
      await checkWords(p, ck, "whoami failed");
      await p.unroute("**/api/whoami");
      await p.getByTestId("crew-who-failed").getByRole("button", { name: "Retry" }).click();
      await p.getByTestId("crew-tab-standup").waitFor();
      ck("Retry asks again: the Standup tab comes back and the banner goes",
         (await p.getByTestId("crew-who-failed").count()) === 0, "");
      await c.close();
    }

    // 17. the Standup tab's samples: on with sends, off with none, a second page, long words, loading, failed
    {
      const { ctx: c, page: p } = await newPage(1440, true);
      for (const name of ["busy", "none", "many", "long", "load", "err"]) {
        const writes = [];
        p.removeAllListeners("request");
        p.on("request", (r) => { if (r.method() !== "GET" && new URL(r.url()).pathname.startsWith("/api/")) writes.push(r.url()); });
        await p.goto(`${BASE}/crew?sample=${name}&tab=standup`, { waitUntil: "load" });
        if (name === "load") {
          await p.getByTestId("standup-loading").waitFor();
          ck("sample load: the tab shows it is loading", (await p.getByTestId("standup-sends-loading").count()) === 1);
          continue;
        }
        if (name === "err") {
          await p.getByText("The morning status did not load.").waitFor();
          ck("sample err: the tab says what did not load, with Retry", /The standups sent did not load\./.test(await p.getByTestId("crew-standup-tab").innerText())
             && (await p.getByRole("button", { name: "Retry" }).count()) === 2);
          continue;
        }
        await p.getByTestId("morning-status").waitFor();
        await settle(p);
        const rows = p.getByTestId("standup-send");
        if (name === "busy") ck("sample busy: four sends, one failed on Slack, one not put together", (await rows.count()) === 4
           && (await p.getByTestId("standup-send-failed").count()) === 2);
        if (name === "none") ck("sample none: off, and no standup has gone out", /Off\. Nothing is sent\./.test(await p.getByTestId("morning-summary").innerText())
           && /No standup has gone out yet\./.test(await p.getByTestId("standup-sends").innerText()));
        if (name === "many") {
          await p.getByTestId("standup-sends-older").click();
          await p.waitForFunction(() => document.querySelectorAll("[data-testid=standup-send]").length === 7);
          ck("sample many: Show older reads the next page, and is gone at the end", (await p.getByTestId("standup-sends-older").count()) === 0);
        }
        if (name === "long") {
          await rows.first().getByTestId("standup-send-toggle").click();
          ck("sample long: long words wrap and markup stays text", (await overflow(p)) <= 0 && (await rows.first().locator("b, img").count()) === 0);
        }
        ck(`sample ${name}: a sample writes nothing`, writes.length === 0, writes.join(", "));
        await checkWords(p, ck, `sample standup ${name}`);
        await shot(p, `crew-standup-${name}-1440.png`);
      }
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
