import { Component, useMemo, useState, type ReactNode } from "react";
import { useLocation } from "react-router-dom";

import {
  Banner,
  Button,
  Checkbox,
  Collapse,
  Dialog,
  EmptyState,
  Initials,
  Input,
  LinkTabs,
  tabAddress,
  LineChart,
  ListRow,
  ListSection,
  Loading,
  LoadingBlocks,
  Panel,
  ProgressBar,
  SearchSelect,
  Select,
  Skeleton,
  SkeletonLines,
  SkeletonRows,
  Sparkline,
  Stat,
  StatusDot,
  StatusLabel,
  STATUS_TONES,
  Switch,
  Tabs,
  Textarea,
  Toaster,
  useToast,
  WeekChart,
  type Tone,
} from "@/components/edition";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import LicenceNeeded from "@/components/LicenceNeeded";
import { applyTheme, currentTheme, type Theme } from "@/theme";
import { formatCount, formatDecimal } from "../../lib/number";
import { ageWords, HOUR } from "../../lib/time";

const TONES: Tone[] = ["working", "waiting", "ready", "done", "bad", "quiet"];

const SERVICES = [
  { value: "service-a", label: "service-a" },
  { value: "service-b", label: "service-b" },
  { value: "service-c", label: "service-c" },
];

const LONG =
  "service-a-eu-west-checkout-payment-gateway-retry-worker, a name long enough to wrap onto a second line instead of pushing the status off the screen";

const HOURS = Array.from({ length: 12 }, (_, i) => `2026-10-29T${String(i * 2).padStart(2, "0")}:00:00Z`);
const ERRORS = [2, 3, 2, 4, 3, 9, 14, 8, 5, 3, 2, 2];
const TRAFFIC = [8, 9, 8, 10, 9, 11, 12, 11, 10, 9, 9, 8];

// A fixture that is not a valid series: nulls, NaN, undefined and Infinity among real values, out of time order.
const DIRTY: [string, number][] = [
  [HOURS[3], 6],
  [HOURS[0], NaN],
  [HOURS[1], 2],
  [HOURS[2], null as unknown as number],
  [HOURS[4], undefined as unknown as number],
  [HOURS[5], 10],
  [HOURS[6], Infinity],
];
const DIRTY_SPARK = [1, NaN, 3, null, undefined, Infinity, 5] as unknown as number[];
const HUGE_COUNT = 200_000;
const MARKS = [
  { at: "2026-10-30T02:00:00Z", label: "Deploy of service-e" },
  { at: HOURS[8], label: "Deploy of service-b" },
  { at: HOURS[4], label: "Deploy of service-a" },
  { at: "2026-10-28T20:00:00Z", label: "Deploy of service-d" },
  { at: "2026-10-29T16:01:00Z", label: "Deploy of service-c" },
];

// Mondays; the last is the week still running.
const WEEKS = ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26", "2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23"];
const LONG_WEEKS = Array.from({ length: 26 }, (_, i) => new Date(Date.UTC(2026, 5, 1 + i * 7)).toISOString().slice(0, 10));

/** Shows a line instead of a blank page when a chart throws, so the e2e can name the chart that broke. */
class Guard extends Component<{ children: ReactNode; testid: string }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <div data-testid={this.props.testid}>This chart could not be drawn.</div> : this.props.children;
  }
}

/** A series far longer than a spread of arguments allows. */
function HugeCharts() {
  const base = Date.parse("2026-10-01T00:00:00Z");
  const { points, values } = useMemo(() => {
    const pts: [string, number][] = [];
    const vals: number[] = [];
    for (let i = 0; i < HUGE_COUNT; i++) {
      const v = 5 + 4 * Math.sin(i / 2000);
      pts.push([new Date(base + i * 60_000).toISOString(), v]);
      vals.push(i % 1000 === 0 ? NaN : v);
    }
    return { points: pts, values: vals };
  }, [base]);
  return (
    <div className="grid gap-4">
      <Guard testid="line-chart-huge-failed">
        <LineChart aria-label="A very long series for service-a" series={[{ label: "Errors", points }]} height={60} data-testid="line-chart-huge" />
      </Guard>
      <div className="w-40">
        <Guard testid="sparkline-huge-failed">
          <Sparkline points={values} aria-label="A very long series for service-b" data-testid="sparkline-huge" />
        </Guard>
      </div>
    </div>
  );
}

