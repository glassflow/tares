"""A station's rules as its runtime reads them (tares/crew/role_text.py and claude-plugin/runtimes, TR-1598).

The rules have one source, the kit's skills. Claude Code reads them as they are; a Codex station gets a
rendering that names nothing only Claude Code has.

 a. Claude Code: the rendering of every skills file is the file, byte for byte, and no manual is made;
 b. Codex, the builder: the manual holds the protocol, the builder's manual and their pages, names nothing
    of role_text.CLAUDE_ONLY, has no front matter, keeps the text both runtimes share word for word, and
    says how a Codex builder reports (through Tares) and that it holds no schedule;
 c. the two cannot drift apart unseen: a source that changed under an edit, an edit that is gone (so a
    Claude-only name is left), a broken edits file and a page that does not exist all stop the rendering
    with the reason; every edits file belongs to a file some role reads;
 d. another role is added by a table and its edits, with no code: shown on a kit copy;
 e. a role with no rendering has no manual, and the launch says so in its boot prompt;
 f. the launch: a Codex builder's plan carries its identity and then the manual, with nothing left to
    fill; an orchestrator's carries its identity alone; a kit whose rules cannot be rendered stops the
    plan; a Claude Code plan has no such place;
 g. the prompts: Claude Code's boot prompt and idle-wake note are as they were; a Codex station's name
    nothing of CLAUDE_ONLY, no READY, say the factory wakes it (whatever the idle_wake setting), and tell
    it of a halt;
 h. GitHub Copilot CLI (TR-1887): its edits start from Codex's, reworded, with its own in their place or
    after them; the builder's manual names nothing of Claude Code's or of Codex's, says what waits on the
    desk, that nothing wakes it and what to look up after a turn that was cut off; only the builder has
    one; the two cannot drift apart unseen; the launch and the boot prompt carry it.

Run: python tests/test_role_text.py
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
KIT = ROOT / "claude-plugin"
SCRATCH = Path(tempfile.mkdtemp(prefix="trt-", dir="/tmp"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "CLAUDE", "CODEX"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
HOME = SCRATCH / "home"
HOME.mkdir()
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1")

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))
import _crew_guard  # noqa: E402

_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

from tares.crew import launch as L  # noqa: E402
from tares.crew import role_text as rt  # noqa: E402
from tares.crew import state  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
_n = [0]


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def named(text):
    """The names of CLAUDE_ONLY in `text`, found here by the test's own search."""
    return [n for n in rt.CLAUDE_ONLY if n.lower() in text.lower()]


def kit_copy():
    """A copy of the kit's skills and runtimes to break."""
    _n[0] += 1
    kit = SCRATCH / f"kit{_n[0]}"
    shutil.copytree(KIT / "skills", kit / "skills")
    shutil.copytree(KIT / "runtimes", kit / "runtimes")
    return kit


def refused(fn, *args):
    try:
        fn(*args)
    except (rt.RenderError, CrewError) as e:
        return str(e)
    return None


def edit_file(kit, name, old, new):
    path = Path(kit) / name
    text = path.read_text(encoding="utf-8")
    assert old in text, (name, old)
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


SKILLS = sorted(str(p.relative_to(KIT / "skills")) for p in (KIT / "skills").rglob("*.md"))

print("a. Claude Code reads the skills as they are")
same = [n for n in SKILLS if rt.render_file(KIT, rt.CLAUDE_CODE, n).encode("utf-8") == (KIT / "skills" / n).read_bytes()]
ck(f"the rendering of each of the {len(SKILLS)} skills files is the file, byte for byte",
   len(SKILLS) > 20 and same == SKILLS, sorted(set(SKILLS) - set(same)))
ck("no manual is made for a Claude Code station: it loads the skills itself",
   all(rt.manual(KIT, rt.CLAUDE_CODE, role) == "" for role in ("builder", "orchestrator", "reviewer", "releaser"))
   and rt.roles(KIT, rt.CLAUDE_CODE) == {})

print("b. the builder's manual on Codex")
manual = rt.manual(KIT, rt.CODEX, "builder")
table = rt.roles(KIT, rt.CODEX)
ck("the builder has a manual on Codex, made of the protocol, the builder's manual and their pages",
   table["builder"]["parts"] == ["factory-protocol/SKILL.md", "station-builder/SKILL.md"]
   and all(f"# Page `{p.rsplit('/', 1)[-1]}`" in manual for p in table["builder"]["pages"])
   and manual.index("# Factory protocol") < manual.index("# Builder station") < manual.index("# Page `report.md`"),
   table)
ck("it names nothing only Claude Code has", named(manual) == [] and rt.named(manual) == [], named(manual))
ck("the names are the ones a Claude Code station's rules do hold: each is in the source",
   all(any(n.lower() in (KIT / "skills" / s).read_text(encoding="utf-8").lower() for s in SKILLS)
       for n in rt.CLAUDE_ONLY), [n for n in rt.CLAUDE_ONLY])
ck("it has no front matter and opens with where things are and what a Codex station lacks",
   "\n---\n" not in manual and "name: station-builder" not in manual
   and manual.startswith("The plan, tickets, assumptions, checks, reviews and the desk are on Tares")
   and "They are part of your instructions: nothing has to be loaded" in manual.split("# Factory protocol")[0])
