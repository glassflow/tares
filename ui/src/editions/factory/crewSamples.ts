// Sample data for the Crew page, shown at /crew?sample=<name> when the browser has the sample flag
// (see sample.ts). It is invented: project-x, project-y, Alex, Kim. Each sample answers the tab's read
// (sampleLoad), an opened crew's (sampleOpened, by the crew's id), the person dropdown's (samplePeople),
// the Autonomy tab's (sampleAutonomy) and the Rules tab's (sampleRules). The Standup tab's are in standupSamples.ts.

import { githubUrl } from "../../githubUrl";
import type {
  CrewAutonomy, CrewBuilders, CrewLine, CrewMember, CrewOpened, CrewPage, CrewPeople, CrewPerson, CrewPlan, CrewProposal,
  CrewRules, HeldTicket, MemberDetail, MemberState,
} from "./FactoryCrew.api";

// the morning samples are the Standup tab's (standupSamples.ts); the other tabs show "busy" for them
export const SAMPLES = ["busy", "fold", "l3", "pace", "quiet", "noreading", "none", "many", "long", "team", "load", "err", "codex",
  "codexon", "codexteam",
  "morningoff", "morningemail", "morningself", "morningblocked"] as const;
export const isSample = (s: string | null): s is string => !!s && (SAMPLES as readonly string[]).includes(s);

const NOW = "2026-11-02T10:00:00+00:00";
const TEXT: Record<MemberState, (since: string) => string> = {
  working: () => "Working",
  idle: (s) => `Idle for ${s}`,
  "waiting for you": () => "Waiting for you",
  "not heard": (s) => `Not heard from in ${s}, last seen working`,
  ended: (s) => `Ended ${s} ago`,
};

let n = 0;
interface Spec {
  role?: string; state?: MemberState; since?: string; doing: string; heard?: string | null; mem?: number | null; helpers?: number;
  crew?: string; ticket?: HeldTicket | null;
}
const member = (s: Spec): CrewMember => {
  const state = s.state ?? "idle";
  const mem = s.mem === undefined ? 40 : s.mem;
  return {
    station: `sample-${++n}`, role_label: s.role ?? "Builder", state, state_text: TEXT[state](s.since ?? "8 minutes"),
    doing: s.doing, heard: s.heard === undefined ? "8 minutes ago" : s.heard, memory_pct: mem,
    memory_text: mem === null ? null : `Memory ${mem}% full`, helpers: s.helpers ?? 0, crew: s.crew ?? "c1",
    can_end: state === "not heard", ...(s.role ? {} : { ticket: s.ticket ?? null }),
  };
};

const LEAD = () => member({ role: "Orchestrator", state: "working", doing: "Handing out the tickets of project-x and answering the builders", heard: "12 seconds ago", mem: 82 });
const REVIEWER = () => member({ role: "Reviewer", state: "idle", since: "1 minute", doing: "Reviews every pull request, one project after another", heard: "1 minute ago", mem: 41 });
const RELEASER = () => member({ role: "Releaser", state: "idle", since: "2 hours", doing: "Ships a milestone once you say so", heard: "2 hours ago", mem: 22 });

const held = (project: string, ref: string, title: string, stage: HeldTicket["stage"], pr?: number): HeldTicket => ({
  ref, title, stage, href: `/projects/${project}/tickets/${ref}`, repo: `example-org/${project}`,
  pr: pr ? { number: pr, url: githubUrl(`example-org/${project}/pull/${pr}`) } : null,
});
const X = (): CrewMember[] => [
  member({ doing: "Waiting for the review of Edition routes and Settings", mem: 63,
           ticket: held("project-x", "T4", "Edition routes and Settings", "review", 212) }),
  member({ state: "working", doing: "Drawing the mocks for Reviews, Crew and Settings", heard: "1 minute ago", mem: 58, helpers: 1,
           ticket: held("project-x", "T7", "Mocks for Reviews, Crew and Settings", "doing") }),
  member({ state: "working", doing: "Building the shell for the second edition", heard: "just now", mem: 34,
           ticket: held("project-x", "T9", "The shell for the second edition", "doing", 215) }),
];
const Y = (): CrewMember[] => [
  member({ state: "not heard", since: "1 day", doing: "Wave 6: 100 articles, changes asked", heard: "1 day ago", mem: 88,
           ticket: held("project-y", "T6", "Wave 6: 100 articles", "changes", 88) }),
];
const group = (name: string, members: CrewMember[]): CrewBuilders => ({ project: { id: name, name }, members });