/** A link that is inert (disabled) must not run its own onClick or follow its href; a live one does. */
function LinkProbe() {
  const [inert, setInert] = useState(0);
  const [live, setLive] = useState(0);
  return (
    <div className="grid gap-2">
      <Row>
        <Button asChild variant="secondary" disabled data-testid="inert-link">
          <a href="#inert-followed" onClick={() => setInert((n) => n + 1)}>
            Inert link
          </a>
        </Button>
        <Button asChild variant="secondary" busy data-testid="busy-link">
          <a href="#busy-followed" onClick={() => setInert((n) => n + 1)}>
            Busy link
          </a>
        </Button>
        <Button asChild variant="secondary" data-testid="live-link">
          <a
            href="#live-followed"
            onClick={(e) => {
              e.preventDefault();
              setLive((n) => n + 1);
            }}
          >
            Live link
          </a>
        </Button>
      </Row>
      <div className="text-xs text-muted-foreground">
        <span data-testid="inert-clicks">Inert clicks: {inert}</span>, <span data-testid="live-clicks">live clicks: {live}</span>
      </div>
    </div>
  );
}

/** The section's name in the screenshot check (tests/visual): "List section and rows" is list-section-and-rows. */
const slug = (title: string) => title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

/** A SearchSelect with enough rows to search. */
function GallerySearchSelect() {
  const [v, setV] = useState("any");
  const options = [{ value: "any", label: "All projects" },
    ...["checkout-redesign", "billing-export", "search-relevance", "mobile-onboarding", "state-store", "software-second-brain", "pricing-page", "audit-log"]
      .map((n) => ({ value: n, label: n }))];
  return <SearchSelect label="Project" options={options} value={v} onValueChange={setV} searchLabel="Search projects" noMatch="No project matches." data-testid="search-select" />;
}

/** Link tabs kept in the address as ?gallery-tab=, the way a page keeps its own: the second one has a count
 *  and a badge, and a filter sits on the row's right. */
function GalleryLinkTabs() {
  const { search } = useLocation();
  const current = new URLSearchParams(search).get("gallery-tab") ?? "open";
  const to = (v: string) => tabAddress(search, v, { param: "gallery-tab", byDefault: "open" });
  return (
    <div className="grid gap-3">
      <LinkTabs label="Gallery tickets" current={current} data-testid="link-tabs"
                aside={<span className="text-xs text-muted-foreground" data-testid="link-tabs-aside">A filter the tabs follow</span>}
                items={[
                  { key: "open", label: "Open", to: to("open"), "data-testid": "link-tab-open" },
                  { key: "review", label: "In review", to: to("review"), count: 3, "data-testid": "link-tab-review",
                    badge: <span className="bg-brand px-[7px] py-px font-mono text-[11px] font-semibold text-brand-foreground" data-testid="link-tab-badge">1 waits</span> },
                  { key: "done", label: "Done", to: to("done"), count: 128, "data-testid": "link-tab-done" },
                ]} />
      <p className="m-0 text-sm" data-testid="link-tabs-panel">The {current} tickets.</p>
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="mb-10" data-gallery-section={slug(title)}>
      <h2 className="m-0! mb-3! text-base! text-foreground">{title}</h2>
      <div className="grid gap-4">{children}</div>
    </section>
  );
}

function Row({ children }: { children: React.ReactNode }) {
  return <div className="flex flex-wrap items-center gap-2">{children}</div>;
}

function Caption({ children }: { children: React.ReactNode }) {
  return <div className="font-mono text-[11px] uppercase tracking-[0.08em] text-muted-foreground">{children}</div>;
}

function Item({ name, tone, children }: { name: string; tone: Tone; children: React.ReactNode }) {
  return (
    <ListRow>
      <StatusDot tone={tone} label={tone} />
      <div className="min-w-0 flex-1 basis-64">
        <div className="font-medium">{name}</div>
        <div className="text-xs text-muted-foreground">{children}</div>
      </div>
      <StatusLabel tone={tone}>{tone}</StatusLabel>
    </ListRow>
  );
}