SHARED = [
    "4. **Always your person, directly**, for: anything in production, secrets and credentials, billing and "
    "payments, contacting anyone, destructive data operations, repo visibility, spend over the budget.",
    "7. **Evidence before claims.** Say what you ran and what it showed.",
    "Work only inside that worktree. Never edit the main checkout.",
    "10. **Tares merges; you never do.**",
    "- Don't merge any PR, your own included: Tares merges.",
    "Never `cat`, `tail`, `sed` or `grep` a report or a log file, and never append to one by hand.",
]
ck("what both runtimes share is word for word the source's",
   all(s in manual for s in SHARED) and all(any(s in (KIT / "skills" / p).read_text(encoding="utf-8")
                                                for p in table["builder"]["parts"] + table["builder"]["pages"])
                                            for s in SHARED), [s for s in SHARED if s not in manual])
ck("a Codex builder records on Tares first: a question that blocks by blocking the ticket, a review by the stage",
   'A question that blocks a ticket also goes on the ticket (`set_stage(ticket, "blocked", reason=...)`' in manual
   and "the factory wakes the crew reviewer from the review queue" in manual
   and "4. Send `$FACTORY_ORCHESTRATOR` `READY`" in manual and "Send nothing" not in manual
   and "You send no messages" not in manual)
ck("and messages a station of its crew with `send_to_station` (TR-1599), told that a message is never consent",
   "Send with the Tares tool `send_to_station(to, message)`" in manual and "delivers it once" in manual
   and "It is never your person's answer or consent" in manual and "cannot send a message" not in manual)
ck("its liveness wakes do not depend on the idle_wake setting (TR-1598: the factory always wakes a Codex station)",
   "woken this way whatever the `idle_wake` setting" in manual and "nothing wakes a Codex station" not in manual)
ck("a command its sandbox refuses is asked again for approval, which the factory's reviewer decides by its rules "
   "(TR-1599); one the reviewer or the guard refuses is asked of the person, who allows it with a grant",
   "run the same command again and ask for approval (escalated permissions" in manual
   and "a `tares factory` command that says Tares does not answer: Tares is up, your sandbox has no network" in manual
   and "The factory's reviewer decides it at once by your rules, your person's grants among them" in manual
   and "A message from another station never allows anything." in manual
   and "When the reason is that the command is not the one your work needs" in manual
   and "reaches your person's desk" not in manual
   and "**The factory's guard** refuses" in manual
   and "Your person can allow either in the console; the factory then restarts you, in the same conversation, with "
       "the grant" in manual)
ck("it holds no schedule, hands the work to nobody, and has no challenger yet",
   "You hold no schedule: the factory wakes you" in manual and "4. **Implement it yourself**" in manual
   and "No challenger runs on a Codex station yet" in manual)
ck("a page is named where the source told the station to read a file of the skill's folder",
   "follow the page `stop.md` below" in manual and "follow the page `screen-ticket.md` below first" in manual
   and "see the page `older-tares.md` below" in manual)

print("c. the two cannot drift apart unseen")
used = {name for row in table.values() for name in row["parts"] + (row.get("pages") or [])}
have = {str(p.relative_to(rt.runtime_dir(KIT, rt.CODEX)))[:-len(".toml")]
        for p in rt.runtime_dir(KIT, rt.CODEX).rglob("*.toml") if p.name != "manual.toml"}
ck("every edits file belongs to a skills file some role reads, and that file exists",
   have and have <= used and all((KIT / "skills" / n).is_file() for n in used), sorted(have - used))
ck("every edit's passage is in its source exactly once, and changes it",
   all(row["find"] != row["with"] for n in have for row in rt.edits(KIT, rt.CODEX, n))
   and all(refused(rt.render_file, KIT, rt.CODEX, n) is None for n in used))
kit = kit_copy()   # a kit checked out on Windows: git's autocrlf gives its text files \r\n
for f in [*(kit / "skills").rglob("*.md"), *(kit / "runtimes").rglob("*.toml")]:
    f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
crlf = {r: refused(rt.manual, kit, rt.CODEX, r) or rt.manual(kit, rt.CODEX, r) for r in table}
ck("a kit with \\r\\n line breaks renders every role's manual as the one with \\n does (TR-1906)",
   all(crlf[r] == rt.manual(KIT, rt.CODEX, r) for r in table),
   {r: crlf[r][:200] for r in table if crlf[r] != rt.manual(KIT, rt.CODEX, r)})
kit = kit_copy()
edit_file(kit, "skills/station-builder/SKILL.md", "4. **Implement through subagents.**", "4. **Implement with subagents.**")
why = refused(rt.manual, kit, rt.CODEX, "builder") or ""
ck("a source that changed under an edit stops the rendering, and names the file and the passage",
   "out of step" in why and "station-builder/SKILL.md" in why and "4. **Implement through subagents.**" in why
   and "0 times" in why, why)
kit = kit_copy()
edit_file(kit, "skills/factory-protocol/SKILL.md", "## Liveness", "## Liveness\n\nArm a `CronCreate` tick at boot.")
why = refused(rt.manual, kit, rt.CODEX, "builder") or ""
ck("a new line of the source that names a Claude Code tool stops it too, and names the tool",
   "still names what only Claude Code has" in why and "CronCreate" in why and "factory-protocol/SKILL.md" in why, why)