const PLAN: CrewPlan = {
  person: "local", title: "Your Claude plan", known: true, empty_text: null,
  limits: [
    { kind: "session", label: "Current 5 hours", pct: 1, resets: "21:50", resets_at: null, text: "1% used, resets 21:50" },
    { kind: "weekly_all", label: "This week", pct: 11, resets: "Friday", resets_at: null, text: "11% used, resets Friday" },
  ],
  by_project: [
    { name: "project-y", share_text: "72%", cost_text: "$44 at API prices" },
    { name: "project-x", share_text: "20%", cost_text: "$12 at API prices" },
    { name: "project-z", share_text: "8%", cost_text: "$5 at API prices" },
  ],
};

const PROPOSALS: CrewProposal[] = [
  { id: "p1", text: "Put the milestone check in the ticket before asking for review.", from: "the reviewer", when: "2 days ago",
    for: "For project-x", tickets: ["project-x T3", "project-x T5", "project-x T9"], project: { id: "project-x", name: "project-x" } },
  { id: "p2", text: "Never merge on a red check, even when the change looks small.", from: "the reviewer", when: "6 hours ago",
    for: "For every project", tickets: ["project-x T2", "project-y T4", "project-y T6", "project-z T1", "project-z T8", "project-x T11"], project: null },
];

const line = (l: Partial<CrewLine>): CrewLine => ({
  id: "c1", person: { id: "local", name: null }, machine: "", machine_shown: false, mine: true, name: "crew", ended: false,
  last_active: "Last active 12 seconds ago", last_seen: NOW, ...l,
});
const ME: CrewPerson[] = [{ id: "local", name: null, crews: 1, you: true }];
const TEAM: CrewPerson[] = [{ id: "p1", name: null, crews: 2, you: true }, { id: "p2", name: "Adam", crews: 1, you: false }];

const page = (p: Partial<CrewPage>): CrewPage => ({
  person: "local", mine: true, crews_total: 1, crews: [line({})], rules_open: PROPOSALS.length, pacing: null,
  plan: PLAN, now: NOW, ...p,
});

const opened = (o: Partial<CrewOpened>): CrewOpened => ({
  id: "c1", ended: false, summary: "Working, last heard 12 seconds ago", talk_to: LEAD(), reviewer: REVIEWER(), releaser: null,
  builders: [group("project-x", X()), group("project-y", Y())], all_quiet: false, can_end: false, now: NOW, ...o,
});

const LONG_DO = "Moving every answer article off the old docs template, checking each against the fact sheet and rewriting the ones that fail so a reader finds the same answer in the docs, in search and in an assistant";
const quiet = (m: CrewMember): CrewMember => ({
  ...m, state: "not heard", state_text: "Not heard from in 2 hours, last seen working", heard: "2 hours ago", can_end: true,
});

const MANY = () => ["project-a", "project-b", "project-c", "project-d"].map((p, i) => group(p, [
  member({ state: i % 2 ? "idle" : "working", since: `${i * 5 + 3} minutes`, doing: `Ticket title number ${i * 2 + 1}`, heard: `${i + 1} minutes ago`, mem: 30 + i * 15 }),
  member({ state: "working", doing: `Ticket title number ${i * 2 + 2}`, heard: "1 minute ago", mem: 50 + i * 10 }),
]));

const NONE = page({ crews_total: 0, crews: [], rules_open: 0, plan: null });

