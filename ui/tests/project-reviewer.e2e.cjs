/*
 * Browser e2e for who reviews a project's pull requests (TR-1972): the Review part of a project's Settings and
 * the Review step of Set up your factory, on real daemons (tests/licensed.cjs) with auth on.
 *  - no licence: the admin sees CodeRabbit as Enterprise with the reason and cannot connect it; a project offers
 *    only the Tares reviewer.
 *  - a licence: the admin connects CodeRabbit (no key asked for), the test says it is not verified, never passed.
 *  - the project's lead picks it with the project's own wait, checks the repositories, and goes back to the
 *    workspace's reviewer. Another person reads who reviews and has nothing to change.
 *  - the licence ended: the pick is kept, and the page says that the Tares reviewer reviews until then.
 * The states a check can find are made up with page.route in the shape the route gives (ee/tests/test_coderabbit_setup.py
 * covers how they are found); the answer with no GitHub credential is the cell's own. No call reaches GitHub.
 * Run:  npm run build && node tests/project-reviewer.e2e.cjs     (tares importable by the repo's .venv)
 */
const fs = require("fs");
const os = require("os");
const path = require("path");

const { chromium } = require("./browser.cjs");
const { startDaemon } = require("./licensed.cjs");
const { checkWords } = require("./words.cjs");

const PORT = Number(process.env.TARES_E2E_PORT || 8846);
const ROOT = "root-token-project-reviewer";
const SHOTS = process.env.SHOTS_DIR;

let pass = 0, fail = 0;
const ck = (label, cond, detail = "") => {
  cond ? pass++ : fail++;
  console.log((cond ? "  ok   " : "  FAIL ") + label + (cond ? "" : `   ${detail}`));
};

async function call(base, method, at, body, token = ROOT) {
  const r = await fetch(base + at, { method, headers: { authorization: `Bearer ${token}`, "content-type": "application/json" }, body: body && JSON.stringify(body) });
  return { status: r.status, json: await r.json().catch(() => null) };
}