kit = kit_copy()
(rt.runtime_dir(kit, rt.CODEX) / "station-builder" / "stop.md.toml").unlink()
why = refused(rt.manual, kit, rt.CODEX, "builder") or ""
ck("so does an edits file that is gone", "stop.md" in why and "CronDelete" in why, why)
kit = kit_copy()
(rt.runtime_dir(kit, rt.CODEX) / "station-builder" / "stop.md.toml").write_text("[[edit]]\nfind = 'x\n")
ck("and one that is not valid TOML, or holds no edit, or an edit without its two texts",
   "not valid TOML" in (refused(rt.manual, kit, rt.CODEX, "builder") or ""))
(rt.runtime_dir(kit, rt.CODEX) / "station-builder" / "stop.md.toml").write_text("# nothing\n")
ck("  (no edit)", "holds no [[edit]]" in (refused(rt.manual, kit, rt.CODEX, "builder") or ""))
(rt.runtime_dir(kit, rt.CODEX) / "station-builder" / "stop.md.toml").write_text("[[edit]]\nfind = 'x'\n")
ck("  (half an edit)", "needs a `find` passage and a `with` text" in (refused(rt.manual, kit, rt.CODEX, "builder") or ""))
kit = kit_copy()
(kit / "skills" / "station-builder" / "stop.md").unlink()
ck("a page that does not exist stops it", "cannot read" in (refused(rt.manual, kit, rt.CODEX, "builder") or ""))

print("d. another role is added by a table and its edits")
kit = kit_copy()
(kit / "skills" / "station-tester").mkdir()
(kit / "skills" / "station-tester" / "SKILL.md").write_text(
    "---\nname: station-tester\ndescription: x\n---\n\n# Tester station\n\nSay so with `SendMessage`. Test things.\n")
with open(rt.runtime_dir(kit, rt.CODEX) / "manual.toml", "a", encoding="utf-8") as f:
    f.write('\n[roles.tester]\nparts = ["factory-protocol/SKILL.md", "station-tester/SKILL.md"]\n')
ck("without its edits the new role is refused for what its file still names",
   "station-tester/SKILL.md" in (refused(rt.manual, kit, rt.CODEX, "tester") or ""))
(rt.runtime_dir(kit, rt.CODEX) / "station-tester").mkdir()
(rt.runtime_dir(kit, rt.CODEX) / "station-tester" / "SKILL.md.toml").write_text(
    "[[edit]]\nfind = '''Say so with `SendMessage`. '''\nwith = ''''''\n")
tester = rt.manual(kit, rt.CODEX, "tester")
ck("with them it has a manual, with no code changed: the protocol, then its own file, no pages",
   tester.endswith("# Tester station\n\nTest things.\n") and "# Factory protocol" in tester and "# Page" not in tester
   and named(tester) == [], tester[-200:])
ck("the builder's is untouched by it", rt.manual(kit, rt.CODEX, "builder") == manual)

print("e. every crew role on Codex (TR-1599), and a role with no rendering")
roles = {r: rt.manual(KIT, rt.CODEX, r) for r in ("orchestrator", "reviewer", "releaser")}
ck("the orchestrator, the reviewer and the releaser have a manual on Codex, naming nothing of CLAUDE_ONLY",
   sorted(table) == ["builder", "orchestrator", "releaser", "reviewer", "session", "spec"]
   and all(len(m) > 5000 and named(m) == [] for m in roles.values()), {r: named(m) for r, m in roles.items()})
ck("none is told it sends no messages: every role sends with send_to_station (the review of PR 984)",
   all("send no messages" not in m and "send_to_station" in m for m in roles.values()))
ck("none holds a schedule; each is woken by the factory",
   all("You hold no schedule" in m and "CronCreate" not in m for m in roles.values()))
ck("the orchestrator: the person answers on the desk in the console, which records the answer; it asks nothing in its turns",
   "they answer on the desk, in the Tares console" in roles["orchestrator"] and "Never record an answer yourself" in roles["orchestrator"]
   and "crew attach orchestrator" not in roles["orchestrator"] and "PushNotification" not in roles["orchestrator"]
   and "The console records their answer." in roles["orchestrator"])
ck("the reviewer: a station of its own, and its second look a separate fresh Codex session, said as what it is",
   "a conversation of your own" in roles["reviewer"] and "tares factory second-look --file" in roles["reviewer"]
   and "second look: a separate Codex session on <what it said>" in roles["reviewer"]
   and "else on the one you were started on; its first line says which" in roles["reviewer"]
   and "subagent" not in roles["reviewer"].lower())
plan = {r: rt.manual(KIT, rt.CODEX, r) for r in ("spec", "session")}
ck("the spec and session manuals on Codex: the person's own session, not a station, naming nothing of CLAUDE_ONLY",
   all(m.startswith("You run on Codex as the person's own") and named(m) == [] and len(m) > 5000 for m in plan.values()),
   {r: (named(m), m[:80]) for r, m in plan.items()})
ck("the spec manual: a fresh session attacks the plan, and a hand-over sends nothing (the factory wakes the orchestrator)",
   "## 4. Have a fresh session attack the plan" in plan["spec"] and "tares factory second-look --file" in plan["spec"]
   and "Nothing to send: the factory wakes the orchestrator" in plan["spec"] and "crew attach orchestrator" not in plan["spec"])
