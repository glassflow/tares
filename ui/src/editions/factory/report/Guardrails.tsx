import { Link } from "react-router-dom";

import { EmptyState } from "../../../components/edition";
import { formatCount } from "../../../lib/number";
import { formatDayUTC, formatDistance, formatStampUTC } from "../../../lib/time";
import type { GuardFigures, GuardRow, GuardRuleCount, GuardrailsData, ReportData } from "../FactoryReport.api";
import { CAPTION, CELL, Figure, HEAD, LINK, NOTE, SUB, TABLE } from "./shared";

// Guardrails (TR-1682): how often work was stopped and by which rule, per week and per project, the
// rules that stopped the most, who waived a stop and why, and which crew member used which grant.
// All of it comes with the page's one read (tares/guardrail_log.py `section`). A row of a session the
// reader cannot read is counted, and the cell sends none of its text.

const count = (n: number, one: string, many: string) => `${formatCount(n)} ${n === 1 ? one : many}`;

const FIGURE_HEADS = ["Denials", "Denials by rule", "Waivers", "Grant uses", "Warnings"];
/** A command or a reason: raw text of a crew or a check, in a cell that stays readable. */
const RAW = "block min-w-[200px] [overflow-wrap:anywhere]";

function Rule({ rule }: { rule: string }) {
  return rule ? <span data-words-exempt>{rule}</span> : <>Rule not shown</>;
}

function Project({ row }: { row: { project: string; name: string } }) {
  return row.project
    ? <Link className={LINK} to={`/projects/${encodeURIComponent(row.project)}`}><span data-user-text>{row.name}</span></Link>
    : <>{row.name}</>;
}

function When({ at, now }: { at: string; now: number }) {
  return <span className="whitespace-nowrap" title={formatDistance(Date.parse(at), now)}>{formatStampUTC(at)}</span>;
}

/** A person's or a crew member's name, or what to say when none was kept. */
function Who({ name, hidden }: { name: string; hidden: boolean }) {
  if (name) return <span data-user-text>{name}</span>;
  return <span className="text-muted-foreground">{hidden ? "not shown" : "not recorded"}</span>;
}

/** What was stopped or allowed, or that the reader gets no text of it. */
function Action({ row }: { row: GuardRow }) {
  if (row.hidden) return <span className="block text-muted-foreground" data-hidden>Not shown: you cannot read its session.</span>;
  return row.action
    ? <span className={`${RAW} font-mono text-xs`} data-words-exempt data-action>{row.action}</span>
    : <span className="text-muted-foreground">not recorded</span>;
}

function ByRule({ rules }: { rules: GuardRuleCount[] }) {
  if (rules.length === 0) return <span className="text-muted-foreground">none</span>;
  return (
    <ul className="m-0 grid min-w-[180px] list-none gap-0.5 p-0">
      {rules.map((r) => (
        <li key={r.rule} className="m-0" data-by-rule={r.rule}><Rule rule={r.rule} />: {formatCount(r.denials)}</li>
      ))}
    </ul>
  );
}

function Figures({ f }: { f: GuardFigures & { rules: GuardRuleCount[] } }) {
  return (
    <>
      <td className={CELL} data-denials>{formatCount(f.denials)}</td>
      <td className={CELL}><ByRule rules={f.rules} /></td>
      <td className={CELL} data-waivers>{formatCount(f.waivers)}</td>
      <td className={CELL} data-grant-uses>{formatCount(f.grants)}</td>
      <td className={CELL} data-warnings>{formatCount(f.warnings)}</td>
    </>
  );
}

function Heads({ names }: { names: string[] }) {
  return <thead><tr>{names.map((h) => <th key={h} scope="col" className={HEAD}>{h}</th>)}</tr></thead>;
}

function Shown({ total, shown, what }: { total: number; shown: number; what: string }) {
  return total > shown
    ? <p className={NOTE}>Showing the newest {formatCount(shown)} of {formatCount(total)} {what}.</p>
    : null;
}

const COUNTED = [
  "A denial is a command or a step that the crew's own guard or a connected guardrail check refused, in the week it was refused (UTC). A connected check that refuses the same step again for the same reason counts once.",
  "A warning is a check that only warns: it stopped nothing and is not a denial.",
  "A waiver is a denial of a command that a grant later allowed for the same crew member, or a second check finding that was waived. It counts in the week of the waiver.",
  "Permission prompts and auto mode inside Claude Code are not counted. A permission that a grant opens only inside Claude Code is not counted as a grant use.",
  "Counts start when the crew's plugin is up to date.",
  "What belongs to a session you cannot read is counted, with its text left out.",
];

