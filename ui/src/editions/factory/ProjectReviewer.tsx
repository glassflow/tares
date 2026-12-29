import * as React from "react";

import { ApiError } from "../../api";
import { CodeRabbitInstall } from "./CodeRabbitInstall";
import { Button, Loading, Select, Skeleton, StatusLabel, toneOf, useToast } from "../../components/edition";
import {
  checkProjectRepos, clearProjectPick, effectiveIntegrations, pickIntegration, projectIntegration,
  type ProjectIntegration, type ProjectOption, type RepoCheck, type RepoCheckState, type SettingValue,
} from "./FactorySetup.api";

// Who reviews a project's pull requests (TR-1972), on the project's Settings: the workspace's reviewer or
// another connected one, picked by an admin or the project's lead. A reviewer outside Tares can be checked
// on the project's repositories: a connected workspace does not say that the tool reviews one of them. A check
// tells what the tool left there, never that it is installed now: GitHub does not tell Tares.

const NOT_REACHED = "Could not reach the workspace. Try again in a moment.";
const FOLLOW = "workspace-default";   // words-ok
const AS_WORKSPACE = "workspace-setting";   // words-ok

const STATES: Record<RepoCheckState, string> = {
  reviewed: "review seen",
  seen: "no review seen",
  unverified: "not verified",
  unreadable: "not read",
  denied: "no access",
  invalid: "cannot be checked",
};

const said = (err: unknown) => (err instanceof ApiError ? err.message : NOT_REACHED);

/** Why the project's own pick is passed over, in words. The Tares reviewer steps in then. */
function passedOver(d: ProjectIntegration, title: string): string {
  const now = `${d.effective.title} reviews its pull requests until then.`;
  if (d.effective.reason === "needs an enterprise licence") return `This project picked ${title}, which needs an Enterprise licence. ${now}`;
  if (d.effective.reason === "not connected") return `This project picked ${title}, which is not connected any more. ${now}`;
  if (d.effective.reason === "not installed") return `This project picked ${title}, which is not installed on this workspace. ${now}`;
  return "";
}

/** The reviewer the workspace uses when a project picks none. */
function workspaceTitle(d: ProjectIntegration): string {
  const name = d.connections.find((c) => c.default)?.name ?? "tares";
  return d.available.find((a) => a.name === name && a.allowed)?.title ?? d.available.find((a) => a.name === "tares")?.title ?? "Tares";
}

/** What the project may pick: licensed, and connected by an admin or built in. */
function options(d: ProjectIntegration): ProjectOption[] {
  return d.available.filter((a) => a.allowed && (a.settings_schema.length === 0 || d.connections.some((c) => c.name === a.name)));
}

function Checks({ repos }: { repos: RepoCheck[] }) {
  return (
    <ul className="m-0 grid list-none gap-3 p-0" data-testid="review-repos">
      {repos.map((r) => (
        <li key={r.repo} className="m-0 grid min-w-0 gap-1" data-testid="review-repo" data-state={r.state}>
          <span className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
            <span className="min-w-0 font-mono text-[13px] [overflow-wrap:anywhere]" data-user-text>{r.repo}</span>
            <StatusLabel tone={toneOf("repoCheck", r.state)}>{STATES[r.state]}</StatusLabel>
          </span>
          <span className="text-[13px] text-muted-foreground [overflow-wrap:anywhere]">
            {r.message}{" "}
            {r.url && <a href={r.url} target="_blank" rel="noopener noreferrer" className="text-foreground underline">Open on GitHub {"↗"}</a>}
          </span>
        </li>
      ))}
    </ul>
  );
}