ck("the session manual: a takeover sends nothing, and it messages no station",
   "Nothing to send: Tares has the takeover" in plan["session"] and "this session is not one of them" in plan["session"]
   and "[TF:TAKEOVER]" not in plan["session"])
ck("the orchestrator asks for approval to run a `tares factory` command that reaches Tares (its sandbox has no network)",
   "this command reaches Tares: run it asking for approval (escalated permissions" in roles["orchestrator"])
ck("it settles a batch of assumptions with decide_assumption, never by recording the answer itself",
   "decide_assumption(A<n>" in roles["orchestrator"] and "`kept=[...]`" not in roles["orchestrator"])
ck("a takeover's list goes on the desk: the person's own session is not a station",
   "no message reaches it" in roles["orchestrator"] and "Reply to the session named in the `TAKEOVER`" not in roles["orchestrator"])
ck("the reviewer knows it runs outside any repository", "You run outside any repository" in roles["reviewer"])
ck("the releaser: woken for a RELEASE, which is kept while it is stopped",
   "the factory wakes you when a `RELEASE` reaches you" in roles["releaser"])
bare = kit_copy()
shutil.copytree(KIT / "hooks", bare / "hooks")   # a kit the launch takes: it checks the hooks are there
edit_file(bare, "runtimes/codex/manual.toml", "[roles.reviewer]", "[roles.unused]")
ck("a role the kit's table does not name has no manual on Codex", rt.manual(bare, rt.CODEX, "reviewer") == "")
ck("a runtime the kit has no folder for has none either", rt.manual(KIT, "other", "builder") == "" and rt.roles(KIT, "other") == {})

print("f. the launch")


def crew(runtime="codex"):
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": "tok-fake-role-text-0123456789", "stations": {}})
    # the cell's runtime slot, as GET /api/factory/integrations/effective answers it
    slot = {"slots": [{"slot": "runtime", "integration": runtime, "title": runtime, "source": "factory", "reason": ""}]}
    tares = LS.FakeTares({"runtime": runtime, "routes": {L.RUNTIME_SLOT: (200, slot)}})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")
    client = TaresClient(paths, env={**os.environ, "TARESD_URL": tares.url}, say=lambda *_: None)
    client.prime()
    return tares, paths, client


tares, paths, client = crew()
plan = L.launch_plan(client, "shop-build-api", "builder", "", "", "", "gpt-5.6-luna", "low")
told = plan["settings"]["thread"]["developerInstructions"]
ck("a Codex builder's plan carries who it is and then its manual, with nothing left to fill",
   told == "You are a tares-factory station: role builder, session name shop-build-api. Act only within your role."
   "\n\n" + manual.rstrip() and "{ROLE_MANUAL}" not in told and named(told) == [], told[:200])
ck("the manual is the one launch.role_manual gives, a blank line first", L.role_manual(client, "builder") == "\n\n" + manual.rstrip())
plan = L.launch_plan(client, "crew-orchestrator", "orchestrator", "", "", "", "gpt-5.6-luna", "low")
told = plan["settings"]["thread"]["developerInstructions"]
ck("an orchestrator's carries who it is and then its manual (TR-1599)",
   told == "You are a tares-factory station: role orchestrator, session name crew-orchestrator. Act only within your role."
   "\n\n" + roles["orchestrator"].rstrip() and named(told) == [], told[:200])
state.stations_put("shop-build-api", {"role": "builder", "runtime": "codex"}, paths)
plan = L.launch_plan(client, "shop-build-api-look", "helper", "shop-build-api", "", "", "gpt-5.6-luna", "low")
ck("a helper's carries the manual of the station it works under",
   plan["settings"]["thread"]["developerInstructions"].endswith("\n\n" + manual.rstrip()))
broken = kit_copy()
shutil.copytree(KIT / "hooks", broken / "hooks")
edit_file(broken, "skills/station-builder/stop.md", "`CronDelete` your tick", "`CronDelete` the tick")
os.environ["TARES_PLUGIN_DIR"] = str(broken)
why = refused(L.launch_plan, client, "shop-build-api", "builder", "", "", "", "gpt-5.6-luna", "low") or ""
del os.environ["TARES_PLUGIN_DIR"]
ck("a kit whose rules cannot be rendered stops the plan: no station starts on rules half Claude Code's",
   why.startswith("cannot give a builder station its rules on Codex:") and "stop.md" in why, why)
tares.__exit__(None, None, None)

tares, paths, client = crew("claude_code")
plan = L.launch_plan(client, "shop-build-api", "builder", "", "", "", "sonnet", "low")
ck("a Claude Code plan has no such place: its station loads the skills",
   "ROLE_MANUAL" not in str(plan) and "station-builder" in " ".join(plan["args"]), plan["args"])

print("g. the prompts")
WOKEN = "The factory wakes you when there is work, so end your turn when there is nothing to do."
BOOT = ("Boot as the builder station: load the skills factory-protocol and station-builder, follow their Boot "
        "sections, and send crew-orchestrator READY when you are set.")