let current = "busy";

export function sampleLoad(name: string, crew = ""): Promise<CrewPage> {
  n = 0;
  current = name;
  switch (name) {
    case "load": return new Promise(() => undefined);
    case "err": return Promise.reject(new Error("sample failure"));
    case "none": return Promise.resolve(NONE);
    case "pace":
      return Promise.resolve(page({
        pacing: "Pacing: the 5-hour window is at 86%, so no new builder starts until 21:50.", rules_open: 0,
        plan: { ...PLAN, limits: [
          { kind: "session", label: "Current 5 hours", pct: 86, resets: "21:50", resets_at: null, text: "86% used, resets 21:50" },
          { kind: "weekly_all", label: "This week", pct: 61, resets: "Friday", resets_at: null, text: "61% used, resets Friday" },
        ] },
      }));
    case "quiet": return Promise.resolve(page({ crews: [line({ last_active: "Last active 2 hours ago" })], rules_open: 0 }));
    case "noreading":
      // a crew that has sent no plan reading yet: the heading and a line, then what it spent (TR-1857)
      return Promise.resolve(page({
        rules_open: 0,
        plan: { ...PLAN, known: false, limits: [], empty_text: "No Claude plan reading from this crew yet.",
                by_project: [{ name: "project-x", share_text: "100%", cost_text: "$3 at API prices" }] },
      }));
    case "team":
      // two people's crews with the same station names (TR-1223): the caller's runs, Adam's ended
      // every crew, of two people: no Claude plan section (TR-1857)
      return Promise.resolve(page({
        person: "all", mine: false, crews_total: 3, plan: null, open_crew: ["c1", "c2", "c3"].includes(crew) ? crew : null,
        crews: [
          line({ id: "c1", person: { id: "p1", name: "Ashish" }, machine: "ashish-mbp", machine_shown: true, name: "ashish-mbp" }),
          line({ id: "c2", person: { id: "p2", name: "Adam" }, machine: "adam-mbp", mine: false, ended: true, last_active: "Last active 1 hour ago" }),
          // the same person's crew from before the cell had a licence: no machine, ended two days ago
          line({ id: "c3", person: { id: "p1", name: "Ashish" }, machine: "", machine_shown: true, ended: true, last_active: "Last active 2 days ago" }),
        ],
      }));
    default: return Promise.resolve(page({})); // busy, fold, many
  }
}

/** An opened crew in the sample the page was loaded with. */
export function sampleOpened(id: string): Promise<CrewOpened> {
  const ended = (m: CrewMember): CrewMember => ({ ...m, state: "ended", state_text: "Ended 1 hour ago", doing: "Finished its work.",
    heard: "1 hour ago", memory_pct: null, memory_text: null, can_end: false });
  switch (current) {
    case "l3":
      return Promise.resolve(opened({
        reviewer: member({ role: "Reviewer", state: "waiting for you", doing: "4 reviewed pull requests wait for you to merge", heard: "3 minutes ago", mem: 41 }),
        releaser: RELEASER(), builders: [group("project-x", X().slice(0, 2))],
      }));
    case "pace": return Promise.resolve(opened({ builders: [group("project-x", X())] }));
    case "quiet":
      return Promise.resolve(opened({
        summary: "Not heard from in 2 hours, last seen working", talk_to: quiet(LEAD()), reviewer: quiet(REVIEWER()),
        builders: [group("project-x", X().slice(0, 2).map(quiet))], all_quiet: true, can_end: true,
      }));
    case "many": return Promise.resolve(opened({ builders: MANY() }));
    case "team":
      return Promise.resolve(id === "c1"
        ? opened({ id, builders: [group("factory-is-modular", X())] })
        : opened({ id, ended: true, summary: "Not running", talk_to: ended(LEAD()), reviewer: id === "c2" ? ended(REVIEWER()) : null, builders: [] }));
    case "long":
      return Promise.resolve(opened({
        builders: [group("customer-connectors-for-the-enterprise-edition-2026",
          [member({ state: "working", doing: LONG_DO, heard: "2 minutes ago", mem: 91 })])],
      }));
    default: return Promise.resolve(opened({}));
  }
}