const MOVING_TONES: Tone[] = ["waiting", "working", "ready", "done"];

/** Motion (TR-1431 to TR-1436): what moves when something changes under the reader. */
function MotionDemo() {
  const [shown, setShown] = useState(false);
  const [rows, setRows] = useState(["service-a", "service-b", "service-c"]);
  const [step, setStep] = useState(0);
  const tone = MOVING_TONES[step % MOVING_TONES.length];
  return (
    <>
      <Caption>A banner that comes and goes: what is below it moves, it does not jump</Caption>
      <Row>
        <Button variant="secondary" onClick={() => setShown((v) => !v)} data-testid="collapse-toggle">
          {shown ? "Hide the banner" : "Show the banner"}
        </Button>
      </Row>
      <div className="grid gap-4" data-testid="collapse-stack">
        <Collapse data-testid="collapse">
          {shown && <Banner tone="warn" data-testid="collapse-banner">GitHub needs to be reconnected.</Banner>}
        </Collapse>
        <p className="m-0 text-sm text-muted-foreground" data-testid="collapse-below">This line sits below the banner.</p>
      </div>
      <Caption>Rows that come or change places glide there</Caption>
      <Row>
        <Button variant="secondary" data-testid="moving-add"
                onClick={() => setRows((r) => [...r, `service-${String.fromCharCode(97 + r.length)}`])}>Add a row</Button>
        <Button variant="secondary" data-testid="moving-shuffle"
                onClick={() => setRows((r) => [r[r.length - 1], ...r.slice(0, -1)])}>Move the last to the top</Button>
      </Row>
      <ListSection title="Moving rows" data-testid="moving-list">
        {rows.map((r) => <ListRow key={r} data-testid="moving-row">{r}</ListRow>)}
      </ListSection>
      <Caption>A status that changes washes once</Caption>
      <Row>
        <StatusLabel tone={tone} data-testid="status-changing">{tone}</StatusLabel>
        <Button variant="secondary" onClick={() => setStep((n) => n + 1)} data-testid="status-next">Move it on</Button>
      </Row>
    </>
  );
}