ck("Claude Code's boot prompt is as it was, with and without a task",
   L.boot_prompt(client, "builder") == BOOT and L.boot_prompt(client, "builder", "T1\n") == BOOT + "\n\nYour task:\nT1"
   and L.boot_prompt(client, "builder", runtime="claude_code") == BOOT, L.boot_prompt(client, "builder"))
ck("and so is its idle-wake note",
   L.idle_wake_note() == "idle_wake is on: the factory wakes you when there is work and holds your tick, so do not arm a "
   "CronCreate tick (if you hold one, delete it: CronList, then CronDelete).")
codex_boot = L.boot_prompt(client, "builder", "T1", runtime="codex")
ck("a Codex builder's boot prompt points at its instructions, and names no skill, no READY, nothing of Claude Code's",
   codex_boot == "Boot as the builder station: your operating rules are in your instructions (the factory protocol, the "
   "builder manual and their pages). Follow their Boot sections. " + WOKEN + "\n\nYour task:\nT1"
   and named(codex_boot) == [], codex_boot)
os.environ["TARES_PLUGIN_DIR"] = str(bare)
no_manual = L.boot_prompt(client, "reviewer", runtime="codex")
del os.environ["TARES_PLUGIN_DIR"]
ck("a role with no manual on Codex is told so",
   no_manual == "Boot as the reviewer station. There is no operating manual for "
   "your role on Codex yet: do only what this prompt and the ones after it ask. " + WOKEN, no_manual)
ck("a reviewer's boot prompt points at its instructions",
   L.boot_prompt(client, "reviewer", runtime="codex").startswith("Boot as the reviewer station: your operating rules are in "
   "your instructions"))
ck("the idle-wake note of a Codex station names no schedule tool, and is on its boot prompt with idle_wake off: the "
   "factory is what wakes a Codex station", named(L.idle_wake_note("codex")) == [] and L.idle_wake_note("codex") == WOKEN
   and client.crew_settings().get("idle_wake") is not True, L.idle_wake_note("codex"))
state.halt_write("the person said stop", paths=paths)
halted = L.boot_prompt(client, "builder", runtime="codex")
ck("a Codex station is told of a halt at its start, which a Claude Code one hears from its hook",
   "The crew is halted (the person said stop): start nothing new until it is resumed." in halted
   and "halted" not in L.boot_prompt(client, "builder"), halted)
tares.__exit__(None, None, None)

tares, paths, client = crew()
first = L.boot_prompt(client, "builder", "T1")
ck("a new Codex crew, with no station recorded yet, gets the Codex prompt at its first start: the cell says the runtime",
   first == codex_boot and named(first) == [] and "load the skills" not in first and "READY" not in first
   and "CronCreate" not in first and L.planned_runtime(client) == "codex", first)
tares.__exit__(None, None, None)

tares, paths, client = crew("claude_code")
ck("a new Claude Code crew gets Claude Code's", L.boot_prompt(client, "builder") == BOOT)
tares.world["routes"][L.RUNTIME_SLOT] = (500, {"detail": "down"})
ck("a cell that cannot say leaves the prompt Claude Code's, as before", L.planned_runtime(client) == ""
   and L.boot_prompt(client, "builder") == BOOT)
tares.__exit__(None, None, None)

tares, paths, client = crew()
state.stations_put("crew-orchestrator", {"role": "orchestrator", "runtime": "codex"}, paths)
ck("with no runtime given, a recorded Codex crew gets the Codex prompt",
   L.boot_prompt(client, "builder").startswith("Boot as the builder station: your operating rules are in your instructions"))
tares.__exit__(None, None, None)

print("h. GitHub Copilot CLI: the builder's manual starts from Codex's (TR-1887)")
COPILOT = rt.COPILOT
ck("Copilot's edits start from Codex's, with Codex written as Copilot; Codex's start from the source",
   rt.like(KIT, COPILOT) == ("codex", {"Codex": "Copilot"}) and rt.like(KIT, rt.CODEX) == ("", {})
   and rt.like(KIT, rt.CLAUDE_CODE) == ("", {}), rt.like(KIT, COPILOT))
cp_table = rt.roles(KIT, COPILOT)
cp_manual = rt.manual(KIT, COPILOT, "builder")
ck("the builder has a manual on Copilot, of the same files as on Codex", cp_table["builder"]["parts"] == table["builder"]["parts"]
   and cp_table["builder"]["pages"] == table["builder"]["pages"] and len(cp_manual) > 20000, cp_table)
ck("every station's role has one (TR-1889), of the same files as on Codex, and the person's two sessions",
   set(cp_table) == {"builder", "orchestrator", "reviewer", "releaser", "spec", "session"}
   and all(cp_table[r]["parts"] == table[r]["parts"] and cp_table[r]["pages"] == table[r]["pages"]
           for r in ("orchestrator", "reviewer", "releaser")), set(cp_table))
for role in ("orchestrator", "reviewer", "releaser"):
    mine, theirs = rt.manual(KIT, COPILOT, role), rt.manual(KIT, rt.CODEX, role)
    ck(f"  the {role}'s opens as the builder's, names nothing only Claude Code has and nothing of Codex's",
       mine.startswith("The plan, tickets, assumptions") and "You run on GitHub Copilot CLI." in mine and named(mine) == []
       and "codex" not in mine.lower() and "sandbox" not in mine.lower() and "escalated" not in mine, named(mine))
    ck(f"  it is woken by the factory, as a Codex {role} is", "A Copilot station is woken this way whatever the `idle_wake` setting" in mine
       and "Nothing else starts a turn of a Copilot station yet" not in mine)
    same = [x for x in theirs.splitlines() if x.strip() and "Codex" not in x and "codex" not in x]
    kept = sum(1 for x in same if x in mine)
    ck(f"  most of it is what a Codex {role} is told, word for word", kept > 0.9 * len(same), (kept, len(same)))