/** The person dropdown in a sample: the reader's own by default, as the cell chooses. */
export function samplePeople(name: string, person: string): Promise<CrewPeople> {
  const people = name === "team" ? TEAM : name === "none" ? [{ ...ME[0], crews: 0 }] : ME;
  const total = name === "team" ? 3 : name === "none" ? 0 : 1;
  const chosen = person === "all" || people.some((p) => p.id === person) ? person : people[0].id;
  return Promise.resolve({ person: name === "team" && !person ? "all" : chosen, people, crews_total: total, now: NOW });
}

const autonomy = (a: Partial<CrewAutonomy>): CrewAutonomy => ({
  person: "local", whose: "mine", title: "Your autonomy", lead: "These apply to all your crews.", team_line: null, read_only: null,
  can_change: true, locked: { merge_on_its_own: null, second_check_off: null }, how_far: { value: "L4-ship", releases: false }, release_profile: false, releases_text: "No releases.",
  builders_max: 4, builders_text: "Up to 4 builders at once", challenger: false, pace: false,
  pace_text: "Pacing is off. The crew keeps starting builders whatever the plan has left.", now: NOW, ...a,
});

/** The Autonomy tab in a sample, for the person chosen. */
export function sampleAutonomy(name: string, person: string): Promise<CrewAutonomy> {
  if (name === "load") return new Promise(() => undefined);
  if (name === "err") return Promise.reject(new Error("sample failure"));
  // a factory whose crews start on Codex has no second check (TR-1853)
  if (name === "codex") return Promise.resolve(autonomy({ runtime: "codex", challenger_note: null }));
  if (name === "codexon") {
    return Promise.resolve(autonomy({ runtime: "codex", challenger: true,
      challenger_note: "On, but a Codex crew has no second check: the crew's reviewer is the only check before the merge gate. Turn it off, or keep it for a crew on Claude Code." }));
  }
  if (name === "codexteam") {
    return Promise.resolve(autonomy({ runtime: "codex", challenger: true, challenger_required: true,
      team_line: "The team allows up to merge. Yours can be stricter, not looser.",
      challenger_note: "Your team requires a second check of every commit, and a Codex crew has none, so yours does not start on Codex. Your team can use Claude Code to meet the requirement." }));
  }
  if (name === "l3") {
    return Promise.resolve(autonomy({
      how_far: { value: "L3-review", releases: true }, release_profile: true,
      releases_text: "The crew may ship a finished milestone when you say so.", challenger: true, pace: true,
      pace_text: "Pacing is on. The crew slows down before the plan's limits.",
    }));
  }
  if (name === "team" && person === "p2") {
    return Promise.resolve(autonomy({
      person: "p2", whose: "person", title: "Adam's autonomy", lead: "These apply to all of Adam's crews.",
      team_line: "The team allows up to merge. Theirs can be stricter, not looser.", read_only: "Only Adam can change these.",
      can_change: false, how_far: { value: "L3-review", releases: true }, releases_text: "Releases wait for you.",
    }));
  }
  // a fresh team: it set no autonomy, which is no limit, so neither choice is picked
  if (name === "team" && (person === "all" || !person)) {
    return Promise.resolve(autonomy({
      person: "all", whose: "team", title: "The team's ceiling",
      lead: "Every person's crews start from these settings. Who merges and the second check are the most any crew may do: a person can choose stricter, never looser. The rest is a default each person can change for their own crews.",
      how_far: { value: null, releases: true }, releases_text: "Releases wait for you.", builders_max: 3, builders_text: "Up to 3 builders at once",
    }));
  }
  if (name === "team") {
    // the team has each merge approved and requires the second check: those choices are off, and say why
    return Promise.resolve(autonomy({
      person: "p1", team_line: "The team allows up to merge. Yours can be stricter, not looser.",
      how_far: { value: "L3-review", releases: true }, releases_text: "Releases wait for you.", challenger: true,
      locked: { merge_on_its_own: "The team requires you to approve each merge.", second_check_off: "The team requires the second check." },
    }));
  }
  return Promise.resolve(autonomy({}));
}