/** /dev/components: the component library on one page. Linked from no menu. */
export default function Components() {
  const [theme, setTheme] = useState<Theme>(currentTheme());
  const [pct, setPct] = useState(40);
  const [alerts, setAlerts] = useState(true);
  const { toast } = useToast();

  function pick(t: Theme) {
    applyTheme(t);
    setTheme(t);
  }

  return (
    <div className="mx-auto w-full max-w-3xl p-6 text-foreground" data-testid="dev-components">
      <div className="mb-8 flex items-center justify-between gap-4">
        <h1 className="m-0!">Components</h1>
        <div className="flex gap-2" data-testid="theme-switch">
          <Button size="md" variant={theme === "light" ? "primary" : "secondary"} onClick={() => pick("light")} data-testid="theme-light">
            Light
          </Button>
          <Button size="md" variant={theme === "dark" ? "primary" : "secondary"} onClick={() => pick("dark")} data-testid="theme-dark">
            Dark
          </Button>
        </div>
      </div>

      <Section title="Button">
        <Row>
          <Button data-testid="btn-primary">Primary</Button>
          <Button variant="secondary" data-testid="btn-secondary">
            Secondary
          </Button>
          <Button variant="quiet" data-testid="btn-quiet">
            Quiet
          </Button>
        </Row>
        <Row>
          <Button size="lg">Large primary</Button>
          <Button size="lg" variant="secondary">
            Large secondary
          </Button>
          <Button size="lg" variant="quiet">
            Large quiet
          </Button>
        </Row>
        <Row>
          <Button disabled>Disabled</Button>
          <Button variant="secondary" disabled>
            Disabled
          </Button>
          <Button variant="quiet" disabled>
            Disabled
          </Button>
          <Button busy>Saving</Button>
          <Button variant="secondary" busy>
            Saving
          </Button>
        </Row>
        <Row>
          <Button asChild>
            <a href="#links">Link as button</a>
          </Button>
          <Button asChild variant="secondary">
            <a href="#links">Link as secondary</a>
          </Button>
          <Button asChild variant="quiet">
            <a href="#links">Link as quiet</a>
          </Button>
          <Button asChild variant="secondary" disabled>
            <a href="#links">Disabled link</a>
          </Button>
        </Row>
      </Section>

      <Section title="List section and rows">
        <ListSection title="Services" aside={<a href="#all">View all</a>} data-testid="list-section">
          <Item name="service-a" tone="working">
            Checking error rates, 17 seconds ago
          </Item>
          <Item name="service-b" tone="waiting">
            Waiting on Kim for 6 days
          </Item>
          <Item name="service-c" tone="bad">
            Error rate above the limit for 8 minutes
          </Item>
          <ListRow to="/dev/components">
            <Initials name="Alex Kim" />
            <div className="min-w-0 flex-1 basis-64">Router link row: opens this page again</div>
          </ListRow>
          <ListRow as="a" href="#row-link">
            <div className="min-w-0 flex-1 basis-64">Plain link row</div>
          </ListRow>
          <Item name={LONG} tone="ready">
            Long text wraps inside the row
          </Item>
        </ListSection>

        <ListSection title="Many rows" aside="12 of 12">
          {Array.from({ length: 12 }, (_, i) => (
            <Item key={i} name={`project-${i + 1}`} tone={TONES[i % TONES.length]}>
              Updated {ageWords((i + 1) * HOUR)}
            </Item>
          ))}
        </ListSection>

        <ListSection title="Empty">
          <EmptyState title="No services yet">Connect your monitoring to see services here.</EmptyState>
        </ListSection>

        <ListSection title="Loading">
          <SkeletonRows count={3} />
        </ListSection>
      </Section>

      <Section title="Panel">
        <Panel title="Settings" action={<Button variant="secondary">Edit</Button>} data-testid="panel">
          Alerts for project-x go to #oncall.
        </Panel>
        <Panel>A panel with no title or action.</Panel>
        <Panel title={LONG} action={<Button variant="quiet">Hide</Button>}>
          {LONG}
        </Panel>
      </Section>

      <Section title="Tabs">
        <Tabs
          aria-label="service-a details"
          data-testid="tabs"
          items={[
            { value: "logs", label: "Logs", content: "Recent log lines for service-a." },
            { value: "metrics", label: "Metrics", content: "Request rate and latency for service-a." },
            { value: "deploys", label: "Deploys", content: "Last deploys of service-a." },
            { value: "off", label: "Disabled", content: "Not reachable.", disabled: true },
          ]}
        />
        <Tabs
          aria-label="Many tabs"
          items={Array.from({ length: 10 }, (_, i) => ({
            value: `t${i}`,
            label: `Environment ${i + 1}`,
            content: `Content of environment ${i + 1}.`,
          }))}
        />
      </Section>

      <Section title="Link tabs">
        <GalleryLinkTabs />
      </Section>

      <Section title="Dialog">
        <Row>
          <Dialog
            trigger={<Button variant="secondary" data-testid="dialog-open">Open dialog</Button>}
            title="Archive project-x"
            description="The project stops running. You can restore it later."
            data-testid="dialog"
            footer={
              <>
                <Button>Archive</Button>
              </>
            }
          />
          <Dialog
            trigger={<Button variant="secondary">Dialog with a form</Button>}
            title="Rename project-x"
            description="The new name shows everywhere the project is listed."
            footer={<Button>Save</Button>}
          >
            <Input label="Name" hint="Letters, numbers and dashes." defaultValue="project-x" />
          </Dialog>
          <Dialog
            trigger={<Button variant="secondary">Long dialog</Button>}
            title="Notes for service-a"
            description="Scrolls inside the dialog when it is taller than the screen."
          >
            {Array.from({ length: 12 }, (_, i) => (
              <p key={i} className="m-0 text-sm">
                Note {i + 1}: {LONG}
              </p>
            ))}
          </Dialog>
        </Row>
      </Section>

      <Section title="Empty state">
        <Panel>
          <EmptyState title="Nothing here yet" action={<Button>Add a connection</Button>} data-testid="empty-state">
            Connect GitHub to see pull requests.
          </EmptyState>
        </Panel>
        <Panel>
          <EmptyState title="No incidents">service-a has had none in the last 30 days.</EmptyState>
        </Panel>
        <Caption>Without a title: a line, for a section that has nothing yet</Caption>
        <ListSection title="Pull requests">
          <EmptyState className="px-4" data-testid="empty-line">No pull requests yet. Each one the crew opens for a ticket shows here.</EmptyState>
        </ListSection>
      </Section>

      <Section title="Stat">
        <div className="grid grid-cols-2 gap-6 sm:grid-cols-4">
          <Stat label="Open PRs" value="12" note="3 waiting on review" data-testid="stat" />
          <Stat label="Error rate" value="0.4%" />
          <Stat label="A label that is rather long for one cell" value="1,284,903" note="Counted since Monday, a long note that wraps" />
          <Stat label="Sessions" value="0" />
        </div>
      </Section>

      <Section title="Progress bar">
        <ProgressBar value={pct} aria-label="Tickets done" data-testid="progress" />
        <Row>
          <Button size="md" variant="secondary" onClick={() => setPct((p) => Math.max(0, p - 20))}>
            Less
          </Button>
          <Button size="md" variant="secondary" onClick={() => setPct((p) => Math.min(100, p + 20))}>
            More
          </Button>
        </Row>
        <Caption>Empty, with blocked, full</Caption>
        <ProgressBar value={0} aria-label="Nothing done" />
        <ProgressBar value={45} blocked={20} aria-label="Done and blocked" />
        <ProgressBar value={100} aria-label="All done" />
      </Section>

      <Section title="Initials">
        <Row>
          <Initials name="Alex Kim" data-testid="initials" />
          <Initials name="alex.kim@example.dev" />
          <Initials name="Kim" />
          <Initials name="Alexandra Maria Konstantinopoulos" />
        </Row>
      </Section>

      <Section title="Status label and dot">
        {TONES.map((t) => (
          <Row key={t}>
            <StatusDot tone={t} label={t} />
            <StatusLabel tone={t} data-testid={t === "working" ? "status-label" : undefined}>
              {t}
            </StatusLabel>
          </Row>
        ))}
      </Section>

      <Section title="Every status, by where it shows">
        <div className="grid gap-3" data-testid="status-every">
          {Object.entries(STATUS_TONES).map(([domain, table]) => (
            <div key={domain} className="grid gap-1.5 md:grid-cols-[120px_1fr] md:items-baseline">
              <span className="font-mono text-xs text-muted-foreground">{domain}</span>
              <div className="flex flex-wrap gap-x-4 gap-y-2">
                {Object.entries(table).map(([status, tone]) => (
                  <span key={status} className="inline-flex items-center gap-1.5">
                    <StatusDot tone={tone} />
                    <StatusLabel tone={tone} data-domain={domain} data-status={status}>{status.replace(/_/g, " ")}</StatusLabel>
                  </span>
                ))}
              </div>
            </div>
          ))}
        </div>
      </Section>

      <Section title="Skeleton">
        <div className="grid gap-2" data-testid="skeleton">
          <Skeleton width="33%" />
          <Skeleton />
          <Skeleton width="66%" />
          <Skeleton width={96} height={36} />
        </div>
        <Panel>
          <SkeletonRows count={2} />
        </Panel>
        <Caption>Lines: a title and a sentence or two</Caption>
        <SkeletonLines widths={["30%", "75%", "50%"]} />
      </Section>

      <Section title="Loading">
        <Caption>A list page that is loading</Caption>
        <LoadingBlocks count={2} data-testid="loading-blocks" />
        <Caption>A page-shaped one: Skeletons inside Loading, arranged as the page will be</Caption>
        <Loading className="grid gap-4 md:grid-cols-[200px_1fr]" data-testid="loading">
          <SkeletonLines widths={["70%", "50%", "60%"]} className="border border-border bg-card p-3" />
          <div className="grid gap-3 border border-border bg-card p-4">
            <Skeleton width="40%" height={20} />
            <SkeletonLines widths={["90%", "80%", "55%"]} />
          </div>
        </Loading>
      </Section>

      <Section title="Form controls">
        <Input label="Project name" hint="Letters, numbers and dashes." placeholder="project-x" data-testid="input" />
        <Input label="Webhook address" hint="Where alerts are sent." error="That address does not look right." defaultValue="not an address" />
        <Input label="Locked" hint="Set by your admin." value="service-a" disabled readOnly />
        <Textarea label="Instructions" hint="What should the agent do?" placeholder="Watch service-a and tell #oncall." data-testid="textarea" />
        <Textarea label="Notes" error="Keep it under 500 characters." defaultValue={LONG} />
        <Select label="Service" hint="The service to watch." options={SERVICES} defaultValue="service-a" data-testid="select" />
        <Select label="Owner" options={SERVICES} placeholder="Pick a service" error="Pick one to continue." />
        <Select label="Locked service" options={SERVICES} defaultValue="service-b" disabled />
        <GallerySearchSelect />
        <Switch label="Notify me" hint="One message a day, at most." defaultChecked data-testid="switch" />
        <Switch label="Weekly summary" error="Connect Slack first." />
        <Switch label="Paused" disabled />
        <Checkbox label="Include drafts" hint="Drafts show up in the list." defaultChecked data-testid="checkbox" />
        <Checkbox label="Some repos" checked="indeterminate" onCheckedChange={() => {}} />
        <Checkbox label="I understand the project stops" error="Tick this to continue." />
        <Checkbox label="Not available" disabled />
      </Section>

      <Section title="Controls marked invalid by the caller">
        <Caption>Each has aria-invalid and no error text</Caption>
        <Input label="Probe input" aria-invalid data-testid="probe-input" />
        <Textarea label="Probe textarea" aria-invalid data-testid="probe-textarea" />
        <Select label="Probe select" options={SERVICES} aria-invalid data-testid="probe-select" />
        <Switch label="Probe switch" aria-invalid data-testid="probe-switch" />
        <Checkbox label="Probe checkbox" aria-invalid data-testid="probe-checkbox" />
        <LinkProbe />
      </Section>

      <Section title="Banner">
        <Banner data-testid="banner">Your changes are saved for project-x.</Banner>
        <Banner tone="warn" action={<Button variant="secondary">Reconnect</Button>}>
          GitHub needs to be reconnected.
        </Banner>
        <Banner tone="error" action={<Button variant="secondary">Try again</Button>}>
          Could not refresh service-a.
        </Banner>
        <Banner tone="warn">{LONG}</Banner>
      </Section>

      <Section title="Motion">
        <MotionDemo />
      </Section>

      <Section title="Licence needed">
        <LicenceNeeded what="Adding people" />
        <LicenceNeeded variant="page" />
      </Section>

      <Section title="Toast">
        <Row>
          <Button variant="secondary" data-testid="toast-open" onClick={() => toast("Settings for project-x are saved.")}>
            Show toast
          </Button>
          <Button variant="secondary" onClick={() => toast("Copied")}>
            Short toast
          </Button>
        </Row>
      </Section>

      <Section title="Sparkline">
        <Row>
          <div className="w-40 text-err">
            <Sparkline points={ERRORS} marks={[5]} aria-label="Errors for service-a, with one deploy" data-testid="sparkline" />
          </div>
          <div className="w-40">
            <Sparkline points={TRAFFIC} aria-label="Requests for service-a" />
          </div>
          <div className="w-40">
            <Sparkline points={[4, 4, 4, 4]} aria-label="A flat line for service-b" />
          </div>
          <div className="w-40">
            <Sparkline points={[]} aria-label="No data for service-c" />
          </div>
        </Row>
        <Caption>Values that are not numbers, and one value</Caption>
        <Row>
          <div className="w-40 text-err">
            <Sparkline points={DIRTY_SPARK} marks={[2]} aria-label="Errors for service-a with gaps" data-testid="sparkline-dirty" />
          </div>
          <div className="w-40">
            <Sparkline points={[7]} aria-label="One value for service-a" data-testid="sparkline-one" />
          </div>
          <div className="w-40">
            <Sparkline points={[3, NaN, NaN, NaN]} aria-label="One value for service-b among gaps" data-testid="sparkline-one-gaps" />
          </div>
        </Row>
      </Section>

      <Section title="Line chart">
        <Panel>
          <LineChart
            aria-label="Errors and requests for service-a, with deploys"
            data-testid="line-chart"
            series={[
              { label: "Errors", points: HOURS.map((t, i) => [t, ERRORS[i]]) },
              { label: "Requests per minute", points: HOURS.map((t, i) => [t, TRAFFIC[i]]) },
            ]}
            marks={MARKS}
            marksList
          />
        </Panel>
        <Panel>
          <LineChart aria-label="Errors for service-a, one series" series={[{ label: "Errors", points: HOURS.map((t, i) => [t, ERRORS[i]]) }]} height={100} />
        </Panel>
        <Panel>
          <LineChart aria-label="Errors for service-b, empty" series={[{ label: "Errors", points: [] }]} data-testid="line-chart-empty" />
        </Panel>
        <Caption>Values that are not numbers, out of time order</Caption>
        <Panel>
          <LineChart aria-label="Errors for service-a with gaps" series={[{ label: "Errors", points: DIRTY }]} height={100} data-testid="line-chart-dirty" />
        </Panel>
        <Caption>Small values</Caption>
        <Panel>
          <LineChart
            aria-label="Error rate for service-a, small values"
            series={[{ label: "Error rate", points: HOURS.map((t, i) => [t, [0.001, 0.002, 0.004, 0.003][i % 4]]) }]}
            height={100}
            data-testid="line-chart-small"
          />
        </Panel>
        <Caption>One value</Caption>
        <Panel>
          <LineChart aria-label="Errors for service-a, one value" series={[{ label: "Errors", points: [[HOURS[3], 5]] }]} height={80} data-testid="line-chart-one" />
        </Panel>
        <Panel>
          <LineChart
            aria-label="Errors for service-b, one value among gaps"
            series={[{ label: "Errors", points: [[HOURS[3], 5], [HOURS[4], NaN], [HOURS[5], NaN]] }]}
            height={80}
            data-testid="line-chart-one-gaps"
          />
        </Panel>
        <Caption>200,000 points</Caption>
        <Panel>
          <HugeCharts />
        </Panel>
      </Section>

      <Section title="Week chart">
        <WeekChart
          caption="Tickets merged and reviewed per week"
          data-testid="week-chart-bars"
          weeks={WEEKS}
          soFar="2026-11-23"
          series={[
            { label: "Merged", values: [3, 5, 4, 0, 7, 6, null, 2] },
            { label: "Reviewed", values: [4, 6, 4, 1, 8, 6, null, 3] },
          ]}
        />
        <Caption>Lines, with a week that has no value; a fifth series is listed and not drawn</Caption>
        <WeekChart
          caption="Hours from start to merge"
          data-testid="week-chart-lines"
          kind="lines"
          weeks={WEEKS}
          format={(v) => `${formatDecimal(v, 1)} h`}
          series={[
            { label: "Half", values: [5, 6.5, 4, null, 7, 5.5, 6, 3] },
            { label: "Three in four", values: [9, 11, 8, null, 12, 10, 11, 7] },
            { label: "Nine in ten", values: [20, 26, 18, null, 31, 22, 24, 12] },
            { label: "Longest", values: [41, 44, 30, null, 52, 38, 40, 21] },
            { label: "Mean", values: [8, 10, 7, null, 11, 9, 10, 5] },
          ]}
        />
        <Caption>More weeks than fit</Caption>
        <WeekChart
          caption="Cost per week, API-equivalent"
          data-testid="week-chart-long"
          weeks={LONG_WEEKS}
          height={80}
          format={(v) => `$${formatCount(v)}`}
          series={[{ label: "Cost", values: LONG_WEEKS.map((_, i) => 900 + (i % 7) * 140) }]}
        />
        <Caption>No values</Caption>
        <WeekChart caption="Findings per week" data-testid="week-chart-empty" weeks={WEEKS} series={[{ label: "Findings", values: WEEKS.map(() => null) }]} />
      </Section>

      <Section title="Dropdown menu">
        <div>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="secondary" data-testid="prim-dropdown">
                Actions
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent>
              <DropdownMenuLabel>service-a</DropdownMenuLabel>
              <DropdownMenuItem>Open</DropdownMenuItem>
              <DropdownMenuItem>Rename</DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuCheckboxItem checked={alerts} onCheckedChange={setAlerts}>
                Alerts on
              </DropdownMenuCheckboxItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </Section>

      <Toaster />
    </div>
  );
}