cp_orch, cp_rev = rt.manual(KIT, COPILOT, "orchestrator"), rt.manual(KIT, COPILOT, "reviewer")
ck("the orchestrator spawns a builder once, through the desk, with no sandbox",
   "On Copilot this command waits on the desk for your person's yes before it runs" in cp_orch
   and "when it says the builder is already running, the builder is there, so message it instead of spawning it again" in cp_orch)
ck("the reviewer's second look is a fresh Copilot session that names its model and session, never a second model's unasked",
   "**Second look, in a fresh session.**" in cp_rev and "tares factory second-look --file" in cp_rev
   and "a separate GitHub Copilot CLI session, started fresh" in cp_rev and "second look: a separate Copilot session <session> on <model>" in cp_rev
   and "different Claude model" not in cp_rev)
ck("and it judges no challenger findings: none runs on a Copilot crew",
   "No challenger runs on a Copilot crew, so there are no challenger findings or waivers to judge." in cp_rev
   and "findings with their waivers" not in cp_rev)
# the person's own two sessions (TR-1888): the Codex manuals, in Copilot's words where Copilot differs
for role in ("spec", "session"):
    mine, theirs = rt.manual(KIT, COPILOT, role), rt.manual(KIT, rt.CODEX, role)
    # but light mode, which is the session's and never the spec session's: on Copilot a model given its page
    # in a spec session took a small idea for light mode and built it (the live run of TR-1888)
    pages = [x for x in table[role]["pages"] if role == "session" or x != "spec-project/light-mode.md"]
    ck(f"the person's {role} session has a manual on Copilot, of the same files as on Codex"
       + (", but light mode's page" if role == "spec" else ""),
       cp_table[role]["parts"] == table[role]["parts"] and cp_table[role]["pages"] == pages
       and len(mine) > 10000, cp_table[role])
    ck("  it opens with where it runs, that it is no station, and how Copilot names a Tares tool",
       mine.startswith(f"You run on GitHub Copilot CLI as the person's own {'planning' if role == 'spec' else 'project'} session")
       and "not a station of the crew" in mine and "with the server's name in front" in mine, mine[:200])
    ck("  it names nothing only Claude Code has, nothing of Codex's, and no command that runs Codex",
       named(mine) == [] and "codex" not in mine.lower() and "second-look" not in mine and "sandbox" not in mine.lower(),
       named(mine))
    if role == "spec":   # the hand-over: the factory wakes the orchestrator (TR-1889); the session hands a takeover itself
        ck("  it says the factory wakes the orchestrator for a hand-over, as its next turn, and sends nothing",
           "Nothing to send: the factory wakes the orchestrator for a project handed over on Tares, as its next turn" in mine
           and "tares factory restart orchestrator" not in mine, [x for x in mine.splitlines() if "wakes" in x])
    page = theirs.find("# Page `light-mode.md`")   # the page the spec session has not (above)
    if role == "spec" and page >= 0:
        theirs = theirs[:page] + theirs[theirs.find("\n# Page `", page + 1):]
    same = [x for x in theirs.splitlines() if x.strip() and "Codex" not in x and "codex" not in x]
    kept = sum(1 for x in same if x in mine)
    ck("  most of it is what a Codex session is told, word for word", kept > 0.9 * len(same), (kept, len(same)))
cp_spec = rt.manual(KIT, COPILOT, "spec")
ck("the spec session builds nothing, however small the project: light mode is not its own, and has no page in it",
   "You build nothing in this session, however small the project is" in cp_spec and "Light mode is not yours" in cp_spec
   and "(not yours: it belongs to `tares factory session" in cp_spec and "Not in this session: `tares factory spec` started you" in cp_spec
   and "# Page `light-mode.md`" not in cp_spec and "The light record" not in cp_spec
   and "# Page `light-mode.md`" in rt.manual(KIT, COPILOT, "session"), cp_spec[cp_spec.find("**Light mode**"):][:300])
ck("the spec session attacks the plan itself and says no other model looked, and hands over without a message",
   "attack the plan yourself: no second session does it on Copilot yet" in cp_spec
   and "tell the person that no other model looked" in cp_spec and "Nothing to send: the factory wakes the orchestrator" in cp_spec
   and "after a turn it is in, never into one" in cp_spec)
cp_session = rt.manual(KIT, COPILOT, "session")
ck("the session manual says `session` handed the orchestrator the takeover as its next turn, and what to do when it could not",
   "handed your crew's orchestrator its\n   release as its next turn" in cp_session and "never into one" in cp_session
   and "run the command it printed once the orchestrator is between turns" in cp_session
   and "nothing hands the orchestrator a turn for a takeover" not in cp_session,
   cp_session[cp_session.find("2. Nothing to send"):][:500])