function Form({ id, d, onSaved }: { id: string; d: ProjectIntegration; onSaved: (next: ProjectIntegration) => void }) {
  const { toast } = useToast();
  const [name, setName] = React.useState(d.choice?.name ?? FOLLOW);
  const [values, setValues] = React.useState<Record<string, SettingValue>>(d.choice?.settings ?? {});
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const [checking, setChecking] = React.useState(false);
  const [found, setFound] = React.useState<{ message: string; repos: RepoCheck[] } | null>(null);
  const asked = React.useRef(0);

  const list = options(d);
  const picked = list.find((a) => a.name === name);
  // a pick that cannot be used now stays in the list, so the field shows what is saved
  const lost = d.choice && !list.some((a) => a.name === d.choice?.name) ? d.choice.name : null;
  const titleOf = (n: string) => d.available.find((a) => a.name === n)?.title ?? n;
  const checked = picked ?? (name === FOLLOW ? d.available.find((a) => a.name === (d.connections.find((c) => c.default)?.name) && a.allowed) : undefined);
  const fields = (picked?.settings_schema ?? []).filter((f) => f.kind === "select");
  const settings = Object.fromEntries(fields.filter((f) => values[f.name]).map((f) => [f.name, values[f.name]]));
  const dirty = name !== (d.choice?.name ?? FOLLOW) || fields.some((f) => (values[f.name] ?? "") !== (d.choice?.settings[f.name] ?? ""));

  const forget = () => { asked.current += 1; setChecking(false); setFound(null); setError(""); };
  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      if (name === FOLLOW) {
        onSaved(await clearProjectPick(id, "review"));
      } else {
        onSaved(await pickIntegration(id, "review", name, settings));
      }
      toast("Reviewer saved.");
    } catch (err) {
      setError(said(err));
    } finally {
      setBusy(false);
    }
  };
  const check = async () => {
    if (!checked) return;
    const n = ++asked.current;
    setChecking(true);
    setFound(null);
    setError("");
    try {
      const r = await checkProjectRepos(id, "review", checked.name, settings);
      if (n === asked.current) setFound({ message: r.message, repos: r.repos ?? [] });
    } catch (err) {
      if (n === asked.current) setError(said(err));
    } finally {
      if (n === asked.current) setChecking(false);
    }
  };

  return (
    <form className="grid min-w-0 gap-3" noValidate onSubmit={save} data-testid="review-form">
      {d.effective.reason && d.choice && <p className="m-0 font-semibold" data-testid="review-passed-over">{passedOver(d, titleOf(d.choice.name))}</p>}
      <div className="grid min-w-0 max-w-[420px] gap-3">
        <Select label="Reviewer" value={name} disabled={busy} data-testid="review-pick" error={error || undefined}
                onValueChange={(v) => { setName(v); forget(); }}
                options={[
                  { value: FOLLOW, label: `As the workspace (${workspaceTitle(d)})` },
                  ...list.map((a) => ({ value: a.name, label: a.title })),
                  ...(lost ? [{ value: lost, label: `${titleOf(lost)} (cannot be used now)` }] : []),
                ]} />
        {fields.map((f) => (
          <Select key={f.name} label={f.label} hint={f.help} value={String(values[f.name] || AS_WORKSPACE)} disabled={busy} data-testid={`review-${f.name}`}
                  onValueChange={(v) => { setValues((x) => ({ ...x, [f.name]: v === AS_WORKSPACE ? "" : v })); setError(""); }}
                  options={[{ value: AS_WORKSPACE, label: "As the workspace" }, ...f.options.map((o) => ({ value: o, label: o }))]} />
        ))}
      </div>
      {dirty && name !== lost && (
        <p className="m-0 text-[13px] text-muted-foreground" data-testid="review-change-note">
          A change counts at once: a pull request that has not merged needs the new reviewer's approval.
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" busy={busy} disabled={busy || !dirty || name === lost} data-testid="review-save">Save reviewer</Button>
        {checked?.checks_repos && (
          <Button type="button" variant="secondary" busy={checking} disabled={busy} onClick={() => void check()} data-testid="review-check">Check repositories</Button>
        )}
      </div>
      {checked?.name === "coderabbit" && <CodeRabbitInstall project />}
      {checked?.checks_repos && !found && (
        <p className="m-0 text-[13px] text-muted-foreground" data-testid="review-check-help">
          Looks for reviews by {checked.title} on this project's repositories. Nothing is saved by it.
        </p>
      )}
      <div role="status" className="grid min-w-0 gap-3 empty:hidden">
        {found && (found.repos.length !== 1) && <p className="m-0" data-testid="review-check-said">{found.message}</p>}
        {found && found.repos.length > 0 && <Checks repos={found.repos} />}
      </div>
    </form>
  );
}

export function ProjectReviewer({ id, canEdit }: { id: string; canEdit: boolean }) {
  const [data, setData] = React.useState<ProjectIntegration | null>(null);
  const [now, setNow] = React.useState<{ title: string; own: boolean } | null>(null);
  const [error, setError] = React.useState("");
  const [saves, setSaves] = React.useState(0);
  React.useEffect(() => {
    let gone = false;
    const load = canEdit
      ? projectIntegration(id, "review").then((d) => { if (!gone) setData(d); })
      : effectiveIntegrations(id).then((r) => {
          const s = r.slots.find((x) => x.slot === "review");
          if (!gone && s) setNow({ title: s.title, own: s.source === "project" });
        });
    load.catch((err) => { if (!gone) setError(said(err)); });
    return () => { gone = true; };
  }, [id, canEdit]);

  if (error) return <p className="m-0 text-err" role="alert" data-testid="review-error">{error}</p>;
  if (canEdit ? !data : !now) return <Loading><Skeleton width={220} /></Loading>;
  return (
    <>
      <p className="m-0">Who has to approve a pull request of this project before it can merge.</p>
      {canEdit && data ? (
        <Form key={saves} id={id} d={data} onSaved={(next) => { setData(next); setSaves((n) => n + 1); }} />
      ) : now && (
        <>
          <p className="m-0" data-testid="review-now">{now.title}, {now.own ? "picked for this project" : "as the workspace"}.</p>
          <p className="m-0 text-muted-foreground" data-testid="review-who">The project's lead or an admin can change it.</p>
        </>
      )}
    </>
  );
}