/** The Rules tab in a sample. */
export function sampleRules(name: string): Promise<CrewRules> {
  if (name === "load") return new Promise(() => undefined);
  if (name === "err") return Promise.reject(new Error("sample failure"));
  const list: CrewProposal[] = name === "long"
    ? [{ id: "p1", from: "the reviewer", when: "2 days ago", for: "For every project", project: null,
         text: "When a change touches more than one repository, open the pull requests together and say in each one which other pull request has to merge first, so nobody merges half of a change." }]
    : ["none", "pace", "quiet"].includes(name) ? [] : PROPOSALS;
  return Promise.resolve({ rule_proposals: list, rules_href: "/docs?doc=sample-agents", now: NOW });
}

const SAMPLE_LOG = Array.from({ length: 120 }, (_, i) => `ok ${i + 1} - claude_update: frozen kit case ${i + 1}`).join("\n");

/** The member's session in a sample, as the fold shows it: a conversation (TR-1177). */
export function sampleDetail(): Promise<MemberDetail> {
  const at = (hm: string) => `2026-11-02T${hm}:00+00:00`;
  const tool = (id: string, hm: string, name: string, summary: string, input: unknown, output: string | null,
                ms: number | null, failed = false, more = false) => ({
    kind: "tool" as const, at: at(hm), id, name, summary, output, failed, ms, more,
    input: typeof input === "string" ? input : JSON.stringify(input, null, 2),   // a string: an input the list cut short
  });
  return Promise.resolve({
    attach: "tares factory crew attach project-x-build-m2",
    recent: [],
    conversation_from: 0,
    conversation: [
      { kind: "divider", at: at("09:40"), text: "Session started" },
      { kind: "asked", at: at("09:41"), from: "crew-orchestrator", quiet: false,
        text: "Take TR-1174: make cc_frozen_midround set its known difference aside. The working doc is in the ticket." },
      { kind: "said", at: at("09:43"),
        text: "The difference is the one skill file the frozen kit holds back on purpose. I'll teach the check to read the known list instead of counting it as a failure." },
      tool("t1", "09:44", "Edit", "tests/factory/claude_update_test.sh",
        { file_path: "tests/factory/claude_update_test.sh", old_string: "check cc_frozen_midround \\", new_string: "check cc_frozen_midround --known \"$KNOWN_DIFFS\" \\" },
        "- check cc_frozen_midround \\\n+ check cc_frozen_midround --known \"$KNOWN_DIFFS\" \\", 31),
      tool("t2", "09:46", "Bash", "Check the frozen kit",
        { command: "bash tests/factory/claude_update_test.sh", description: "Check the frozen kit", timeout: 600000 },
        "Exit code 1\nFAIL cc_frozen_midround: unknown flag --known\n111 passed, 1 failed", 92000, true),
      { kind: "said", at: at("09:46"), text: "The `check` helper doesn't take flags yet. Adding `--known` to it in `lib.sh`." },
      tool("t3", "09:47", "Edit", "tests/factory/lib.sh", { file_path: "tests/factory/lib.sh" }, "Updated tests/factory/lib.sh", 28),
      tool("t4", "09:48", "Bash", "bash tests/factory/claude_update_test.sh", { command: "bash tests/factory/claude_update_test.sh" },
        SAMPLE_LOG.slice(0, 400), 88000, false, true),
      tool("t5", "09:49", "Bash", "Write the notes for the reviewer",
        `{\n  "command": "cat > notes.md <<'EOF'\\n${"The known difference is listed in the output. ".repeat(80)}`, "", 40),
      tool("t9", "09:49", "Bash", "git push -u origin tr-1174", { command: "git push -u origin tr-1174" }, "branch 'tr-1174' set up to track 'origin/tr-1174'.", 2400),
      tool("t10", "09:49", "Read", "/w/shop/tests/factory/lib.sh · lines 10-14",
        { file_path: "/w/shop/tests/factory/lib.sh", offset: 10, limit: 5 },
        "10\tcheck() {\n11\t  local name=\"$1\"; shift\n12\t  local known=\"\"\n13\t  [ \"$1\" = --known ] && { known=\"$2\"; shift 2; }\n14\t  run_case \"$name\" \"$known\" \"$@\"", 12),
      tool("t11", "09:49", "Grep", "KNOWN_DIFFS in /w/shop",
        { pattern: "KNOWN_DIFFS", path: "/w/shop", output_mode: "count" },
        "/w/shop/tests/factory/claude_update_test.sh:3\n/w/shop/tests/factory/lib.sh:1\n\nFound 4 total occurrences across 2 files.", 30),
      tool("t12", "09:49", "Glob", "docs/**/*.md in /w/shop", { pattern: "docs/**/*.md", path: "/w/shop" }, "No files found", 9),
      tool("t13", "09:50", "WebFetch", "https://docs.glassflow.ai/tares", { url: "https://docs.glassflow.ai/tares", prompt: "Does the factory doc name the variable?" },
        "The page does not name the variable.", 1800),
      tool("t6", "09:50", "SendMessage", "PR #595 is ready.",
        { to: "crew-reviewer", message: "PR #595 is ready.\n\n- the check reads the **known** list\n- 112/112 on the frozen kit" },
        "{\"success\":true}", 120),
      { kind: "said", at: at("09:50"), text: "Opened #595 and asked the reviewer. 112/112 on the frozen kit, with the known difference listed in the output." },
      { kind: "asked", at: at("09:58"), from: "crew-reviewer", quiet: false,
        text: "Approved #595. One nit: name the variable KNOWN_DIFFERENCES so it matches the docs." },
      { kind: "divider", at: at("10:02"), text: "Memory compacted" },
      { kind: "asked", at: at("10:05"), from: "The factory", quiet: true,
        text: "Builder tick: follow the Tick section of your skill." },
      { kind: "said", at: at("10:06"), text: "Renaming it now." },
      tool("t7", "10:06", "TodoWrite", "2 of 4 done · Renaming the variable",
        { todos: [
          { content: "Teach the check to read the known list", status: "completed", activeForm: "Teaching the check" },
          { content: "Open the pull request", status: "completed", activeForm: "Opening the pull request" },
          { content: "Rename it to KNOWN_DIFFERENCES", status: "in_progress", activeForm: "Renaming the variable" },
          { content: "Ask the reviewer again", status: "pending", activeForm: "Asking the reviewer" },
        ] },
        "Todos have been modified successfully.", 4),
      tool("t8", "10:06", "Agent", "Find every use of the old name",
        { description: "Find every use of the old name", subagent_type: "Explore",
          prompt: "Search `tests/` and `docs/` for `KNOWN_DIFFS`. List each file and line.\n\nThoroughness: quick." },
        "## Found 2 places\n\n- **tests/factory/claude_update_test.sh**: line 41.\n- **tests/factory/lib.sh**: line 12.\n\nNothing in `docs/`.", 14000),
      { kind: "said", at: at("10:06"), text: "**Crew on the machine**\n- **Python is the only crew engine;** to check: `crew up` and `crew status`.\n- **Licence:** a crew stays one crew." },
      { kind: "said", at: at("10:07"), text: "Told the reviewer: pull request ready <b>not markup</b>" },
    ],
  });
}

/** One sample call's whole output. */
export function sampleToolOutput(id: string): Promise<string> {
  return Promise.resolve(id === "t4" ? SAMPLE_LOG : "");
}