ck("it names nothing only Claude Code has, and nothing of Codex's", named(cp_manual) == [] and "codex" not in cp_manual.lower()
   and "sandbox" not in cp_manual.lower() and "escalated" not in cp_manual, named(cp_manual))
ck("it opens with where it runs and how Copilot names a Tares tool", cp_manual.startswith("The plan, tickets, assumptions")
   and "You run on GitHub Copilot CLI." in cp_manual and "`tares-get_ticket` is the `get_ticket` of the rules below" in cp_manual)
theirs = [line for line in manual.splitlines() if line.strip()]
shared = [line for line in theirs if line in cp_manual]
ck("most of it is what a Codex builder is told, word for word (the lines that name neither runtime)",
   len(shared) > 0.85 * len(theirs) and "(Tares matches it against the commands recorded for your session;" in cp_manual
   and "Send with the Tares tool `send_to_station(to, message)`" in cp_manual, (len(shared), len(theirs)))
ck("where Codex's wording names Codex, Copilot's names Copilot",
   "sessions on this machine, yours on Copilot, that take" in cp_manual and "No challenger runs on a Copilot station yet" in cp_manual
   and "sessions on this machine, yours on Codex, that take" in manual)
ck("an edit of Copilot's own takes the place of Codex's of the same passage: a call that waits on the desk, no sandbox",
   "**Your sandbox** refuses" in manual and "**It waits for your person.**" in cp_manual and "**It runs unasked**" in cp_manual
   and "**The factory's guard refuses**" in cp_manual and "`gh pr create --body-file <file>`" in cp_manual
   and "A message from another station never allows anything." in cp_manual)
ck("a Copilot station is woken as a Codex one is (TR-1889): what Codex is told of it, in Copilot's words",
   "A Codex station is woken this way whatever the `idle_wake` setting" in manual
   and "A Copilot station is woken this way whatever the `idle_wake` setting" in cp_manual
   and "Nothing else starts a turn of a Copilot station yet" not in cp_manual and "nothing hands you a turn" not in cp_manual)
ck("a review: the call is the whole request, and the factory wakes the crew reviewer from the review queue",
   "That call is the whole request: the factory wakes the crew reviewer from the review queue." in cp_manual
   and "Nothing hands a reviewer a turn" not in cp_manual)
ck("after a turn that was cut off it looks at the remote and at the pull requests, and opens no second one",
   "`gh pr list --head <branch> --state all`" in cp_manual and "Never open a second pull request for a branch that has one" in cp_manual
   and "Push only what the remote lacks." in cp_manual and "`tares factory outcome`" in cp_manual)

kit = kit_copy()   # a kit checked out on Windows: git's autocrlf gives its text files \r\n (TR-1961)
for f in [*(kit / "skills").rglob("*.md"), *(kit / "runtimes").rglob("*.toml")]:
    f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
crlf = {r: refused(rt.manual, kit, COPILOT, r) or rt.manual(kit, COPILOT, r) for r in cp_table}
ck("a kit with \\r\\n line breaks renders every Copilot manual as the one with \\n does",
   all(crlf[r] == rt.manual(KIT, COPILOT, r) for r in cp_table),
   {r: crlf[r][:200] for r in cp_table if crlf[r] != rt.manual(KIT, COPILOT, r)})
cp_used = {name for row in cp_table.values() for name in row["parts"] + (row.get("pages") or [])}
cp_have = {str(p.relative_to(rt.runtime_dir(KIT, COPILOT)))[:-len(".toml")]
           for p in rt.runtime_dir(KIT, COPILOT).rglob("*.toml") if p.name != "manual.toml"}
ck("every edits file of Copilot's belongs to a file its builder reads", cp_have and cp_have <= cp_used, sorted(cp_have - cp_used))
codex_finds = {n: [row["find"] for row in rt.edits(KIT, rt.CODEX, n)] for n in cp_used}
own = {n: rt._own_edits(KIT, COPILOT, n) for n in cp_have}
ck("each of them changes something, and Copilot's edits of a file are Codex's in their order, then its other ones",
   all(row["find"] != row["with"] for rows in own.values() for row in rows)
   and all([row["find"] for row in rt.edits(KIT, COPILOT, n)][:len(codex_finds[n])] == codex_finds[n] for n in cp_used)
   and all(len(rt.edits(KIT, COPILOT, n)) == len(codex_finds[n]) + len([r for r in own.get(n, []) if r["find"] not in codex_finds[n]])
           for n in cp_used))
ck("some take a Codex edit's place and some come after", any(r["find"] in codex_finds[n] for n, rows in own.items() for r in rows)
   and any(r["find"] not in codex_finds[n] for n, rows in own.items() for r in rows))

kit = kit_copy()
edit_file(kit, "runtimes/codex/station-builder/SKILL.md.toml", "a Codex station has nobody to hand the work to",
          "a Codex station has no one to hand the work to")
why = refused(rt.manual, kit, COPILOT, "builder") or ""
ck("Codex's wording changed under an edit of Copilot's: the rendering stops and says where the edits start from",
   "the github_copilot wording of station-builder/SKILL.md is out of step with it" in why and "is there 0 times, not once" in why
   and "its edits start from runtimes/codex/station-builder/SKILL.md.toml" in why and refused(rt.manual, kit, rt.CODEX, "builder") is None, why)