export function Guardrails({ data }: { data: ReportData }) {
  const d = data.sections.guardrails as GuardrailsData;
  const running = data.range.running_week;
  const now = Date.now();
  const t = d.totals;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6 pt-3 [overflow-wrap:anywhere]">
      {t.denials + t.waivers + t.grants + t.warnings === 0 ? (
        <EmptyState className="py-0" data-testid="guardrails-empty">No guardrail stopped or warned about anything, and no grant was used, in these weeks.</EmptyState>
      ) : (
        <>
          <p className="m-0 text-[15px]" data-testid="guardrails-totals">
            {[count(t.denials, "denial", "denials"), count(t.waivers, "waiver", "waivers"),
              count(t.grants, "grant use", "grant uses"), count(t.warnings, "warning", "warnings")].join(" · ")}
          </p>
          <Figure title="Guardrails per week" data-testid="guardrails-weeks">
            <table aria-label="Guardrails per week" className={TABLE}>
              <Heads names={["Week", ...FIGURE_HEADS]} />
              <tbody>
                {d.weeks.map((w) => (
                  <tr key={w.week} data-week={w.week}>
                    <th scope="row" className={CELL}>
                      <span className="whitespace-nowrap">{formatDayUTC(w.week)}</span>
                      {w.week === running && <span className={SUB}>so far</span>}
                    </th>
                    <Figures f={w} />
                  </tr>
                ))}
              </tbody>
            </table>
          </Figure>
          <Figure title="Guardrails per project and week" data-testid="guardrails-projects">
            <table aria-label="Guardrails per project and week" className={TABLE}>
              <Heads names={["Project and week", ...FIGURE_HEADS]} />
              {d.projects.map((p) => (
                <tbody key={p.project} data-project={p.project} className="border-0 border-b border-solid border-border last:border-b-0">
                  <tr data-total>
                    <th scope="row" className={`${CELL} min-w-[160px]`}>
                      <Project row={p} />
                      <span className={SUB}>all these weeks</span>
                    </th>
                    <Figures f={p} />
                  </tr>
                  {p.weeks.map((w) => (
                    <tr key={w.week} data-week={w.week}>
                      <th scope="row" className={`${CELL} pl-3 text-muted-foreground`}>
                        <span className="whitespace-nowrap">{formatDayUTC(w.week)}</span>
                      </th>
                      <Figures f={w} />
                    </tr>
                  ))}
                </tbody>
              ))}
            </table>
          </Figure>
          {d.rules.length > 0 && (
            <div className="grid min-w-0 gap-2" data-testid="guardrails-rules">
              <div className={CAPTION}>The rules that stopped the most</div>
              <ol className="m-0 grid list-none gap-3 p-0 text-[13px]">
                {d.rules.map((r) => (
                  <li key={r.rule} className="m-0 grid min-w-0 gap-0.5" data-rule={r.rule}>
                    <span><b><Rule rule={r.rule} /></b> · {count(r.denials, "denial", "denials")}</span>
                    <span className={SUB}>
                      Latest example: <When at={r.example.at} now={now} /> · <Project row={r.example} /> · <Who name={r.example.station} hidden={r.example.hidden} />
                    </span>
                    <Action row={r.example} />
                    {r.example.reason && <span className={SUB} data-words-exempt data-reason>{r.example.reason}</span>}
                  </li>
                ))}
              </ol>
            </div>
          )}
          {d.waivers.total > 0 && (
            <div className="grid min-w-0 gap-2">
              <Shown total={d.waivers.total} shown={d.waivers.rows.length} what="waivers" />
              <Figure title="Waivers" data-testid="guardrails-waivers">
                <table aria-label="Waivers" className={TABLE}>
                  <Heads names={["Waived", "Project and rule", "What was stopped", "Waived by", "Why"]} />
                  <tbody>
                    {d.waivers.rows.map((w, i) => (
                      <tr key={`${w.at}#${i}`} data-waiver>
                        <th scope="row" className={CELL}><When at={w.at} now={now} /></th>
                        <td className={`${CELL} min-w-[140px]`}>
                          <Project row={w} />
                          <span className={SUB}><Rule rule={w.rule} /></span>
                        </td>
                        <td className={CELL}>
                          <Action row={w} />
                          {w.station && <span className={SUB} data-user-text>{w.station}</span>}
                        </td>
                        <td className={CELL} data-by><Who name={w.by} hidden={w.hidden} /></td>
                        <td className={CELL} data-why>
                          {w.reason
                            ? <span className={RAW} data-words-exempt>{w.reason}</span>
                            : <span className="text-muted-foreground">{w.hidden ? "not shown" : "not recorded"}</span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </Figure>
            </div>
          )}
          {d.grants.total > 0 && (
            <div className="grid min-w-0 gap-2">
              <Shown total={d.grants.total} shown={d.grants.rows.length} what="grant uses" />
              <Figure title="Grants used" data-testid="guardrails-grants">
                <table aria-label="Grants used" className={TABLE}>
                  <Heads names={["Used", "Grant", "Crew member", "What it allowed", "Project and rule"]} />
                  <tbody>
                    {d.grants.rows.map((g, i) => (
                      <tr key={`${g.at}#${i}`} data-grant-use>
                        <th scope="row" className={CELL}><When at={g.at} now={now} /></th>
                        <td className={CELL} data-grant>
                          {g.words
                            ? <span className={RAW} data-words-exempt>{g.words}</span>
                            : <span className="text-muted-foreground">{g.hidden ? "not shown" : "not recorded"}</span>}
                        </td>
                        <td className={CELL} data-member><Who name={g.station} hidden={g.hidden} /></td>
                        <td className={CELL}><Action row={g} /></td>
                        <td className={`${CELL} min-w-[140px]`}>
                          <Project row={g} />
                          <span className={SUB}><Rule rule={g.rule} /></span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </Figure>
            </div>
          )}
        </>
      )}
      <div className="grid min-w-0 gap-1" data-testid="guardrails-counted">
        <div className={CAPTION}>How this is counted</div>
        {COUNTED.map((line) => <p key={line} className={NOTE}>{line}</p>)}
        <p className={NOTE}>
          Grants are added under <Link className={LINK} to="/settings?tab=allowed" data-testid="guardrails-grants-link">Settings, What you allowed</Link>.
        </p>
      </div>
    </div>
  );
}
