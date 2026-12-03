/*
 * Browser e2e for TR-734 and TR-1245: the factory project's pages (/projects/:id and its sub-pages).
 *
 * The project sidebar lists Overview, Tickets, Pull requests, Milestones, Crew questions, Docs
 * and memory, People and access and Settings, each with its own address and count. Overview, from one
 * read of the cell (GET /api/factory/projects/{id}): where it stands (Spec, Build, Review, Done), what
 * waits for you on it, three cards (pull requests, milestones, decisions), the few tickets moving now
 * (at most 3, with a link to all of them). Milestones has a compact row per milestone with its counts,
 * Calls the calls the crew made (Keep or Overturn), Decisions your decisions, Settings the icon, the
 * plan, the repos and Delete; no page offers the command for a builder's session (TR-1837). A button
 * that opens another page uses the address the cell sends. Close is on Settings and asks first; it closes
 * the project whatever its tickets say, and nothing on the page asks to close it (TR-1832).
 * Its monthly budget (TR-1684) is set, changed and cleared on Settings; the Overview says this month's
 * spend against it, with a warning from 80% and the error tone from 100%, as Home does with a link to
 * the project; a wrong amount and the cell's refusal show under the field.
 * An old ticket or doc link, a project that is not a factory project and an address with no project
 * show today's project page. Every state shows only words from words.json and none scrolls
 * sideways at 390 px.
 *
 * Seeds a scratch factory cell (tests/seed-factory-project.py, invented names), then runs the real
 * daemon on it, serving the built console. The sample states (?sample=<name>, with the sample flag in
 * localStorage) need no data.
 * Run:  npm run build && node tests/factory-project.e2e.cjs     (from ui/, tares installed in ../.venv)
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
const { checkPaper } = require("./paper.cjs");
const esbuild = require(path.join(UI_DIR, "node_modules", "esbuild"));

const PORT = Number(process.env.TARES_E2E_PORT || 8330);
const BASE = `http://127.0.0.1:${PORT}`;
const SHOTS = process.env.SHOTS_DIR;
const SAMPLES = ["building", "spec", "ready", "dialog", "fail", "finished", "empty", "long", "many", "team", "load", "err"];
const SERVER_WORDS = "Two tickets are still open, so the project cannot close yet.";
const THEME_MS = 600;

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
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "tares-factory-project-e2e-"));
  const dist = process.env.TARES_UI_DIST || path.join(UI_DIR, "dist");
  const ids = JSON.parse(execFileSync(python, [path.join(__dirname, "seed-factory-project.py"), home],
    { cwd: REPO, encoding: "utf8", env: { ...process.env, PYTHONPATH: REPO } }).trim().split("\n").pop());
  ck("seeded the projects", !!ids["project-y"] && !!ids["project-z"] && !!ids["project-d"]);

  // a clean environment: only what the daemon is told
  const env = { HOME: process.env.HOME, PATH: process.env.PATH, PYTHONPATH: REPO, TARES_EDITION: "factory", TARES_HOME: home,
                TARES_PORT: String(PORT), TARES_MCP_PORT: String(PORT + 1), TARES_UI_DIST: dist, TARES_OTLP_GRPC_PORT: "off" };
  const daemon = spawn(tares, ["up", "--port", String(PORT), "--data-dir", home], { cwd: REPO, stdio: "ignore", env });
  let browser;
  try {
    ck("daemon up", await waitFor(`${BASE}/health`));
    browser = await chromium.launch(process.env.TARES_E2E_CHROME ? { executablePath: process.env.TARES_E2E_CHROME } : {});
    const newPage = async (width, sampleFlag = false) => {
      const ctx = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 900 } });
      await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: BASE }).catch(() => {});
      if (sampleFlag) await ctx.addInitScript(() => { try { localStorage.setItem("taresSamples", "1"); } catch (e) { /* none */ } });
      return { ctx, page: await ctx.newPage() };
    };
    const shot = async (page, n) => { if (SHOTS) await page.screenshot({ path: path.join(SHOTS, n), fullPage: true }); };
    const overflow = (page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    const settle = async (page) => { await page.waitForLoadState("networkidle"); await page.waitForTimeout(THEME_MS); };
    const txt = async (loc) => (await loc.innerText()).replace(/\s+/g, " ").trim();
    const raw = async (loc) => (await loc.textContent()).replace(/\s+/g, " ").trim();   // before the stylesheet's capitals
    // the project's pages (TR-1245): the address after /projects/<id>, and what each one shows when it is there
    const ROOT = { "": "factory-project", tickets: "project-tickets-page", github: "github-page", milestones: "milestones", decisions: "decisions-page",
                   calls: "calls-page", docs: "project-docs-page", people: "people-page", settings: "settings-page" };
    const open = async (page, id, hash = "", sub = "") => {
      await page.goto(`${BASE}/projects/${id}${sub ? `/${sub}` : ""}${hash}`, { waitUntil: "load" });
      await page.getByTestId(ROOT[sub]).waitFor();
    };

    const expectIcon = async (p, emoji, words = "the icon shows") => {
      ck(words, (await p.getByTestId("project-icon").innerText()).trim() === emoji);
    };

    // ── 0. an open project page asks for its answer again every 30 seconds (TR-1841) ─────────────
    const y = ids["project-y"];
    {
      const { ctx: c0, page: p0 } = await newPage(1440);
      await p0.clock.install();
      let reads = 0;
      p0.on("request", (r) => { if (new URL(r.url()).pathname === `/api/factory/projects/${y}`) reads += 1; });
      await open(p0, y);
      await p0.waitForLoadState("networkidle");
      const first = reads;
      const goal = (await p0.getByTestId("project-goal").innerText()).trim();
      const put = (g) => p0.request.put(`${BASE}/api/projects/${y}`, { data: { goal: g } });
      ck("the goal can be changed on the workspace for the check", (await put("A goal changed on the workspace.")).ok());
      await p0.clock.runFor(29_000);
      await p0.waitForTimeout(300);
      const at29 = reads;
      const still = (await p0.getByTestId("project-goal").innerText()).trim();
      await p0.clock.runFor(1_500);
      await p0.getByText("A goal changed on the workspace.").waitFor({ timeout: 5000 }).catch(() => {});
      ck("no second read before 30 seconds, one at 30 seconds, and the change shows then",
         first === 1 && at29 === 1 && reads === 2 && still === goal
         && (await p0.getByTestId("project-goal").innerText()).trim() === "A goal changed on the workspace.",
         JSON.stringify({ first, at29, reads, still }));
      ck("the goal is put back", (await put(goal)).ok());
      await c0.close();
    }

    // ── 1. project-y at 1440: the rich page ─────────────────────────────────────────────────────
    const { ctx, page } = await newPage(1440);
    const T = (id) => page.getByTestId(id);
    const one = expectOneCall(page, `/api/factory/projects/${y}`);
    await open(page, y);
    await one(ck, "project-y");
    ck("the project sidebar names the project", (await T("project-name").innerText()).trim() === "project-y");
    ck("the page's heading is Overview", (await txt(T("page-title"))) === "Overview");
    ck("an open project has no state tag (TR-1831)", (await T("project-chip").count()) === 0);
    ck("the goal is shown", (await txt(T("project-goal"))).startsWith("Publish 1,000 answers"));
    // the project's pages hide the main menu, as Settings does; Back is the way out (Projects on a fresh load)
    ck("the main menu is hidden and Back leads to Projects", (await page.getByTestId("edition-menu").count()) === 0
       && (await T("project-back").getAttribute("href")) === "/projects" && (await txt(T("project-back"))) === "Back");
    ck("no Close button on Overview: closing is on Settings (TR-1832)", (await T("project-close").count()) === 0);
    const steps = T("project-steps").locator("li");
    ck("four stages, Build is the current one, Spec is done",
       (await steps.count()) === 4 && (await steps.nth(1).getAttribute("aria-current")) === "step" &&
       (await txt(steps.nth(0))).startsWith("✓") && (await txt(steps.nth(2))).startsWith("3"), await txt(T("project-steps")));
    // TR-1245: every part of the project is a page of its own, one click away in the project sidebar
    const navPages = await T("project-pages").locator("a").evaluateAll((as) => as.map((a) => [a.textContent.replace(/\d+$/, "").trim(), a.getAttribute("href")]));
    ck("the project sidebar lists every page, each with its own address", JSON.stringify(navPages) === JSON.stringify([
      ["Overview", `/projects/${y}`], ["Tickets", `/projects/${y}/tickets`], ["Pull requests", `/projects/${y}/github`], ["Milestones", `/projects/${y}/milestones`],
      ["Crew questions", `/projects/${y}/calls`], ["Docs and memory", `/projects/${y}/docs`], ["People and access", `/projects/${y}/people`], ["Settings", `/projects/${y}/settings`]]), JSON.stringify(navPages));
    const navCount = async (k) => ((await T(`project-page-${k}`).getByTestId("project-page-count").count()) ? txt(T(`project-page-${k}`).getByTestId("project-page-count")) : "");
    ck("each item counts what is on its page; Overview counts what waits for you",
       (await navCount("overview")) === "4" && (await navCount("tickets")) === "11" && (await navCount("milestones")) === "3" && (await navCount("prs")) === "5"
       && (await navCount("decisions")) === "7" && (await navCount("settings")) === "", [await navCount("overview"), await navCount("tickets"), await navCount("prs"), await navCount("decisions")].join());
    ck("Overview is the page in view", (await T("project-page-overview").getAttribute("aria-current")) === "page" && (await T("project-page-tickets").getAttribute("aria-current")) === null);
    ck("a project without a tracker has no tracker link", (await T("tracker-link").count()) === 0);
    ck("there is no filter anywhere on the page", (await page.locator("select, [role=combobox], [role=listbox]").count()) === 0);

    // waiting: four things, three shown, the rest behind a button
    ck("Waiting for you counts four things", (await txt(T("waiting-count"))) === "4 things");
    // TR-1021: what holds the crew up (the permission and the PR) comes first under its own head,
    // and is never behind a button; the rest follows
    ck("what holds the crew up comes first, under its own head", (await T("waiting-now").count()) === 1
       && (await T("waiting-row").first().getAttribute("data-kind")) !== "milestone_to_check", await T("waiting-row").first().getAttribute("data-kind"));
    ck("all four show: nothing that waits is behind a button here", (await T("waiting-row").count()) === 4 && (await T("waiting-more").count()) === 0,
       String(await T("waiting-row").count()));
    ck("the PR's Merge is done on Home, so the note about arrows shows",
       (await txt(T("waiting"))).includes("Buttons with an arrow"), await txt(T("waiting")));
    const row = (kind) => T("waiting-row").and(page.locator(`[data-kind=${kind}]`));
    ck("a question: Answer opens the desk of this project", (await row("question").getByRole("link", { name: "Answer" }).getAttribute("href")) === `/projects/${y}#desk-D1`);
    ck("a permission: Answer opens the request, and the command is code",
       (await row("permission").getByRole("link", { name: "Answer" }).getAttribute("href")) === `/projects/${y}#desk-D2`
       && (await row("permission").locator("code[data-words-exempt]").innerText()) === "gh pr merge 13 --squash");
    ck("a permission: Allow is done here, a button with no arrow (TR-1074)", (await row("permission").getByTestId("waiting-allow").count()) === 1
       && !(await txt(row("permission").getByTestId("waiting-allow"))).includes("↗"));
    const batch = T("waiting-row").filter({ hasText: "2 crew answers to confirm" });
    ck("the crew's answers, as their desk question: Change some opens the project's calls page (TR-1832)",
       (await batch.getByRole("link", { name: "Change some" }).getAttribute("href")) === `/projects/${y}/calls`);
    ck("the crew's answers: each call on its own line", (await batch.getByTestId("detail-lines").locator("li").count()) === 2);
    ck("Keep both is done here: a button, no arrow, no trip to Home",
       (await batch.getByTestId("waiting-keep").count()) === 1 && !(await txt(batch.getByTestId("waiting-keep"))).includes("↗"));
    ck("the merge the queue asks for is one row with the PR, not a question of its own",
       !(await txt(T("waiting"))).includes("Merge PR #13"), await txt(T("waiting")));
    await checkWords(page, ck, "project-y waiting, three shown");

    ck("1 PR to review: Review opens the reviews of this project",
       (await row("prs_to_review").getByRole("link", { name: "Review" }).getAttribute("href")) === `/reviews?project=${y}`);

    // moving now: at most three on Overview, a link to all
    ck("three tickets are moving here, never more", (await T("moving-row").count()) === 3, String(await T("moving-row").count()));
    ck("the caption is the count line: merged, then queued apart from stuck", (await txt(T("moving-caption"))) === "2 merged, 1 queued, 1 stuck of 11", await txt(T("moving-caption")));
    ck("the rest is counted, with a link to all tickets",
       (await txt(T("moving-more"))).startsWith("5 more tickets are moving.") && (await T("all-tickets-more").getAttribute("href")) === `/projects/${y}/tickets`
       && (await txt(T("all-tickets-more"))) === "All 11 tickets ›", await txt(T("moving-more")));
    ck("the header of the section links to all tickets too", (await T("all-tickets-moving").getAttribute("href")) === `/projects/${y}/tickets`);
    const t5 = T("moving-row").and(page.locator("[data-ref=T5]"));
    ck("a ticket row opens the ticket, in words", (await t5.getAttribute("href")) === `/projects/${y}/tickets/T5`
       && (await txt(t5)).includes("Changes asked") && (await txt(t5)).includes("Builder for M2") && (await txt(t5)).includes("open, checks failing"), await txt(t5));
    ck("the next ticket is a row of its own: the first ready one, not one Moving now lists",
       (await txt(T("next-up"))).startsWith("T10") && (await T("moving-row").and(page.locator("[data-ref=T10]")).count()) === 0, await txt(T("next-up")));
    ck("and it opens that ticket", (await T("next-up").getAttribute("href")) === `/projects/${y}/tickets/T10`, await T("next-up").getAttribute("href"));

    // three cards open the pull requests, the milestones and the decisions
    const card = async (k) => [await txt(T(`summary-${k}`).getByTestId("summary-big")), await txt(T(`summary-${k}`).getByTestId("summary-line")), await T(`summary-${k}`).getAttribute("href")];
    ck("the pull requests card: how many are open, the newest one, and it opens Pull requests",
       JSON.stringify(await card("prs")) === JSON.stringify(["3 open", "#15 Add the search box, Checks failing", `/projects/${y}/github`]), JSON.stringify(await card("prs")));
    ck("the milestones card: the milestone under way, and it opens Milestones",
       JSON.stringify(await card("milestones")) === JSON.stringify(["2 merged of 3", "M1: The first articles", `/projects/${y}/milestones`]), JSON.stringify(await card("milestones")));
    ck("the decisions card: the calls to confirm come first, and it opens them",
       JSON.stringify(await card("decisions")) === JSON.stringify(["2 to confirm", "Which date format?", `/projects/${y}/calls`]), JSON.stringify(await card("decisions")));
    ck("Overview has no milestone rows, decisions, docs or people", (await T("milestone-row").count()) === 0 && (await T("decision-row").count()) === 0
       && (await T("doc-row").count()) === 0 && (await T("project-people").count()) === 0 && (await T("delete-project").count()) === 0);
    const paperY = await checkPaper(page, ck, "project-y");
    ck("project-y: the paper check saw its sections", paperY.heads.length >= 2, String(paperY.heads.length));
    await shot(page, "live-building-1440.png");

    // milestones: their own page, compact, with counts and a link, no tickets listed
    {
      const asked = [];
      const seen = (r) => { const u = new URL(r.url()).pathname; if (u.startsWith("/api/")) asked.push(u); };
      page.on("request", seen);
      await T("project-page-milestones").click();
      await T("milestones").waitFor();
      page.off("request", seen);
      ck("Milestones reads its own milestones, checks and states (TR-1839)", asked.includes(`/api/factory/projects/${y}/milestones`), JSON.stringify(asked));
      const ov = await (await page.request.get(`${BASE}/api/factory/projects/${y}`)).json();
      const own = (await (await page.request.get(`${BASE}/api/factory/projects/${y}/milestones`)).json()).milestones;
      const now = own.find((m) => !m.done) ?? own[own.length - 1];
      ck("the Overview's answer has the current milestone and the total only, matching the tab's read",
         !("milestones" in ov) && ov.milestones_total === own.length && ov.milestones_now.id === now.id
         && ov.milestones_now.counts.label === now.counts.label, JSON.stringify(ov.milestones_now));
    }
    ck("Milestones opens at its own address, in the project's frame", new URL(page.url()).pathname === `/projects/${y}/milestones`
       && (await T("project-page-milestones").getAttribute("aria-current")) === "page" && (await txt(T("page-title"))) === "Milestones", page.url());
    const mrows = T("milestone-row");
    ck("three milestones, in order", (await mrows.count()) === 3 && (await txt(mrows.nth(0))).startsWith("M1: The first articles"));
    ck("a milestone has no ticket list", (await T("milestones").locator("[data-testid=moving-row], [data-ref]").count()) === 0
       && (await T("milestones").locator("a[href*='/tickets/']").count()) === 0);
    const count0 = mrows.nth(0).getByTestId("milestone-count");
    ck("its count links to its tickets, on the project's Tickets page", (await txt(count0)) === "2 merged of 3" && /^\/projects\/uc_projecty\/tickets\?milestone=ms_/.test(await count0.getAttribute("href")), await count0.getAttribute("href"));
    ck("the other milestones count too", (await txt(mrows.nth(1).getByTestId("milestone-count"))) === "0 merged of 5",
       await txt(mrows.nth(1).getByTestId("milestone-count")));
    const checks = mrows.nth(0).getByTestId("milestone-checks");
    ck("the checks are folded away, with their number", (await txt(checks)).includes("2 checks to pass") && !(await checks.evaluate((e) => e.open)));
    await checks.locator("summary").click();
    ck("opened, each check says what should show", (await txt(checks)).includes("Should show: Ten articles are listed"));
    ck("a milestone with open tickets is not marked Done", !/\bDone\b/.test(await txt(mrows.nth(0))), await txt(mrows.nth(0)));
    await checkWords(page, ck, "project-y milestones page");

    // calls: the Answered by the crew tab of Crew questions; keep removes, change needs words
    {
      const asked = [];
      const seen = (r) => { const u = new URL(r.url()).pathname; if (u.startsWith("/api/")) asked.push(u); };
      page.on("request", seen);
      await open(page, y, "", "calls");
      page.off("request", seen);
      ck("Crew questions reads its own decisions and crew answers (TR-1844)", asked.includes(`/api/factory/projects/${y}/calls`), JSON.stringify(asked));
      const ov = await (await page.request.get(`${BASE}/api/factory/projects/${y}`)).json();
      const own = await (await page.request.get(`${BASE}/api/factory/projects/${y}/calls`)).json();
      ck("the Overview's answer has the counts and the first open question only, matching the tab's read",
         !("decisions" in ov) && !("calls" in ov) && !("calls_past" in ov) && ov.calls_open === own.calls.length
         && ov.calls_first === own.calls[0].question && ov.decisions_total === own.decisions.length
         && ov.decisions_first === own.decisions[0].answer, JSON.stringify([ov.calls_open, ov.calls_first, ov.decisions_total]));
      const span = T("project-page-decisions").getByTestId("project-page-count");
      ck("the sidebar counts the decisions and the open crew answers, as before",
         Number(await span.innerText()) === own.decisions.length + own.calls.length, await span.innerText());
    }
    await checkPaper(page, ck, "calls page");
    await shot(page, "calls-1440.png");
    ck("Answered by the crew is the first tab of Crew questions", JSON.stringify(await T("decision-tabs").locator("a").evaluateAll((as) => as.map((a) => a.dataset.testid))) === JSON.stringify(["tab-calls", "tab-decisions"]));
    ck("Answered by the crew is a tab of Crew questions, with its own address, To confirm first",
       (await T("tab-calls").getAttribute("aria-current")) === "page" && (await T("tab-decisions").getAttribute("href")) === `/projects/${y}/decisions`
       && (await T("project-page-decisions").getAttribute("aria-current")) === "page" && (await T("calls-open").count()) === 1);
    const calls = page.getByTestId("call-row");
    ck("two calls, each with Keep and Change", (await calls.count()) === 2 && (await calls.nth(0).getByTestId("call-keep").count()) === 1
       && (await calls.nth(0).getByTestId("call-overturn").count()) === 1);
    ck("a call shows its question, choice, why and who made it",
       (await txt(calls.nth(0))).includes("Which date format?") && (await txt(calls.nth(0))).includes("ISO dates") && (await txt(calls.nth(0))).includes("It sorts as text.")
       && (await txt(calls.nth(0))).includes("By the builder, 2 days ago. Touches T3."), await txt(calls.nth(0)));
    const posts = [];
    page.on("request", (req) => { if (req.method() === "POST") posts.push({ url: new URL(req.url()).pathname, body: req.postData() }); });
    await calls.nth(0).getByTestId("call-overturn").click();
    ck("Change asks for words, and Send waits for them", (await txt(calls.nth(0).getByTestId("call-overturn-box"))).includes("Say what you want instead. The crew reads your words.")
       && (await calls.nth(0).getByTestId("call-send").isDisabled()));
    await checkWords(page, ck, "project-y overturn open");
    await shot(page, "live-overturn-1440.png");
    await calls.nth(0).getByTestId("call-words").fill("Use local dates");
    await page.route(`**/api/projects/${y}/assumptions/A1/state`, (r) => r.fulfill({ status: 200, contentType: "application/json", body: "{}" }));
    await calls.nth(0).getByTestId("call-send").click();
    await page.waitForFunction(() => document.querySelectorAll("[data-testid=call-row]").length === 1);
    const sentCall = posts.filter((p) => p.url === `/api/projects/${y}/assumptions/A1/state`);
    ck("Send posts the words and the call goes", sentCall.length === 1 && JSON.stringify(JSON.parse(sentCall[0].body)) === JSON.stringify({ state: "overturned", words: "Use local dates" }), JSON.stringify(sentCall));
    await page.unroute(`**/api/projects/${y}/assumptions/A1/state`);
    await page.route(`**/api/projects/${y}/assumptions/A2/state`, (r) => r.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: "That call was decided already." }) }));
    await calls.nth(0).getByTestId("call-keep").click();
    await calls.nth(0).getByTestId("call-error").waitFor();
    ck("a refused Keep shows the cell's sentence and keeps the call", (await txt(calls.nth(0).getByTestId("call-error"))) === "That call was decided already." && (await calls.count()) === 1);
    await page.unroute(`**/api/projects/${y}/assumptions/A2/state`);
    await page.route(`**/api/projects/${y}/assumptions/A2/state`, (r) => r.fulfill({ status: 200, contentType: "application/json", body: "{}" }));
    await calls.nth(0).getByTestId("call-keep").click();
    await page.getByTestId("calls-empty").waitFor();
    const kept = posts.filter((p) => p.url === `/api/projects/${y}/assumptions/A2/state`);
    ck("Keep posts kept, and with the last call gone the section says so",
       JSON.parse(kept[kept.length - 1].body).state === "kept" && (await txt(T("calls-empty"))) === "Nothing to confirm. When the crew decides something without you, it shows here.");
    await page.unroute(`**/api/projects/${y}/assumptions/A2/state`);

    // decisions, docs
    await T("tab-decisions").click();
    await T("decisions-page").waitFor();
    ck("decisions: all five, newest first", (await T("decision-row").count()) === 5
       && (await txt(T("decision-row").nth(1))).includes("The light one"), await txt(T("decision-row").nth(1)));
    ck("a reply by letter reads as the option chosen, with the person's words under it (TR-1018)",
       (await txt(T("decision-row").first().getByTestId("decision-answer"))) === "merge main into teams"
       && (await txt(T("decision-row").first().getByTestId("decision-said"))) === "You said: D85 A", await txt(T("decision-row").first()));
    ck("words equal to the answer are not repeated", (await T("decision-row").nth(1).getByTestId("decision-said").count()) === 0);
    ck("the Answered by you tab says they are your answers, newest first", /What you told the crew when it asked, newest first\./.test(await txt(T("decisions-page"))));
    await checkWords(page, ck, "project-y decisions page");
    await checkPaper(page, ck, "decisions page");
    await shot(page, "decisions-1440.png");
    await T("project-page-docs").click();
    await page.getByTestId("project-docs-page").waitFor();
    ck("Docs and memory opens the project's docs at their own address", new URL(page.url()).pathname === `/projects/${y}/docs`
       && (await txt(T("page-title"))) === "Docs and memory", page.url());
    await page.getByTestId("doc-pane").waitFor();
    ck("the docs page opens the spec first, with the project's documents in groups",
       (await txt(T("doc-title"))).startsWith("Spec:") && (await txt(T("project-doc-picker-button"))).includes("Spec"), await txt(T("doc-title")));
    ck("the documents are in a picker above the document, not a list beside it", (await T("project-doc-list").count()) === 0
       && (await T("project-doc-picker-panel").count()) === 0);
    await T("project-doc-picker-button").click();
    await T("project-doc-search").waitFor();
    ck("the picker opens on a search box, focused, over the documents in their groups",
       await T("project-doc-search").evaluate((e) => e === document.activeElement) && (await T("project-doc-group").first().getAttribute("data-group")) === "project"
       && (await T("project-doc-link").count()) >= 4);
    await checkWords(page, ck, "project-y docs picker open");
    await T("project-doc-search").fill("plan");
    ck("typing narrows it to what matches", (await T("project-doc-link").allInnerTexts()).every((t) => /plan/i.test(t)) && (await T("project-doc-link").count()) >= 1,
       JSON.stringify(await T("project-doc-link").allInnerTexts()));
    await T("project-doc-search").fill("zzzzzz");
    ck("nothing matches says so", (await txt(T("project-doc-none"))) === "No document matches.");
    await T("project-doc-search").fill("plan");
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => /^Plan/.test(document.querySelector("[data-testid=doc-title]")?.textContent || ""));
    ck("Enter opens the first match, at its own address, and the picker closes", /[?&]doc=/.test(page.url()) && (await T("project-doc-picker-panel").count()) === 0
       && (await txt(T("project-doc-picker-button"))).includes("Plan"), page.url());
    await T("project-doc-picker-button").click();
    await page.keyboard.press("Escape");
    ck("Escape closes it and gives focus back to the button", (await T("project-doc-picker-panel").count()) === 0
       && await T("project-doc-picker-button").evaluate((e) => e === document.activeElement));
    await checkWords(page, ck, "project-y docs page");
    await open(page, y);
    ck("no Work on it yourself in the sidebar, though builders work on the project (TR-1837)",
       (await T("project-nav").getByTestId("terminal-open").count()) === 0 && !(await txt(T("project-nav"))).includes("Work on it yourself"));

    // the other pages: each is one click from the sidebar, has its own address and keeps the frame
    for (const [k, sub, words] of [["tickets", "tickets", "Tickets"], ["prs", "github", "Pull requests"], ["people", "people", "People and access"], ["settings", "settings", "Settings"]]) {
      await T(`project-page-${k}`).click();
      await T(ROOT[sub]).waitFor();
      await settle(page);
      ck(`${words}: its own address, its heading, the sidebar marks it`, new URL(page.url()).pathname === `/projects/${y}/${sub}`
         && (await txt(T("page-title"))) === words && (await T(`project-page-${k}`).getAttribute("aria-current")) === "page", page.url());
      ck(`${words}: no sideways scroll`, (await overflow(page)) <= 0, String(await overflow(page)));
      await checkWords(page, ck, `project-y ${words}`);
      await shot(page, `live-${sub}-1440.png`);
    }
    await open(page, y, "", "tickets");
    await T("tickets-count").waitFor();
    // the open tickets first (TR-1850): 9 of its 11, the two merged ones under State
    ck("Tickets is kept to this project: no Project filter, its open tickets",
       (await T("f-project").count()) === 0 && (await T("f-milestone").isDisabled()) === false && /^9 open tickets/.test(await txt(T("tickets-count"))), await txt(T("tickets-count")));
    await open(page, y, "", "settings");
    ck("Settings: Read the plan opens the project's docs", (await T("read-plan").getAttribute("href")) === `/projects/${y}/docs`);
    ck("Settings: the tickets live in Tares, and the repo handed over is named",
       (await txt(T("settings-tickets"))).includes("The tickets live in Tares.") && JSON.stringify(await T("repo-name").allInnerTexts()) === JSON.stringify(["example-org/docs-site"]));
    ck("Settings: a project the crew works on cannot be kept for later", (await T("later-not-now").count()) === 1 && (await T("project-later").count()) === 0);
    ck("Settings ends with Delete", (await T("delete-project").count()) === 1);
    {
      const asked = [];
      const seen = (r) => { const u = new URL(r.url()).pathname; if (u.startsWith("/api/")) asked.push(u); };
      page.on("request", seen);
      await open(page, y, "", "people");
      await T("project-people").waitFor();
      await T("project-secrets").waitFor();
      page.off("request", seen);
      ck("People and access: the people and the secrets, side by side", (await T("project-people").count()) === 1 && (await T("project-secrets").count()) === 1);
      ck("People and access reads its own people and secrets (TR-1843)",
         asked.includes(`/api/factory/projects/${y}/people`) && asked.includes(`/api/projects/${y}/secrets`), JSON.stringify(asked));
      const ov = await (await page.request.get(`${BASE}/api/factory/projects/${y}`)).json();
      const pe = (await (await page.request.get(`${BASE}/api/factory/projects/${y}/people`)).json()).people;
      const listed = (pe.lead ? 1 : 0) + pe.members.length;   // the page lists the ticket holders too
      ck("the Overview's answer has no people and no secrets, only the sidebar's count",
         !("people" in ov) && !("secrets" in ov) && typeof ov.people_count === "number", Object.keys(ov).join(","));
      const span = T("project-page-people").getByTestId("project-page-count");
      const count = (await span.count()) ? Number(await span.innerText()) : 0;
      ck("the sidebar counts the lead and the added members", count === ov.people_count && ov.people_count <= listed,
         `${count} ${ov.people_count} ${listed}`);
    }

    // TR-1318: every link inside the console on the project's pages opens a page, never "This page does not exist"
    {
      const hrefs = new Set();
      for (const sub of Object.keys(ROOT)) {
        await open(page, y, "", sub);
        await settle(page);
        for (const h of await page.locator("a[href^='/']").evaluateAll((as) => as.map((a) => a.getAttribute("href")))) if (!h.startsWith("/api/")) hrefs.add(h);
      }
      const dead = [];
      for (const h of hrefs) {
        await page.goto(`${BASE}${h}`, { waitUntil: "load" });
        await settle(page);
        if ((await page.getByText("This page does not exist.").count()) > 0) dead.push(h);
      }
      ck(`every link on the project's pages opens a page (${hrefs.size} links)`, hrefs.size > 0 && dead.length === 0, dead.join(", "));
    }

    // an old #section link opens the page that section moved to
    await page.goto(`${BASE}/projects/${y}#milestones`, { waitUntil: "load" });
    await T("milestones").waitFor();
    ck("#milestones opens Milestones", new URL(page.url()).pathname === `/projects/${y}/milestones` && (await T("milestones").count()) === 1, page.url());
    await page.goto(`${BASE}/projects/${y}#people`, { waitUntil: "load" });
    await T("people-page").waitFor();
    ck("#people opens People and access", new URL(page.url()).pathname === `/projects/${y}/people`, page.url());
    await page.goto(`${BASE}/projects/${y}#secrets`, { waitUntil: "load" });
    await T("project-secrets").waitFor();
    ck("#secrets opens People and access, at the secrets", new URL(page.url()).pathname === `/projects/${y}/people` && new URL(page.url()).hash === "#secrets", page.url());
    await page.goto(`${BASE}/projects/${y}#decisions`, { waitUntil: "load" });
    await T("decisions-page").waitFor();
    ck("#decisions opens Crew questions", new URL(page.url()).pathname === `/projects/${y}/decisions`, page.url());
    await open(page, y, "#desk-D1");
    await page.waitForTimeout(THEME_MS);
    const deskRow = await page.evaluate(() => {
      const el = document.querySelector('[data-desk~="D1"]');
      const r = el?.getBoundingClientRect();
      return { top: r ? Math.round(r.top) : null, below: Math.round(document.documentElement.scrollHeight - innerHeight - scrollY),
               height: innerHeight, clear: !!r && el.contains(document.elementFromPoint(r.left + 4, r.top + 2)) };
    });
    ck("#desk-D1 goes to that question's row: at the top, or as near as the page scrolls",
       deskRow.clear && deskRow.top < deskRow.height - 40 && (deskRow.top < 120 || deskRow.below <= 1), JSON.stringify(deskRow));

    // ── 1b. project-k: a milestone with checks for the person (TR-1017) ──────────────────────────
    {
      const kid = ids["project-k"];
      await open(page, kid);
      ck("the Waiting list has no milestone item: the orchestrator brings it to the person (TR-1835)",
         (await T("waiting-row").and(page.locator("[data-kind=milestone_to_check]")).count()) === 0);
      await open(page, kid, "", "milestones");
      const row = page.locator('[data-testid="milestone-row"][data-ms="M1"]');
      ck("project-k: the merged milestone says it has checks for you", (await txt(row.getByTestId("milestone-needs"))) === "2 checks for you to try");
      ck("the crew's check says it passed and who checked it", (await txt(row.locator('[data-testid="milestone-check"][data-for="crew"]').getByTestId("check-state"))).startsWith("The crew's. Passed, checked by crew-orchestrator"));
      const first = row.locator('[data-testid="milestone-check"][data-for="person"]').first();
      await first.getByTestId("check-works").click();
      await page.waitForFunction(() => document.querySelectorAll('[data-testid="milestone-row"][data-ms="M1"] [data-testid="check-works"]').length === 1);
      ck("Works records it, and only the other check is left", (await txt(row.getByTestId("milestone-needs"))) === "1 check for you to try");
      const second = row.locator('[data-testid="milestone-check"][data-for="person"]').nth(1);
      await second.getByTestId("check-wrong").click();
      ck("Something's wrong asks for a sentence before it sends", await second.getByTestId("check-send").isDisabled());
      await second.getByTestId("check-note").fill("Home lists one more than Reviews");
      await second.getByTestId("check-send").click();
      await page.waitForFunction(() => !document.querySelector('[data-testid="milestone-row"][data-ms="M1"] [data-testid="milestone-needs"]'));
      ck("after Something's wrong the milestone is the crew's work: nothing left for you",
         (await row.getByTestId("milestone-needs").count()) === 0
         && ((await row.locator('[data-testid="milestone-check"][data-for="person"]').nth(1).getByTestId("check-state").textContent()) || "").includes("Home lists one more than Reviews"));
      await shot(page, "live-milestone-checks-1440.png");
      await open(page, kid);
      ck("and the Waiting list still has no milestone item", (await T("waiting-row").and(page.locator("[data-kind=milestone_to_check]")).count()) === 0);
    }

    // ── 1c. a check that is a command is set as one, a sentence stays as it is (TR-1082) ─────────
    {
      const built = esbuild.buildSync({ entryPoints: [path.join(UI_DIR, "src/editions/factory/checkText.ts")], bundle: true, platform: "node", format: "cjs", write: false });
      const mod = { exports: {} };
      new Function("module", "exports", built.outputFiles[0].text)(mod, mod.exports);
      const { looksLikeCommand } = mod.exports;
      const commands = ["pytest tests/test_reviews.py", "python tests/ci_run.py --suite ee", "npm run build", "git status", "./scripts/check.sh", "scripts/check.sh", "$ npm test",
                        "TARES_E2E_PORT=10200 node tests/x.e2e.cjs", "T=$(mktemp -d); env -u TARES_LICENSE tares up & P=$!; kill $P", "cat a.log | wc -l", "go test ./... -count=1",
                        "git commit -m \"fix the bug\"", "find . -name x"];
      const sentences = ["Open Reviews", "Open the docs home page", "Search for a title", "Reviews shows three lists.", "Run `npm test` and read the result", "make sure it works", "go to settings",
                         "run the tests", "python is installed", "open /projects and look", "/projects loads", "Tares shows the list", "", "It costs $5 and is done!"];
      const wrongC = commands.filter((c) => !looksLikeCommand(c)), wrongS = sentences.filter((c) => looksLikeCommand(c));
      ck("these checks are read as commands", wrongC.length === 0, JSON.stringify(wrongC));
      ck("these checks are read as sentences", wrongS.length === 0, JSON.stringify(wrongS));

      for (const width of [1440, 390]) {
        const { ctx: c, page: p } = await newPage(width);
        await open(p, ids["project-k"], "", "milestones");
        await settle(p);
        const row = p.locator('[data-testid="milestone-row"][data-ms="M3"]');
        await row.getByTestId("milestone-checks").evaluate((e) => { e.open = true; });
        const texts = row.getByTestId("milestone-check").locator(":scope > [data-user-text]");
        const fonts = await texts.evaluateAll((els) => els.map((e) => ({ font: getComputedStyle(e).fontFamily, wrap: getComputedStyle(e).overflowWrap, inner: e.scrollWidth - e.clientWidth })));
        ck(`${width}: three checks, each still marked as the person's text`, fonts.length === 3, JSON.stringify(fonts));
        ck(`${width}: the short command is in the console's mono font`, /Geist Mono/.test(fonts[0]?.font || ""), fonts[0]?.font);
        ck(`${width}: the long command is in the console's mono font`, /Geist Mono/.test(fonts[1]?.font || ""), fonts[1]?.font);
        ck(`${width}: the sentence is not`, !!fonts[2] && !/Mono/.test(fonts[2].font), fonts[2]?.font);
        ck(`${width}: the long command wraps inside its row`, fonts[1]?.wrap === "anywhere" && (await row.evaluate((e) => e.scrollWidth - e.clientWidth)) <= 0, JSON.stringify(fonts[1]));
        ck(`${width}: no sideways scroll with the long command`, (await overflow(p)) <= 0, String(await overflow(p)));
        await checkWords(p, ck, `${width}: commands in checks`);
        await shot(p, `live-milestone-commands-${width}.png`);
        await c.close();
      }
    }

    // ── 1d. the summary of an accepted milestone (TR-1645) ──────────────────────────────────────
    // the seeded cell has no model key, so the text is the fixed sentences
    for (const width of [1440, 390]) {
      const zid = ids["project-z"];
      const { ctx: c, page: p } = await newPage(width);
      const posts = [];
      p.on("request", (req) => { if (req.method() === "POST" && req.url().includes("/summary/rewrite")) posts.push(req.url()); });
      await open(p, zid, "", "milestones");
      const block = p.locator('[data-testid="milestone-row"][data-ms="M1"]').getByTestId("milestone-summary");
      const read = () => p.evaluate(async ([id]) => {
        const d = await (await fetch(`/api/factory/projects/${id}/milestones`)).json();   // the tab's own read (TR-1839)
        return (await fetch(`/api/projects/${id}/milestones/${d.milestones[0].id}/summary`)).json();
      }, [zid]);
      await block.getByTestId("summary-text").waitFor();
      const text = await block.getByTestId("summary-text").innerText();
      ck(`${width}: an accepted milestone says what it delivered, what was decided and what is left`, text ===
         "Delivered: 3 tickets. Write part 1; Write part 2; Write part 3.\nNo decisions were recorded on these tickets.\nNothing is left in later milestones.", JSON.stringify(text));
      ck(`${width}: with no model key the fixed sentences are used`, (await block.getAttribute("data-source")) === "template:no-key");
      const state = await txt(block.getByTestId("summary-state"));
      ck(`${width}: it says who wrote it and when`, /^Written by Tares from these figures, \d{4}-\d{2}-\d{2} \d{2}:\d{2}Z$/.test(state), state);
      ck(`${width}: no sideways scroll with the summary`, (await overflow(p)) <= 0, String(await overflow(p)));
      await checkWords(p, ck, `${width}: milestone summary`);
      await shot(p, `live-milestone-summary-${width}.png`);
      const before = (await read()).summary.written_at;
      await block.getByRole("button", { name: "Write again" }).click();
      let after = before;
      for (let i = 0; i < 50 && after === before; i++) { await p.waitForTimeout(200); after = (await read()).summary.written_at; }
      ck(`${width}: Write again asks the cell once and a new text is written`, posts.length === 1 && after > before, `${posts.length} ${before} ${after}`);
      const refusal = "A person asks for this, not a station.";
      await p.route("**/summary/rewrite", (r) => r.fulfill({ status: 403, contentType: "application/json", body: JSON.stringify({ detail: refusal }) }));
      await block.getByRole("button", { name: "Write again" }).click();
      await block.getByTestId("summary-error").waitFor();
      ck(`${width}: a refusal shows the cell's sentence and keeps the text`, (await txt(block.getByTestId("summary-error"))) === refusal
         && (await block.getByTestId("summary-text").count()) === 1);
      await c.close();
    }
    {
      const { ctx: c, page: p } = await newPage(1440);
      const asked = [];
      p.on("request", (req) => { if (/\/milestones\/[^/]+\/summary$/.test(new URL(req.url()).pathname)) asked.push(req.url()); });
      await open(p, ids["project-k"], "", "milestones");
      await settle(p);
      ck("a milestone that is not accepted has no summary and asks for none",
         (await p.getByTestId("milestone-summary").count()) === 0 && asked.length === 0, asked.join());
      // under way: said so, with no button, and asked for again until the text is there
      let writing = true;
      await p.route("**/milestones/*/summary", (r) => writing
        ? r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ milestone: "m", summary: null, writing: true }) })
        : r.continue());
      await open(p, ids["project-z"], "", "milestones");
      const block = p.getByTestId("milestone-summary");
      await block.waitFor();
      ck("while it is written the page says so, with no button",
         (await txt(block.getByTestId("summary-state"))) === "Tares is writing the summary." && (await block.getByTestId("summary-again").count()) === 0);
      await checkWords(p, ck, "milestone summary being written");
      writing = false;
      await block.getByTestId("summary-text").waitFor({ timeout: 8000 }).catch(() => {});
      ck("and the text shows by itself once it is there", (await block.getByTestId("summary-text").count()) === 1);
      await p.unroute("**/milestones/*/summary");
      const answer = (summary, busy) => (r) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ milestone: "m", summary, writing: busy }) });
      await p.route("**/milestones/*/summary", answer({ text: "Delivered: 1 ticket.", source: "model", figures: {}, written_at: "2026-11-20T09:30:00Z" }, true));
      await open(p, ids["project-z"], "", "milestones");
      await block.getByTestId("summary-text").waitFor();
      ck("a text being written again stays, said so, with no button",
         (await txt(block.getByTestId("summary-state"))) === "Written by Tares from these figures, 2026-11-20 09:30Z. Writing it again." &&
         (await block.getByTestId("summary-again").count()) === 0, await txt(block.getByTestId("summary-state")));
      await p.unroute("**/milestones/*/summary");
      await p.route("**/milestones/*/summary", answer(null, false));
      await open(p, ids["project-z"], "", "milestones");
      await block.waitFor();
      ck("no text and none under way says so and offers to write again",
         (await txt(block.getByTestId("summary-state"))) === "The summary could not be written." &&
         (await block.getByRole("button", { name: "Write again" }).count()) === 1, await txt(block));
      await p.unroute("**/milestones/*/summary");
      await p.route("**/milestones/*/summary", (r) => r.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ detail: "boom" }) }));
      await open(p, ids["project-z"], "", "milestones");
      await block.waitFor();
      ck("a read that fails says so and offers to try again",
         (await txt(block.getByTestId("summary-state"))) === "The summary did not load." && (await block.getByRole("button", { name: "Try again" }).count()) === 1);
      await checkWords(p, ck, "milestone summary did not load");
      await p.unroute("**/milestones/*/summary");
      const rewrites = [];
      p.on("request", (req) => { if (req.method() === "POST" && req.url().includes("/summary/rewrite")) rewrites.push(req.url()); });
      await block.getByRole("button", { name: "Try again" }).click();
      await block.getByTestId("summary-text").waitFor({ timeout: 8000 }).catch(() => {});
      ck("Try again reads it, and asks for no new text", (await block.getByTestId("summary-text").count()) === 1 && rewrites.length === 0, rewrites.join());
      await c.close();
    }

    // ── 2. project-z: every ticket merged, closed from its Settings (TR-1832) ──────────────────────
    const z = ids["project-z"];
    await open(page, z);
    ck("project-z, every ticket merged and still open, has no tag and no Close on Overview",
       (await T("project-chip").count()) === 0 && (await T("project-close").count()) === 0);
    ck("every stage is at Done", (await steps.nth(3).getAttribute("aria-current")) === "step");
    ck("nothing on the Waiting list asks to close it", (await T("waiting-row").and(page.locator("[data-kind=signoff]")).count()) === 0
       && !(await txt(T("factory-project"))).includes("Close the project?"));
    ck("with no builder at work there is no Work on it yourself", (await T("terminal-open").count()) === 0);
    await checkWords(page, ck, "project-z all merged");
    await shot(page, "live-ready-1440.png");
    await open(page, z, "", "settings");
    const closePart = T("close-project");
    ck("Settings has Close project beside Delete project",
       (await closePart.getByTestId("project-close").count()) === 1 && (await T("delete-project").count()) === 1
       && (await txt(T("close-project-text"))) === "It moves to Done, whatever its tickets say. Handing it to the crew again opens it.",
       await txt(closePart));
    const finishPosts = [];
    page.on("request", (req) => { if (req.method() === "POST" && req.url().endsWith("/finish")) finishPosts.push(req.postData()); });
    await T("project-close").click();
    const dialog = page.getByRole("dialog");
    await dialog.waitFor();
    ck("the dialog names the project and says what Close does", (await dialog.innerText()).includes("Close project-z?")
       && (await dialog.innerText()).includes("It moves to Done. Handing it to the crew again opens it."));
    await checkWords(page, ck, "close dialog");
    await shot(page, "live-dialog-1440.png");
    await dialog.getByTestId("close-cancel").click();
    await dialog.waitFor({ state: "hidden" });
    ck("Cancel closes nothing", finishPosts.length === 0);
    await page.route(`**/api/projects/${z}/finish`, (r) => r.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ detail: SERVER_WORDS }) }));
    await T("project-close").click();
    await dialog.getByTestId("close-confirm").click();
    await T("close-error").waitFor();
    ck("a refusal shows the cell's sentence and the project stays open",
       (await txt(T("close-error"))) === `The project was not closed. ${SERVER_WORDS}` && (await T("project-close").count()) === 1 && (await dialog.count()) === 0, await txt(T("close-error")));
    await checkWords(page, ck, "close refused");
    await shot(page, "live-closeerr-1440.png");
    await page.unroute(`**/api/projects/${z}/finish`);
    finishPosts.length = 0;
    await T("project-close").click();
    await dialog.getByTestId("close-confirm").click();
    await page.getByText("project-z is closed. It moved to Done.").first().waitFor();
    await settle(page);
    ck("Close sends one finish, with words, whatever the tickets say",
       finishPosts.length === 1 && JSON.parse(finishPosts[0]).words === "Closed from the project page"
       && JSON.parse(finishPosts[0]).with_open_tickets === true, JSON.stringify(finishPosts));
    ck("Settings now says it is closed, with no Close button", (await T("project-close").count()) === 0
       && (await txt(T("close-project-text"))).startsWith("It is closed and listed under Done."), await txt(T("close-project-text")));
    await open(page, z);
    ck("the page now says Done, with an empty Waiting list",
       (await raw(T("project-chip"))) === "Done" && (await txt(T("waiting-empty"))) === "Nothing waits for you in this project.");
    ck("a finished project has every stage done", (await steps.evaluateAll((l) => l.every((x) => x.textContent.trim().startsWith("✓")))));
    await checkWords(page, ck, "project-z finished");
    await shot(page, "live-finished-1440.png");

    // ── 3. the other shapes ─────────────────────────────────────────────────────────────────────
    await open(page, ids["project-x"]);
    ck("project-x, specced and not started, is open: no tag, at the Spec stage", (await T("project-chip").count()) === 0 && (await steps.nth(0).getAttribute("aria-current")) === "step");
    ck("no tickets, no milestones, with the sentences for it",
       (await txt(T("moving-empty"))) === "No tickets yet. They show here once the crew has planned the build."
       && (await txt(T("summary-milestones").getByTestId("summary-big"))) === "None yet" && (await txt(T("summary-prs").getByTestId("summary-big"))) === "None yet");
    ck("and no All tickets link, no count on Tickets", (await T("all-tickets-moving").count()) === 0 && (await navCount("tickets")) === "");
    await checkWords(page, ck, "project-x");
    await open(page, ids["project-x"], "", "milestones");
    ck("project-x Milestones says there are none yet", (await txt(T("milestones-empty"))) === "No milestones yet. The crew adds them when it plans the build.");
    await open(page, ids["project-x"], "", "tickets");
    await T("tickets-zero").waitFor();
    ck("project-x Tickets says there are none yet", (await txt(T("tickets-zero"))).includes("No tickets yet."), await txt(T("tickets-zero")));
    await checkWords(page, ck, "project-x tickets");
    await open(page, ids["project-p"], "", "milestones");
    ck("a project with no milestones has no filter for them", (await txt(T("milestones-empty"))).startsWith("No milestones yet.") && (await page.locator("select, [role=combobox]").count()) === 0);
    await open(page, ids["project-d"]);
    ck("a finished project (closed before) says Done", (await raw(T("project-chip"))) === "Done" && (await T("project-close").count()) === 0);
    ck("and says nothing is moving, all tickets merged", (await txt(T("moving-empty"))) === "Nothing is moving. All 2 tickets are merged.", await txt(T("moving-empty")));

    // an old ticket or doc link, a project that is not a factory project and an address with no
    // project show today's project page, never this one
    await page.goto(`${BASE}/projects/${y}?view=ticket:T1`, { waitUntil: "load" });
    await page.waitForFunction(() => location.pathname.endsWith("/tickets/T1"), null, { timeout: 15000 }).catch(() => {});
    await page.waitForFunction(() => document.body.innerText.includes("T1"), null, { timeout: 15000 }).catch(() => {});
    ck("?view=ticket:T1 lands on the ticket page, not the factory page", (await T("factory-project").count()) === 0
       && new URL(page.url()).pathname === `/projects/${y}/tickets/T1` && new URL(page.url()).search === "", page.url());
    await page.goto(`${BASE}/projects/${y}?view=doc:none`, { waitUntil: "load" });
    await page.waitForFunction(() => document.body.innerText.trim().length > 40, null, { timeout: 15000 }).catch(() => {});
    ck("?view=doc: opens today's page too", (await T("factory-project").count()) === 0 && (await T("factory-project-wait").count()) === 0);
    await page.goto(`${BASE}/projects/${y}`, { waitUntil: "load" });
    await T("factory-project").waitFor();
    await T("moving-row").and(page.locator("[data-ref=T5]")).click();
    await page.waitForFunction(() => location.pathname.endsWith("/tickets/T5"), null, { timeout: 15000 }).catch(() => {});
    await page.waitForFunction(() => document.body.innerText.includes("T5"), null, { timeout: 15000 }).catch(() => {});
    ck("a ticket row lands on that ticket's page, not on this page", (await T("factory-project").count()) === 0
       && new URL(page.url()).pathname === `/projects/${y}/tickets/T5` && (await page.locator("body").innerText()).includes("T5"), page.url());
    await page.goto(`${BASE}/projects/${ids["project-w"]}`, { waitUntil: "load" });
    await page.waitForFunction(() => document.body.innerText.includes("Not a factory project"), null, { timeout: 15000 }).catch(() => {});
    ck("a project that is not a factory project shows today's page", (await T("factory-project").count()) === 0 && (await T("factory-project-wait").count()) === 0
       && (await page.locator("body").innerText()).includes("Not a factory project"), (await page.locator("body").innerText()).slice(0, 300) + " | " + page.url());
    await page.goto(`${BASE}/projects/nothing-here`, { waitUntil: "load" });
    await page.waitForFunction(() => document.body.innerText.trim().length > 40, null, { timeout: 15000 }).catch(() => {});
    ck("an address that is no project shows today's error, no crash", (await T("factory-project").count()) === 0 && (await page.getByRole("button", { name: "Retry" }).count()) >= 0);
    await ctx.close();

    // ── 4. 390 px: the live pages do not scroll sideways ────────────────────────────────────────
    {
      const { ctx: c, page: p } = await newPage(390);
      for (const [name, file] of [["project-y", "live-building"], ["project-z", "live-finished"], ["project-x", "live-spec"]]) {
        await open(p, ids[name]);
        await settle(p);
        ck(`390: ${name} does not scroll sideways`, (await overflow(p)) <= 0, String(await overflow(p)));
        await checkWords(p, ck, `390 ${name}`);
        await shot(p, `${file}-390.png`);
      }
      // the project sidebar is a row of buttons under the name that scrolls on its own
      await open(p, ids["project-y"]);
      const row = await p.getByTestId("project-pages").evaluate((e) => ({ scrolls: e.scrollWidth > e.clientWidth, x: getComputedStyle(e).overflowX,
        top: e.getBoundingClientRect().top, under: document.querySelector("[data-testid=project-name]").getBoundingClientRect().bottom }));
      ck("390: the project's pages are a row under the name that scrolls on its own", row.scrolls && row.x === "auto" && row.top >= row.under, JSON.stringify(row));
      for (const sub of ["tickets", "github", "milestones", "decisions", "calls", "docs", "people", "settings"]) {
        await open(p, ids["project-y"], "", sub);
        await settle(p);
        const seen = await p.getByTestId("project-pages").evaluate((ul) => {
          const a = ul.querySelector("[aria-current=page]").getBoundingClientRect(), r = ul.getBoundingClientRect();
          return a.left >= r.left - 1 && a.right <= r.right + 1;
        });
        ck(`390: project-y ${sub}: its button is in view in the row`, seen);
        ck(`390: project-y ${sub} does not scroll sideways`, (await overflow(p)) <= 0, String(await overflow(p)));
        await checkWords(p, ck, `390 project-y ${sub}`);
        await shot(p, `live-${sub}-390.png`);
      }
      await c.close();
    }

    // TR-1125: an option of a desk question stays inside its card and wraps, however long it is
    for (const width of [1440, 390]) {
      const t = (l) => `long option @${width}: ${l}`;
      const { ctx: c, page: p } = await newPage(width);
      const sentence = "Keep the current upload path and add a second step that retries each failed part on its own before the whole upload is marked as failed and handed back to the person who started it";
      const unbroken = "keep-the-current-upload-path-and-add-a-second-step-that-retries-each-failed-part-on-its-own-before-the-whole-upload-is-marked-as-failed";
      await p.route(`**/api/factory/projects/${y}`, async (route) => {
        const res = await route.fetch();
        const data = await res.json();
        data.waiting = [{ id: "desk:long-option", kind: "question", label: "Question", title: "How should a failed upload behave?", detail: "The crew needs one choice.",
                          meta: "Waiting less than a minute", project: null, repo: null, from: null, since: new Date().toISOString(), waited: "just now", blocking: true,
                          question: { desk: "D9", options: [sentence, unbroken, "Stop"], recommendation: null, blocks: null }, actions: [] }, ...data.waiting];
        await route.fulfill({ response: res, json: data });
      });
      await open(p, y);
      await settle(p);
      const card = p.getByTestId("waiting-row").filter({ hasText: "How should a failed upload behave?" });
      await card.getByTestId("question-choices").waitFor();
      const m = await card.evaluate((row) => {
        const box = row.getBoundingClientRect();
        return [...row.querySelectorAll("[data-testid=question-choices] a")].map((a) => {
          const r = a.getBoundingClientRect();
          return { inside: r.left >= box.left - 1 && r.right <= box.right + 1, clipped: a.scrollWidth - a.clientWidth };
        });
      });
      ck(t("three options"), m.length === 3, JSON.stringify(m));
      ck(t("every option stays inside its card"), m.every((a) => a.inside), JSON.stringify(m));
      ck(t("no option's text runs past its box"), m.every((a) => a.clipped <= 1), JSON.stringify(m));
      ck(t("no sideways scroll"), (await overflow(p)) <= 0, String(await overflow(p)));
      await shot(p, `long-option-${width}.png`);
      await c.close();
    }

    // ── 5. the sample states ────────────────────────────────────────────────────────────────────
    for (const name of SAMPLES) {
      for (const width of [1440, 390]) {
        const { ctx: c, page: p } = await newPage(width, true);
        await p.goto(`${BASE}/projects/uc_sample?sample=${name}`, { waitUntil: "load" });
        if (name === "load") await p.getByTestId("project-loading").waitFor();
        else if (name === "err") await p.getByRole("alert").waitFor();
        else await p.getByTestId("factory-project").waitFor();
        await settle(p);
        const label = `${name} ${width}`;
        ck(`${label}: no sideways scroll`, (await overflow(p)) <= 0, String(await overflow(p)));
        await checkWords(p, ck, label);
        if (name !== "err") await checkPaper(p, ck, label);
        const q = (id) => p.getByTestId(id);
        if (width === 1440) {
          if (name === "building") {
            ck("building: four waiting (three shown), three of seven moving, three milestones",
               (await txt(q("waiting-count"))) === "4 things" && (await q("waiting-row").count()) === 3 && (await q("moving-row").count()) === 3
               && (await txt(q("moving-more"))).startsWith("4 more tickets are moving.") && (await txt(q("summary-milestones"))).includes("All 3 milestones"),
               `${await txt(q("moving-more"))} | ${await txt(q("summary-milestones"))}`);
            ck("building: the tracker link opens the tracker", (await q("tracker-link").getAttribute("href")) === "https://example.com/tickets" && (await txt(q("tracker-link"))).startsWith("Tickets in GitHub"));
            ck("building: no Close button on Overview", (await q("project-close").count()) === 0);
          } else if (name === "spec") {
            ck("spec: a draft at the Spec stage, with no tickets", (await raw(q("project-chip"))) === "Draft" && (await q("moving-empty").count()) === 1 && (await q("terminal-open").count()) === 0);
          } else if (name === "ready" || name === "dialog" || name === "fail") {
            ck(`${name}: no tag, nothing on Overview asks to close it`, (await q("project-chip").count()) === 0
               && (await q("project-close").count()) === 0 && (await q("waiting-row").and(p.locator("[data-kind=signoff]")).count()) === 0);
            // Close is on Settings (TR-1832): the same sample, there
            await p.goto(`${BASE}/projects/uc_sample/settings?sample=${name}`, { waitUntil: "load" });
            await q("settings-page").waitFor();
            await settle(p);
            ck(`${name} settings: no sideways scroll`, (await overflow(p)) <= 0, String(await overflow(p)));
            await checkWords(p, ck, `${name} settings`);
            if (name === "ready") {
              await q("project-close").click();
              await q("close-confirm").click();
              await p.getByText("project-z is closed. It moved to Done.").first().waitFor();
              ck("ready: Close moves the sample to Done", (await q("project-close").count()) === 0
                 && (await txt(q("close-project-text"))).startsWith("It is closed"));
            } else if (name === "dialog") {
              ck("dialog: asks to close project-z", (await p.getByRole("dialog").innerText()).includes("Close project-z?"));
            } else {
              ck("fail: the refusal is shown", (await txt(q("close-error"))) === `The project was not closed. ${SERVER_WORDS}`);
              await q("project-close").click();
              await q("close-confirm").click();
              await q("close-error").waitFor();
              ck("fail: Close answers with the same sentence", (await txt(q("close-error"))) === `The project was not closed. ${SERVER_WORDS}` && (await q("project-close").count()) === 1);
            }
          } else if (name === "finished") {
            ck("finished: Done, no Close, nothing waiting", (await raw(q("project-chip"))) === "Done" && (await q("project-close").count()) === 0 && (await q("waiting-empty").count()) === 1);
          } else if (name === "empty") {
            const bigs = await p.getByTestId("summary-big").allInnerTexts();
            ck("empty: every section has its sentence, and every card says None yet", (await q("waiting-empty").count()) === 1 && (await q("moving-empty").count()) === 1
               && JSON.stringify(bigs) === JSON.stringify(["None yet", "None yet", "None yet"]), JSON.stringify(bigs));
          } else if (name === "long") {
            ck("long: nothing pushes out of its card", await p.evaluate(() => [...document.querySelectorAll("[data-testid=factory-project] *")]
              .every((e) => e.closest("details:not([open])") || e.scrollWidth <= e.clientWidth + 1 || getComputedStyle(e).display === "inline" || e.tagName === "CODE")));
          } else if (name === "many") {
            ck("many: four waiting, three of eighteen moving, six milestones",
               (await txt(q("waiting-count"))) === "4 things" && (await q("moving-row").count()) === 3 && (await txt(q("moving-more"))).startsWith("15 more tickets are moving.")
               && (await txt(q("summary-milestones"))).includes("All 6 milestones"), `${await txt(q("moving-more"))} | ${await txt(q("summary-milestones"))}`);
            ck("many: no Work on it yourself (TR-1837)", (await q("terminal-open").count()) === 0);
          } else if (name === "team") {
            ck("team: Waiting for others is one line, the list behind Show", (await txt(q("waiting-others-line"))).startsWith("Waiting for others: 1 thing.") && (await q("waiting-others").count()) === 0);
            await q("waiting-others-toggle").click();
            ck("team: another person's question is under Waiting for others, named for them, nothing to press",
               (await q("waiting-others").count()) === 1 && (await raw(q("waiting-other-row"))).startsWith("Question for Adam")
               && (await q("waiting-others").locator("button").count()) === 0
               && !(await txt(q("waiting"))).includes("Docker and Rust"));
          } else if (name === "load") {
            ck("load: the skeleton, and no project", (await q("project-loading").isVisible()) && (await q("factory-project").count()) === 0);
          } else if (name === "err") {
            ck("err: the banner and Retry", (await p.getByRole("alert").innerText()).includes("We could not load this project. Check your connection, then try again.")
               && (await p.getByRole("button", { name: "Retry" }).count()) === 1);
          }
        }
        if (name === "many" || name === "building") {
          // the page in the dark theme too
          await p.emulateMedia({ colorScheme: "dark" });
          await p.waitForTimeout(THEME_MS);
          ck(`${label} dark: no sideways scroll`, (await overflow(p)) <= 0);
          await checkWords(p, ck, `${label} dark`);
          await shot(p, `${name}-dark-${width}.png`);
          await p.emulateMedia({ colorScheme: "light" });
          await p.waitForTimeout(THEME_MS);
        }
        const shotName = { load: "loading", err: "error", dialog: "closedlg", fail: "closeerr" }[name] || name;
        if (name !== "ready" || width === 390) await shot(p, `${shotName}-${width}.png`);
        if (name === "ready" && width === 1440) {
          await p.goto(`${BASE}/projects/uc_sample?sample=ready`, { waitUntil: "load" });
          await p.getByTestId("factory-project").waitFor();
          await settle(p);
          await shot(p, "ready-1440.png");
        }
        await c.close();
      }
    }
    // the address alone shows no sample on a live cell
    {
      const { ctx: c, page: p } = await newPage(1440);
      await p.goto(`${BASE}/projects/${y}?sample=empty`, { waitUntil: "load" });
      await p.getByTestId("factory-project").waitFor();
      ck("the sample address alone shows the live cell", (await p.getByTestId("project-name").innerText()).trim() === "project-y" && (await p.getByTestId("waiting-empty").count()) === 0);
      await c.close();
    }
    // dark mode: no field, step or command box keeps a white ground under light text
    {
      const c = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: "dark" });
      await c.addInitScript(() => { try { localStorage.setItem("tares-theme", "dark"); } catch (e) { /* none */ } });
      const p = await c.newPage();
      await open(p, y);
      await settle(p);
      const pale = await p.evaluate(() => {
        const cv = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
        const lum = (s) => { cv.clearRect(0, 0, 1, 1); cv.fillStyle = "#000"; cv.fillStyle = s; cv.fillRect(0, 0, 1, 1); const [r, g, b, a] = cv.getImageData(0, 0, 1, 1).data; return a < 128 ? null : (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255; };
        return [...document.querySelectorAll("[data-testid=factory-project] *")].filter((e) => {
          const cs = getComputedStyle(e), bg = lum(cs.backgroundColor), fg = lum(cs.color);
          return e.getBoundingClientRect().width > 0 && e.textContent.trim() && bg !== null && bg > 0.8 && fg !== null && fg > 0.6;
        }).map((e) => e.textContent.trim().slice(0, 30));
      });
      ck("dark: no light text on a white ground (steps, command box)", pale.length === 0, JSON.stringify(pale));
      await c.close();
    }

    // the project's icon (TR-617): add it, search, pick, it survives a reload, change it, remove it
    {
      const { ctx: c, page: p } = await newPage(1440);
      const id = ids["project-p"];
      await open(p, id, "", "settings");
      const T2 = (t) => p.getByTestId(t);
      const opacity = (loc) => loc.evaluate((e) => getComputedStyle(e).opacity);
      const iconNow = async () => (await (await fetch(`${BASE}/api/projects/${id}`)).json()).icon;
      const add = T2("project-add-icon");
      ck("no icon: no emoji on Settings or beside the name, an Add icon control", (await T2("project-icon").count()) === 0 && (await T2("project-inline-icon").count()) === 0 && (await add.count()) === 1);
      ck("Add icon says what it does", (await txt(add)) === "Add icon");
      ck("on Settings Add icon shows without a hover", (await opacity(add)) === "1");
      await checkWords(p, ck, "icon: Add icon showing");
      await add.click();
      await T2("icon-picker").waitFor();
      ck("the picker opens with the search box focused", await T2("icon-search").evaluate((e) => e === document.activeElement));
      ck("a grid of emoji by category", (await T2("icon-option").count()) > 150 && (await p.getByRole("group", { name: "Smileys" }).count()) === 1);
      ck("every emoji is a named button", await p.locator("[data-testid=icon-option]:not([aria-label])").count() === 0);
      ck("no Remove while there is no icon", (await T2("icon-remove").count()) === 0);
      await checkWords(p, ck, "icon: picker open");
      // Escape and the focus read in one go, in the page: focus must be back on the control in the
      // same tick the picker closes, not a frame later (TR-1311)
      const focusNow = await p.evaluate(async () => {
        document.querySelector("[data-testid=icon-search]").dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        await Promise.resolve(); await Promise.resolve();
        return document.activeElement?.getAttribute("data-testid") || document.activeElement?.tagName;
      });
      ck("Escape closes the picker", (await T2("icon-picker").count()) === 0);
      ck("and focus goes back to the control", focusNow === "project-add-icon", focusNow);
      ck("Escape saved nothing", (await iconNow()) === null);

      await add.click();
      await T2("icon-search").fill("rocket");
      await p.getByRole("button", { name: "Rocket" }).waitFor();
      ck("search narrows the grid to what matches", (await T2("icon-option").count()) === 1);
      await checkWords(p, ck, "icon: search");
      await T2("icon-search").fill("zzzzzz");
      ck("nothing matches says so", (await txt(T2("icon-none"))) === "No emoji matches.");
      await T2("icon-search").fill("rock");
      await p.locator('[data-testid=icon-option][data-emoji="🚀"]').click();
      await T2("project-icon").waitFor();
      await expectIcon(p, "🚀");
      ck("the pick saves at once, with no Save button", (await iconNow()) === "🚀");
      ck("the emoji is not in the name, it shows beside it in the project sidebar", (await T2("project-name").innerText()).trim() === "project-p"
         && (await T2("project-nav").getByTestId("project-inline-icon").innerText()).trim() === "🚀");
      ck("the Add icon control is gone", (await add.count()) === 0);
      await p.reload({ waitUntil: "load" });
      await T2("settings-page").waitFor();
      await expectIcon(p, "🚀", "it survives a reload");

      await T2("project-icon").click();
      await T2("icon-picker").waitFor();
      ck("Remove is offered when there is an icon", (await T2("icon-remove").count()) === 1);
      await p.locator('[data-testid=icon-option][data-emoji="🔥"]').click();
      await p.waitForFunction(() => document.querySelector("[data-testid=project-icon]").textContent === "🔥");
      ck("change: the new one is saved", (await iconNow()) === "🔥");
      await T2("project-icon").click();
      await T2("icon-picker").waitFor();
      ck("arrow down moves from the search box into the grid",
         await (async () => { await p.keyboard.press("ArrowDown"); return p.evaluate(() => document.activeElement.dataset.testid === "icon-option"); })());
      await p.keyboard.press("Escape");
      await p.waitForFunction(() => document.activeElement.dataset.testid === "project-icon");
      ck("Escape from the grid closes and returns to the emoji", (await T2("icon-picker").count()) === 0);
      await T2("project-icon").click();
      await T2("icon-remove").click();
      await p.waitForFunction(() => !document.querySelector("[data-testid=project-icon]"));
      ck("remove: the emoji is gone", (await iconNow()) === null);
      ck("and Add icon is back", (await add.count()) === 1);
      await c.close();

      // at 390 px Add icon is always there, the picker fits and the page does not scroll sideways
      const { ctx: c390, page: q } = await newPage(390);
      await open(q, id, "", "settings");
      const T3 = (t) => q.getByTestId(t);
      ck("390: Add icon is always visible", (await T3("project-add-icon").evaluate((e) => getComputedStyle(e).opacity)) === "1");
      await T3("project-add-icon").click();
      await T3("icon-picker").waitFor();
      const box = await T3("icon-picker").boundingBox();
      ck("390: the picker fits the phone", box.x >= 0 && box.x + box.width <= 390, JSON.stringify(box));
      ck("390: no sideways scroll with the picker open", (await overflow(q)) <= 0);
      await T3("icon-search").fill("tree");
      ck("390: search works", (await T3("icon-option").count()) >= 3);
      await q.keyboard.press("Escape");
      await q.locator('[data-testid=project-add-icon]').click();
      await T3("icon-search").fill("rocket");
      await q.keyboard.press("Enter");
      await T3("project-icon").waitFor();
      ck("390: Enter picks the first match", (await fetch(`${BASE}/api/projects/${id}`).then((r) => r.json())).icon === "🚀");
      await T3("project-icon").click();
      await T3("icon-remove").click();
      await q.waitForFunction(() => !document.querySelector("[data-testid=project-icon]"));
      await c390.close();
    }

    // the monthly budget (TR-1684): project-p has spent $82.00 this month, with one reply with no price
    {
      const { ctx: c, page: p } = await newPage(1440);
      const id = ids["project-p"];
      const T2 = (t) => p.getByTestId(t);
      const now = new Date();
      const month = `${["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][now.getUTCMonth()]} ${now.getUTCFullYear()}`;
      const spent = (lead, of, used) => `${lead}: $82.00 spent of ${of} in ${month} (${used}% used), API-equivalent. `
        + "1 reply has no price and is not counted.";
      const NOT_AN_AMOUNT = "Enter a number of dollars above 0, like 250 or 99.50.";
      const REFUSED = "a budget is a number of dollars above 0, or null to clear it";
      const stored = async () => (await (await fetch(`${BASE}/api/factory/projects/${id}`)).json()).budget;
      const sent = [];
      p.on("request", (r) => { if (r.method() === "PUT" && new URL(r.url()).pathname === `/api/projects/${id}/budget`) sent.push(r.postDataJSON()); });
      const field = T2("budget-input");
      const set = async (value) => {
        await open(p, id, "", "settings");
        await field.fill(value);
        await T2("budget-save").click();
        await p.getByText("Budget saved.").first().waitFor();
      };
      const overview = async () => { await open(p, id); await settle(p); };
      const home = async () => { await p.goto(`${BASE}/`, { waitUntil: "load" }); await T2("factory-home").waitFor(); await settle(p); };
      const homeRow = () => p.locator(`[data-testid=home-budget][data-project="${id}"]`);
      // the kit Banner says its tone in its classes only
      const tone = (cls) => (cls.includes("bg-err-soft") ? "error" : cls.includes("bg-muted") ? "warn" : "note");
      const banner = async (loc) => ((await loc.count()) === 1
        ? [await loc.getAttribute("data-state"), await loc.getAttribute("role"), tone(await loc.getAttribute("class")), await txt(loc)]
        : [`${await loc.count()} banners`]);
      const eq = (label, got, want) => ck(label, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));

      await overview();
      ck("budget: with none, the Overview says nothing of one", (await T2("project-budget").count()) === 0);
      await home();
      ck("budget: with none, Home warns of nothing", (await T2("home-budget").count()) === 0);
      await open(p, id, "", "settings");
      ck("budget: Settings has an empty field, labelled API-equivalent, and nothing to remove",
         (await field.inputValue()) === "" && (await T2("budget-remove").count()) === 0
         && (await txt(T2("settings-budget"))).includes("Monthly budget in US dollars (API-equivalent)")
         && (await txt(T2("settings-budget"))).includes("Nothing stops at 100%."), await txt(T2("settings-budget")));
      for (const wrong of ["", "abc", "0", "-5", "1,2", "10.999"]) {
        await field.fill("1");
        await field.fill(wrong);
        await T2("budget-save").click();
        ck(`budget: "${wrong}" is refused under the field`, (await txt(T2("settings-budget"))).includes(NOT_AN_AMOUNT)
           && (await field.getAttribute("aria-invalid")) === "true", await txt(T2("settings-budget")));
      }
      eq("budget: none of those was sent, and no budget is set", [sent, await stored()], [[], null]);
      await field.fill("200");
      ck("budget: typing takes the error away", !(await txt(T2("settings-budget"))).includes(NOT_AN_AMOUNT));
      await T2("budget-save").click();
      await p.getByText("Budget saved.").first().waitFor();
      await T2("budget-remove").waitFor();
      eq("budget: saving sends the number and shows it", [sent, (await stored())?.budget_usd, await field.inputValue()],
         [[{ budget_usd: 200 }], 200, "200.00"]);
      await checkWords(p, ck, "budget settings @1440");
      await shot(p, "budget-settings-1440.png");

      await overview();
      const under = (await T2("project-budget").count()) ? await txt(T2("project-budget")) : "(not there)";
      ck("budget under 80%: a plain line with the spend and when it was read, and no banner",
         under.startsWith(`${spent("Budget", "$200.00", 41)} Spend as of `) && /Spend as of \d{4}-\d{2}-\d{2} \d{2}:\d{2}Z$/.test(under)
         && (await T2("project-budget").getAttribute("data-state")) === "ok" && (await T2("project-budget-banner").count()) === 0, under);
      await home();
      ck("budget under 80%: Home warns of nothing", (await T2("home-budget").count()) === 0);

      await set("102.60");
      await overview();
      ck("budget at 79.9%: still no warning", (await T2("project-budget").getAttribute("data-state")) === "ok"
         && (await T2("project-budget-banner").count()) === 0 && (await txt(T2("project-budget"))).includes("(79% used)"),
         await txt(T2("project-budget")));

      await set("$102.50");
      await overview();
      eq("budget at 80%: the Overview warns", await banner(T2("project-budget-banner")),
         ["warning", "status", "warn", spent("Budget warning", "$102.50", 80)]);
      await shot(p, "budget-warning-1440.png");
      await home();
      eq("budget at 80%: Home warns, naming the project", await banner(homeRow()),
         ["warning", "status", "warn", spent("Budget warning on project-p", "$102.50", 80)]);
      await checkWords(p, ck, "budget warning on Home @1440");
      await shot(p, "budget-home-warning-1440.png");
      await homeRow().getByTestId("home-budget-project").click();
      await T2("factory-project").waitFor();
      ck("budget: Home's banner links to the project", new URL(p.url()).pathname === `/projects/${id}`, p.url());

      await set("50");
      await overview();
      eq("budget over: the Overview shows the error tone", await banner(T2("project-budget-banner")),
         ["over", "alert", "error", spent("Budget reached", "$50.00", 164)]);
      await checkWords(p, ck, "budget over on the Overview @1440");
      await shot(p, "budget-over-1440.png");
      await home();
      eq("budget over: Home shows the error tone", await banner(homeRow()),
         ["over", "alert", "error", spent("Budget reached on project-p", "$50.00", 164)]);
      await p.setViewportSize({ width: 390, height: 844 });
      await settle(p);
      ck("budget @390: Home does not scroll sideways", (await overflow(p)) <= 0 && (await homeRow().count()) === 1, String(await overflow(p)));
      await shot(p, "budget-home-over-390.png");
      await overview();
      ck("budget @390: the Overview does not scroll sideways", (await overflow(p)) <= 0 && (await T2("project-budget-banner").count()) === 1,
         String(await overflow(p)));
      await open(p, id, "", "settings");
      await settle(p);
      ck("budget @390: Settings does not scroll sideways", (await overflow(p)) <= 0, String(await overflow(p)));
      await shot(p, "budget-settings-390.png");
      await p.setViewportSize({ width: 1440, height: 900 });

      await p.route(`**/api/projects/${id}/budget`, (r) => r.fulfill({ status: 400, contentType: "application/json",
        body: JSON.stringify({ detail: REFUSED }) }));
      await field.fill("60");
      await T2("budget-save").click();
      await T2("settings-budget").getByText(REFUSED).waitFor({ timeout: 5000 }).catch(() => {});
      ck("budget: the cell's refusal shows under the field, and what was typed stays",
         (await txt(T2("settings-budget"))).includes(REFUSED) && (await field.inputValue()) === "60"
         && (await field.getAttribute("aria-invalid")) === "true" && (await stored())?.budget_usd === 50,
         await txt(T2("settings-budget")));
      await p.unroute(`**/api/projects/${id}/budget`);

      await open(p, id, "", "settings");
      sent.length = 0;
      await T2("budget-remove").click();
      await p.getByText("Budget removed.").first().waitFor();
      await T2("budget-remove").waitFor({ state: "detached" });
      eq("budget: Remove sends null and empties the field", [sent, await stored(), await field.inputValue()],
         [[{ budget_usd: null }], null, ""]);
      await overview();
      ck("budget removed: the Overview says nothing of one", (await T2("project-budget").count()) === 0);
      await home();
      ck("budget removed: Home warns of nothing", (await T2("home-budget").count()) === 0);

      // a person who may not change it (the cell says so) reads it, with no field
      await p.route(`**/api/factory/projects/${id}`, async (r) => {
        const res = await r.fetch();
        await r.fulfill({ response: res, json: { ...(await res.json()), can_edit_budget: false } });
      });
      const readOnly = async () => {
        await open(p, id, "", "settings");
        return [await T2("budget-form").count(), await txt(T2("budget-now")), await txt(T2("budget-who"))];
      };
      const WHO = "The project's lead or an admin can change it.";
      eq("budget, may not change: none set, with no field", await readOnly(), [0, "No budget set.", WHO]);
      ck("the budget is set on the workspace for the check",
         (await p.request.put(`${BASE}/api/projects/${id}/budget`, { data: { budget_usd: 1200 } })).ok());
      eq("budget, may not change: the amount, with no field", await readOnly(), [0, "Budget: $1,200.00 a month.", WHO]);
      ck("the budget is cleared again",
         (await p.request.put(`${BASE}/api/projects/${id}/budget`, { data: { budget_usd: null } })).ok());
      await c.close();
    }

    // delete: the last section; the dialog asks for the name, then the project is gone
    {
      const { ctx: c, page: p } = await newPage(1440);
      const d = ids["project-d"];
      await open(p, d, "", "settings");
      const T2 = (id) => p.getByTestId(id);
      ck("Settings ends with Delete this project", (await T2("delete-project").count()) === 1 && (await txt(T2("delete-open"))) === "Delete project");
      await T2("delete-open").click();
      await T2("delete-dialog").waitFor();
      ck("Delete stays off until the name is typed", await T2("delete-confirm").isDisabled());
      await T2("delete-name").fill("project-");
      ck("and with a wrong name", await T2("delete-confirm").isDisabled());
      await T2("delete-cancel").click();
      ck("Cancel keeps the project", (await (await fetch(`${BASE}/api/projects/${d}`)).status) === 200);
      await T2("delete-open").click();
      await T2("delete-name").fill("project-d");
      await T2("delete-confirm").click();
      await p.waitForURL((u) => u.pathname === "/projects");
      ck("Delete leaves for Projects", new URL(p.url()).pathname === "/projects", p.url());
      ck("and the project is gone", (await fetch(`${BASE}/api/projects/${d}`)).status === 404);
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