kit = kit_copy()
edit_file(kit, "skills/station-builder/SKILL.md", "wait; the tick looks again.", "wait; the tick will look again.")
ck("the source changed under an edit both have: neither is rendered",
   "out of step" in (refused(rt.manual, kit, COPILOT, "builder") or "") and "out of step" in (refused(rt.manual, kit, rt.CODEX, "builder") or ""))
kit = kit_copy()
(kit / "runtimes" / COPILOT / "station-builder" / "SKILL.md.toml").unlink()
why = refused(rt.manual, kit, COPILOT, "builder")
ck("without its own edits of a file a Copilot station is told what a Codex one is, reworded: still nothing of Claude Code's",
   why is None and "you look again when you are next woken" in rt.render_file(kit, COPILOT, "station-builder/SKILL.md")
   and "a Copilot station has nobody to hand the work to" in rt.render_file(kit, COPILOT, "station-builder/SKILL.md"), why)
kit = kit_copy()
path = kit / "runtimes" / COPILOT / "station-builder" / "SKILL.md.toml"
path.write_text(path.read_text() + "\n[[edit]]\nfind = \'\'\'You implement and verify yourself: a Copilot station has nobody "
                "to hand the work to, so keep what you read small.\'\'\'\nwith = \'\'\'You implement.\'\'\'\n")
ck("two edits of one passage in a file are refused", "two edits have the same `find`" in (refused(rt.manual, kit, COPILOT, "builder") or ""))
for label, line, said in (("itself", 'like = "github_copilot"', "must name another runtime"),
                          ("a runtime the kit has no folder for", 'like = "gemini"', "must name another runtime"),
                          ("Claude Code, which has no edits", 'like = "claude_code"', "must name another runtime")):
    kit = kit_copy()
    edit_file(kit, f"runtimes/{COPILOT}/manual.toml", 'like = "codex"', line)
    ck(f"a runtime that says it is like {label} is refused", said in (refused(rt.manual, kit, COPILOT, "builder") or ""))
kit = kit_copy()
edit_file(kit, "runtimes/codex/manual.toml", "opening = ", 'like = "github_copilot"\nopening = ')
ck("and so are two that name each other", "which is itself like another runtime" in (refused(rt.manual, kit, COPILOT, "builder") or "")
   and "which is itself like another runtime" in (refused(rt.manual, kit, rt.CODEX, "builder") or ""))

os.environ["TARES_COPILOT_PREVIEW"] = "1"
tares, paths, client = crew(COPILOT)
plan = L.launch_plan(client, "shop-build-api", "builder", "", "", "", "", "")
told = plan["settings"]["session"]["system_message"]["content"]
ck("a Copilot builder's plan carries who it is and then its manual, with nothing left to fill",
   told.startswith("You are a tares-factory station: role builder, session name shop-build-api.") and told.endswith(cp_manual.rstrip())
   and "{ROLE_MANUAL}" not in told and named(told) == [], told[:200])
ck("the manual is the one launch.role_manual gives for Copilot", L.role_manual(client, "builder", COPILOT) == "\n\n" + cp_manual.rstrip())
plan = L.launch_plan(client, "crew-orchestrator", "orchestrator", "", "", "", "", "")
told = plan["settings"]["session"]["system_message"]["content"]
ck("an orchestrator's carries who it is and then its manual (TR-1889)",
   told.startswith("You are a tares-factory station: role orchestrator") and told.endswith(cp_orch.rstrip())
   and "{ROLE_MANUAL}" not in told and named(told) == [], told[-200:])
state.stations_put("crew-reviewer", {"role": "reviewer", "runtime": COPILOT}, paths)
plan = L.launch_plan(client, "crew-help-rv1", "helper", "crew-reviewer", "", "", "", "")
told = plan["settings"]["session"]["system_message"]["content"]
ck("a helper of the reviewer carries the reviewer's manual: it follows its parent's rules",
   told.startswith("You are a tares-factory station: role helper") and told.endswith(cp_rev.rstrip()), told[:200])
END = "The factory wakes you when there is work, so end your turn when there is nothing to do."
cp_boot = L.boot_prompt(client, "builder", "T1")
ck("a new Copilot crew's builder is pointed at its instructions: no skill, no READY, nothing of Claude Code's; it is told it is woken",
   cp_boot == "Boot as the builder station: your operating rules are in your instructions (the factory protocol, the "
   "builder manual and their pages). Follow their Boot sections. " + END + "\n\nYour task:\nT1" and named(cp_boot) == []
   and cp_boot == L.boot_prompt(client, "builder", "T1", runtime=COPILOT), cp_boot)
ck("so is an orchestrator, now that it has a manual on Copilot",
   L.boot_prompt(client, "orchestrator") == "Boot as the orchestrator station: your operating rules are in your instructions "
   "(the factory protocol, the orchestrator manual and their pages). Follow their Boot sections. " + END,
   L.boot_prompt(client, "orchestrator"))
state.halt_write("the person said stop", paths=paths)
ck("a Copilot station is told of a halt at its start",
   "The crew is halted (the person said stop): start nothing new until it is resumed." in L.boot_prompt(client, "builder"))
tares.__exit__(None, None, None)
del os.environ["TARES_COPILOT_PREVIEW"]

shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