(async () => {
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "tares-reviewer-e2e-"));
  let d;
  const start = async (licence, dir = dataDir) => {
    d = await startDaemon({ port: PORT, dataDir: dir, licence, seats: 50, auth: ROOT });
    return d.base;
  };
  const stop = async () => {
    d.stop();
    for (let i = 0; i < 100; i++) { try { process.kill(d.pid, 0); await new Promise((r) => setTimeout(r, 100)); } catch { return; } }
  };
  process.on("exit", () => d && d.stop());
  let base = await start("valid");

  const lee = await call(base, "POST", "/api/keys", { name: "lee", scopes: ["read", "ingest"], person: { email: "lee@example.com", name: "Lee" } });
  const kim = await call(base, "POST", "/api/keys", { name: "kim", scopes: ["read", "ingest"], person: { email: "kim@example.com", name: "Kim" } });
  const made = await call(base, "POST", "/api/projects", { name: "orders", goal: "Orders export", kind: "software_factory" });
  const id = made.json.id;
  await call(base, "PATCH", `/api/projects/${id}`, { lead_person_id: lee.json.person.id });
  const handed = await call(base, "POST", `/api/projects/${id}/handover`, { repos: [{ name: "acme/orders", path: "/w/orders" }], autonomy: "L3-review" });
  ck("a project with a lead and a repository", made.status < 300 && handed.status < 300, JSON.stringify([made.status, handed]).slice(0, 300));

  const browser = await chromium.launch(process.env.TARES_E2E_CHROME ? { executablePath: process.env.TARES_E2E_CHROME } : {});
  const page = async (token, at, width = 1440) => {
    const ctx = await browser.newContext({ viewport: { width, height: 900 } });
    await ctx.addInitScript((t) => { try { localStorage.setItem("tares_token", t); } catch { /* none */ } }, token);
    const p = await ctx.newPage();
    await p.goto(base + at, { waitUntil: "load" });
    return { p, T: (t) => p.getByTestId(t), txt: async (t) => (await p.getByTestId(t).innerText()).replace(/\s+/g, " ").trim(), close: () => ctx.close() };
  };
  const SETTINGS = `/projects/${id}/settings`;
  const INSTALL = "https://github.com/apps/coderabbitai/installations/new";
  const requiredSettings = async (g) => {
    const text = await g.txt("coderabbit-required-settings");
    return ["Global overrides", "workspace settings", "Review progress: on", "Automatic approvals: on",
      "Approve skipped reviews: off", "Allow author approval commands: off",
      "Tares cannot tell them apart"].every((part) => text.includes(part))
      && (await g.T("coderabbit-settings-help").getAttribute("href")) === "https://docs.coderabbit.ai/configuration/guides/enforce";
  };
  const pick = async (g, field, label) => { await g.T(field).click(); await g.p.getByRole("option", { name: label, exact: true }).click(); };
  const options = async (g, field) => {
    await g.T(field).click();
    const got = (await g.p.getByRole("option").allInnerTexts()).map((s) => s.trim());
    await g.p.keyboard.press("Escape");
    return got;
  };
  const eq = (label, got, want) => ck(label, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));
  const sideways = (p) => p.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const shot = (p, name) => (SHOTS ? p.screenshot({ path: path.join(SHOTS, name), fullPage: true }) : null);

  try {
    // ---- licensed, not connected: the lead is offered the Tares reviewer only
    {
      const g = await page(lee.json.secret, SETTINGS);
      await g.T("review-form").waitFor();
      eq("not connected yet: only the Tares reviewer is offered", await options(g, "review-pick"), ["As the workspace (Tares reviewer)", "Tares reviewer"]);
      ck("nothing to check for the Tares reviewer", (await g.T("review-check").count()) === 0);
      ck("nothing to save yet", await g.T("review-save").isDisabled());
      await g.close();
    }
    // ---- the admin connects it
    {
      const g = await page(ROOT, "/setup?step=review");
      await g.p.getByText("CodeRabbit", { exact: true }).first().waitFor();
      await g.p.getByRole("button", { name: /Connect/ }).first().click();
      await g.T("setup-form").waitFor();
      eq("the workspace form links to the official install page in another tab",
        [await g.T("coderabbit-install").getAttribute("href"), await g.T("coderabbit-install").getAttribute("target")], [INSTALL, "_blank"]);
      ck("the workspace guide explains repository access and billing", /only to the repositories.*organization owner.*trial or subscription/i.test(await g.txt("coderabbit-install-guide")));
      ck("workspace setup explains the four required settings and enforced overrides", await requiredSettings(g));
      ck("the form asks for no key", (await g.p.locator('[data-testid=setup-form] input[type="password"]').count()) === 0 && (await g.T("field-wait_minutes").count()) === 1);
      await g.T("test-connection").click();
      await g.T("test-line").waitFor();
      ck("the workspace's test with no GitHub credential fails and says what to add",
        (await g.txt("test-line")).startsWith("Failed. This workspace has no GitHub.com credential"), await g.txt("test-line"));
      await call(base, "POST", "/api/integrations/github", { name: "main", token: "ghp_not_a_real_token_0001" });
      await g.p.route("**/api/factory/integrations/review/test", (r) => r.fulfill({ status: 200, contentType: "application/json",
        body: JSON.stringify({ ok: false, state: "unverified", repos: [], message: "This workspace has a GitHub credential. That does not show that CodeRabbit reviews a repository: check each project's repositories in the project's Settings, under Review." }) }));
      await g.T("test-connection").click();
      await g.p.getByText("Not verified.").waitFor();
      ck("a credential alone reads Not verified, neither passed nor failed", /^Not verified\. This workspace has a GitHub credential/.test(await g.txt("test-line")), await g.txt("test-line"));
      await checkWords(g.p, ck, "setup: the CodeRabbit form");
      await shot(g.p, "setup-coderabbit-1440.png");
      await g.T("form-save").click();
      await g.T("setup-form").waitFor({ state: "detached" });
      const now = await call(base, "GET", "/api/factory/integrations");
      const review = now.json.slots.find((s) => s.slot === "review");
      ck("CodeRabbit is connected", review.connections.some((c) => c.name === "coderabbit"), JSON.stringify(review.connections));
      ck("and the Tares reviewer stays the default: no project changed reviewer", review.effective.integration === "tares"
        && (await call(base, "GET", `/api/projects/${id}/integrations/review`)).json.effective.integration === "tares", JSON.stringify(review.effective));
      await g.close();
    }
    // ---- the lead picks it, checks, saves
    {
      const g = await page(lee.json.secret, SETTINGS);
      await g.T("review-form").waitFor();
      await pick(g, "review-pick", "CodeRabbit");
      eq("project setup links to the official GitHub installation", [await g.T("coderabbit-install").getAttribute("href"),
        await g.T("coderabbit-install").getAttribute("target"), await g.T("coderabbit-install").getAttribute("rel")],
        [INSTALL, "_blank", "noopener noreferrer"]);
      ck("project setup explains the four required settings and enforced overrides", await requiredSettings(g));
      ck("the guide explains returning to check after a real review", (await g.txt("coderabbit-install-guide")).includes("return here and check repositories"));
      // A stand-in install page: verify the link without opening GitHub or granting access.
      await g.p.context().route(INSTALL, (r) => r.fulfill({ contentType: "text/html", body: "<h1>GitHub installation stand-in</h1>" }));
      const [install] = await Promise.all([g.p.context().waitForEvent("page"), g.T("coderabbit-install").click()]);
      await install.getByRole("heading", { name: "GitHub installation stand-in" }).waitFor();
      eq("the installation opens in a new tab", install.url(), INSTALL);
      await install.close();
      ck("opening installation does not save the reviewer", (await call(base, "GET", `/api/projects/${id}/integrations/review`)).json.choice === null);
      ck("a change says what it means for open pull requests", (await g.txt("review-change-note")).includes("needs the new reviewer's approval"));
      ck("the help says what a check does", (await g.txt("review-check-help")) === "Looks for reviews by CodeRabbit on this project's repositories. Nothing is saved by it.");
      const answers = [
        { ok: true, state: "reviewed", message: "one", repos: [{ repo: "acme/orders", state: "reviewed", message: "CodeRabbit approved pull request #3 on Dec 27, 2026. GitHub does not tell Tares whether the app is installed there now.", url: "https://github.com/acme/orders/pull/3" }] },
        { ok: false, state: "denied", message: "A recent review by CodeRabbit was seen on 1 of 4 repositories.", repos: [
          { repo: "acme/orders", state: "reviewed", message: "CodeRabbit approved pull request #3 on Dec 27, 2026. GitHub does not tell Tares whether the app is installed there now.", url: "" },
          { repo: "acme/web", state: "seen", message: "The CodeRabbit app had access to this repository at a commit of Dec 26, 2026, and Tares has seen no review by it. GitHub does not tell Tares whether the app is installed there now.", url: "" },
          { repo: "acme/api", state: "unverified", message: "Tares cannot tell whether CodeRabbit is installed here; GitHub shows no sign of it.", url: "" },
          { repo: "acme/a-repository-with-a-rather-long-name-for-a-phone", state: "denied", message: "GitHub answered 403: the credential lacks Checks: read.", url: "" }] }];
      let asked = [];
      await g.p.route(`**/api/projects/${id}/integrations/review/test`, (r) => { asked.push(r.request().postDataJSON()); return r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(answers[asked.length - 1]) }); });
      await g.T("review-check").click();
      await g.T("review-repo").waitFor();
      ck("a repository with a recent review reads review seen, with its pull request", /acme\/orders review seen CodeRabbit approved pull request #3/i.test(await g.txt("review-repo")), await g.txt("review-repo"));
      await g.T("review-check").click();
      await g.T("review-check-said").waitFor();
      eq("each repository has a state of its own, only one is a passed check, and none says ready or installed",
        await g.T("review-repo").evaluateAll((l) => l.map((e) => [e.dataset.state, e.querySelector("[data-tone]").textContent, e.querySelector("[data-tone]").dataset.tone])),
        [["reviewed", "review seen", "ready"], ["seen", "no review seen", "waiting"], ["unverified", "not verified", "waiting"], ["denied", "no access", "bad"]]);
      ck("installation guidance remains available after checking repositories", await g.T("coderabbit-install").isVisible());
      ck("a check saves nothing", (await call(base, "GET", `/api/projects/${id}/integrations/review`)).json.choice === null);
      await checkWords(g.p, ck, "settings: repositories checked");
      await shot(g.p, "review-checked-1440.png");
      await g.p.setViewportSize({ width: 390, height: 844 });
      ck("390: no sideways scroll", (await sideways(g.p)) <= 0, String(await sideways(g.p)));
      await shot(g.p, "review-checked-390.png");
      await g.p.setViewportSize({ width: 1440, height: 900 });
      await pick(g, "review-wait_minutes", "45");
      await g.T("review-save").click();
      await g.p.getByText("Reviewer saved.").first().waitFor();
      const c = (await call(base, "GET", `/api/projects/${id}/integrations/review`)).json;
      eq("the pick and the project's own wait are saved", [c.choice.name, c.choice.settings, c.effective.integration, c.effective.source],
        ["coderabbit", { wait_minutes: "45" }, "coderabbit", "project"]);
      await g.p.reload({ waitUntil: "load" });
      await g.T("review-form").waitFor();
      eq("it survives a reload", [(await g.txt("review-pick")), (await g.txt("review-wait_minutes")), await g.T("review-save").isDisabled()], ["CodeRabbit", "45", true]);

      // the cell refuses: said under the field, and what was picked stays
      await g.p.route(`**/api/projects/${id}/integrations/review`, (r) => (r.request().method() === "PUT"
        ? r.fulfill({ status: 422, contentType: "application/json", body: JSON.stringify({ detail: "'coderabbit' is not connected: connect it in the factory's integrations first" }) }) : r.continue()));
      await pick(g, "review-wait_minutes", "60");
      await g.T("review-save").click();
      await g.p.getByText("is not connected: connect it").waitFor();
      ck("a refusal shows, and the choice stays on the page", (await g.txt("review-wait_minutes")) === "60");
      await g.close();
    }
    // ---- another person reads it
    {
      const g = await page(kim.json.secret, SETTINGS);
      await g.T("review-now").waitFor();
      eq("another person sees who reviews, and nothing to change", [await g.txt("review-now"), await g.txt("review-who"), await g.T("review-form").count()],
        ["CodeRabbit, picked for this project.", "The project's lead or an admin can change it.", 0]);
      ck("a read-only viewer has no installation action", await g.T("coderabbit-install").count() === 0);
      eq("and the cell refuses them too", [(await call(base, "PUT", `/api/projects/${id}/integrations/review`, { name: "tares" }, kim.json.secret)).status,
        (await call(base, "DELETE", `/api/projects/${id}/integrations/review`, undefined, kim.json.secret)).status], [403, 403]);
      await g.close();
    }
    // ---- the licence ends: the pick is kept, and the page says who reviews now
    await stop();
    base = await start("none");
    {
      const g = await page(lee.json.secret, SETTINGS);
      await g.T("review-form").waitFor();
      ck("without the licence the page says the Tares reviewer steps in",
        (await g.txt("review-passed-over")) === "This project picked CodeRabbit, which needs an Enterprise licence. Tares reviewer reviews its pull requests until then.", await g.txt("review-passed-over"));
      ck("the pick shows as one that cannot be used, and cannot be saved again", (await g.txt("review-pick")) === "CodeRabbit (cannot be used now)" && await g.T("review-save").isDisabled());
      ck("the project shows no installation action without the licence", await g.T("coderabbit-install").count() === 0);
      await shot(g.p, "review-no-licence-1440.png");
      await pick(g, "review-pick", "As the workspace (Tares reviewer)");
      await g.T("review-save").click();
      await g.p.getByText("Reviewer saved.").first().waitFor();
      const c = (await call(base, "GET", `/api/projects/${id}/integrations/review`)).json;
      eq("the lead can go back to the workspace's reviewer", [c.choice, c.effective.integration], [null, "tares"]);
      ck("CodeRabbit is no longer offered", !(await options(g, "review-pick")).some((o) => o.startsWith("CodeRabbit")));
      await g.close();
    }
    await stop();
    base = await start("none", fs.mkdtempSync(path.join(os.tmpdir(), "tares-reviewer-e2e-")));
    {
      const g = await page(ROOT, "/setup?step=review");
      await g.p.getByText("Without it, CodeRabbit cannot be connected.", { exact: false }).first().waitFor();
      ck("no licence: the admin is told why, with no form to open", (await g.T("setup-form").count()) === 0);
      ck("setup shows no installation action without the licence", await g.T("coderabbit-install").count() === 0);
      eq("and the cell refuses the connection", (await call(base, "PUT", "/api/factory/integrations/review", { name: "coderabbit", settings: {} })).status, 402);
      await shot(g.p, "setup-no-licence-1440.png");
      await g.close();
    }
  } catch (e) {
    ck("no error on the way", false, e.stack);
  } finally {
    await browser.close();
    d.stop();
  }
  console.log(`\n${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})();
