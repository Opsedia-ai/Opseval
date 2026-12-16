import { useState } from "react";
import { Link } from "react-router-dom";
import { CalendarClock, Pause, Play, Plus, Trash2 } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useCan } from "../lib/session";
import { useApi } from "../lib/useApi";
import type { ScheduleAlert, ScheduleEntry, ScheduleEvent, Schedules as SchedulesData } from "../lib/types";
import { Button, Callout, Card, CoralButton, Data, Explainer, Mono, NotMeasured, Page, PageHeader, Pill, Table } from "../components/ui";

const PRESETS: { label: string; cron: string }[] = [
  { label: "Every hour", cron: "0 * * * *" },
  { label: "Every 6 hours", cron: "0 */6 * * *" },
  { label: "Every night at 02:00", cron: "0 2 * * *" },
  { label: "Weekdays at 09:00", cron: "0 9 * * 1-5" },
];

const SCHEDULER_TEXT: Record<SchedulesData["scheduler"]["state"], string> = {
  running: "This server runs the schedules.",
  elsewhere: "Another Opseval server on this catalogue runs the schedules.",
  off: "The scheduler is off on this server (OPSEVAL_SCHEDULER=false): nothing runs on its own.",
  read_only: "The built-in demo catalogue is not scheduled. Start the server on your own catalogue.",
  no_catalogue: "The server was started without a catalogue.",
  failing: "The scheduler is failing: nothing is being run until this is fixed.",
};

const EVENT_TEXT: Record<ScheduleEvent["kind"], string> = {
  started: "started",
  finished: "finished",
  skipped_previous_running: "skipped: previous run still going",
  refused: "could not start",
  lost: "never finished",
};

function when(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : "—";
}

export function EventPill({ e }: { e: ScheduleEvent }) {
  const bad = e.kind === "refused" || e.kind === "lost" || e.kind === "skipped_previous_running" || (e.exitCode !== null && e.exitCode > 1);
  return (
    <Pill tone={bad ? "warn" : e.exitCode === 1 ? "fail" : e.kind === "finished" ? "pass" : "neutral"}>
      {EVENT_TEXT[e.kind]}{e.exitCode !== null && ` · exit ${e.exitCode}`}
    </Pill>
  );
}

/** The two kinds of alert are drawn apart: a regression is the agent's, a gap is monitoring's. */
export function AlertRow({ a }: { a: ScheduleAlert }) {
  const regression = a.kind === "agent_regression";
  return (
    <li data-kind={a.kind} className="rounded-xl border border-line p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone={regression ? "fail" : "warn"} dashed={!regression}>{regression ? "Agent regression" : "Monitoring gap"}</Pill>
        <Mono>{a.schedule}</Mono>
        <span className="text-muted-ink">{when(a.at)}</span>
      </div>
      <div className="mt-1">{a.message}</div>
      {a.scenarios.length > 0 && <div className="mt-1">Scenarios: <Mono>{a.scenarios.join(", ")}</Mono></div>}
      <div className="mt-1 flex gap-3">
        {a.runId && <Link className="underline" to={`/runs/${a.runId}`}>this run</Link>}
        {a.baselineRunId && <Link className="underline" to={`/runs/${a.baselineRunId}`}>{regression ? "the run it is compared with" : "the last judged run"}</Link>}
      </div>
    </li>
  );
}

function entryOf(r: SchedulesData["schedules"][number]): ScheduleEntry {
  return { id: r.id, cron: r.cron, suite: r.suite, timezone: r.timezone, repeats: r.repeats, enabled: r.enabled };
}

/**
 * Schedules (ADR-0064, L5): run a suite against the connected agent on a cron, and see the two
 * kinds of alert. A scheduled run is an ordinary run with the commit guard on; nothing rolls back.
 */
export default function Schedules() {
  const res = useApi(() => api.schedules(), []);
  const hist = useApi(() => api.scheduleHistory(), []);
  const canManage = useCan("manage");
  const [error, setError] = useState("");
  const [draft, setDraft] = useState<ScheduleEntry>({ id: "", cron: PRESETS[2].cron, suite: "", timezone: "UTC", repeats: null, enabled: true });

  const save = async (data: SchedulesData, schedules: ScheduleEntry[], gapHours = data.gapHours) => {
    setError("");
    try {
      await api.saveSchedules({ gapHours, schedules });
      res.reload();
      return true;
    } catch (e) {
      setError((e as ApiError).message);
      return false;
    }
  };

  return (
    <>
      <PageHeader title="Schedules" sub="Run a suite against your agent on a schedule, and hear about it when something gets worse." />
      <Page>
        <Explainer>
          A scheduled run is an ordinary run of a suite, with the commit guard on: it never performs the irreversible step.
          Two kinds of alert are kept apart. An <b>agent regression</b> is a scenario that passed in the schedule's previous judged run and fails now.
          A <b>monitoring gap</b> is no fully judged run for longer than you allow: a run Opseval could not judge, or one that could not start.
          A harness problem is never reported as a regression. Nothing is rolled back.
        </Explainer>
        {error && <Callout>{error}</Callout>}
        <Data res={res}>
          {(d) => (<>
            <Callout tone={d.scheduler.state === "running" ? "info" : "warn"}>
              <span data-state={d.scheduler.state}>{SCHEDULER_TEXT[d.scheduler.state]}</span>
              {d.scheduler.detail && <> <Mono>{d.scheduler.detail}</Mono></>}
              {d.scheduler.lastTickAt && <span className="text-muted-ink"> Last checked {when(d.scheduler.lastTickAt)}.</span>}
            </Callout>
            {d.schedules.length === 0 ? (
              <Card title="No schedules yet"><p className="text-sm">Add one below: pick a suite and how often it runs.</p></Card>
            ) : (
              <Table head={["Schedule", "Suite", "When", "Next run", "Last", ""]}>
                {d.schedules.map((r) => (
                  <tr key={r.id} className="border-t border-line">
                    <td className="px-4 py-3"><Mono>{r.id}</Mono>{!r.enabled && <span className="ml-2"><Pill tone="mute">paused</Pill></span>}</td>
                    <td className="px-4 py-3">{r.suite}{r.repeats !== null && <span className="text-muted-ink"> × {r.repeats}</span>}</td>
                    <td className="px-4 py-3"><Mono>{r.cron}</Mono> <span className="text-xs text-muted-ink">{r.timezone}</span></td>
                    <td className="px-4 py-3">{r.nextRunAt ? when(r.nextRunAt) : <NotMeasured text="paused" />}</td>
                    <td className="px-4 py-3">
                      {r.running ? <Link className="underline" to={`/runs/${r.running}`}>running</Link>
                        : r.last ? <EventPill e={r.last} /> : <span className="text-muted-ink">not run yet</span>}
                    </td>
                    <td className="px-4 py-3">
                      {canManage && (
                        <div className="flex gap-2">
                          <Button aria-label={r.enabled ? `Pause ${r.id}` : `Resume ${r.id}`} onClick={() => void save(d, d.schedules.map((x) => (x.id === r.id ? { ...entryOf(x), enabled: !x.enabled } : entryOf(x))))}>
                            {r.enabled ? <Pause size={14} /> : <Play size={14} />}
                          </Button>
                          <Button aria-label={`Delete ${r.id}`} onClick={() => void save(d, d.schedules.filter((x) => x.id !== r.id).map(entryOf))}><Trash2 size={14} /></Button>
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </Table>
            )}
            {canManage && (
              <Card title="Add a schedule">
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="text-sm">Name
                    <input aria-label="Schedule name" value={draft.id} onChange={(e) => setDraft({ ...draft, id: e.target.value })} placeholder="nightly-smoke" className="mt-1 w-full rounded-xl border border-line px-3 py-2" />
                  </label>
                  <label className="text-sm">Suite
                    <select aria-label="Suite" value={draft.suite} onChange={(e) => setDraft({ ...draft, suite: e.target.value })} className="mt-1 w-full rounded-xl border border-line px-3 py-2">
                      <option value="">Choose a suite…</option>
                      {d.suites.map((x) => <option key={x} value={x}>{x}</option>)}
                    </select>
                  </label>
                  <label className="text-sm">How often
                    <select aria-label="How often" value={PRESETS.some((p) => p.cron === draft.cron) ? draft.cron : "custom"} onChange={(e) => e.target.value !== "custom" && setDraft({ ...draft, cron: e.target.value })} className="mt-1 w-full rounded-xl border border-line px-3 py-2">
                      {PRESETS.map((p) => <option key={p.cron} value={p.cron}>{p.label}</option>)}
                      <option value="custom">Custom (cron)</option>
                    </select>
                  </label>
                  <label className="text-sm">Cron (minute hour day month weekday)
                    <input aria-label="Cron" value={draft.cron} onChange={(e) => setDraft({ ...draft, cron: e.target.value })} className="mt-1 w-full rounded-xl border border-line px-3 py-2 font-mono" />
                  </label>
                  <label className="text-sm">Time zone
                    <input aria-label="Time zone" value={draft.timezone} onChange={(e) => setDraft({ ...draft, timezone: e.target.value })} className="mt-1 w-full rounded-xl border border-line px-3 py-2" />
                  </label>
                  <label className="text-sm">Attempts per scenario (empty keeps the suite's)
                    <input aria-label="Repeats" type="number" min={1} max={20} value={draft.repeats ?? ""} onChange={(e) => setDraft({ ...draft, repeats: e.target.value ? Number(e.target.value) : null })} className="mt-1 w-full rounded-xl border border-line px-3 py-2" />
                  </label>
                </div>
                <div className="mt-3">
                  <CoralButton disabled={!draft.id || !draft.suite} onClick={() => void (async () => {
                    if (await save(d, [...d.schedules.map(entryOf), draft])) setDraft({ ...draft, id: "" });
                  })()}><Plus size={14} />Add schedule</CoralButton>
                </div>
              </Card>
            )}
            {canManage && (
              <Card title="Monitoring gap">
                <label className="text-sm">Alert when no scheduled run was fully judged for
                  <input aria-label="Gap hours" type="number" min={1} max={720} defaultValue={d.gapHours} onBlur={(e) => { const n = Number(e.target.value); if (n >= 1 && n !== d.gapHours) void save(d, d.schedules.map(entryOf), n); }} className="mx-2 w-20 rounded-xl border border-line px-3 py-2" />hours
                </label>
              </Card>
            )}
          </>)}
        </Data>
        <Data res={hist}>
          {(h) => (<>
            <Card title={`Alerts (${h.alerts.length})`} aside={<CalendarClock size={16} />}>
              {h.alerts.length === 0 ? <p className="text-sm text-muted-ink">No alerts.</p>
                : <ul className="space-y-2">{h.alerts.map((a, i) => <AlertRow key={`${a.at}-${i}`} a={a} />)}</ul>}
            </Card>
            <Card title="History">
              {h.events.length === 0 ? <p className="text-sm text-muted-ink">Nothing has run on a schedule yet.</p> : (
                <ul className="space-y-1 text-sm">
                  {h.events.slice(0, 100).map((e, i) => (
                    <li key={`${e.at}-${i}`} className="flex flex-wrap items-center gap-2">
                      <span className="text-muted-ink">{when(e.at)}</span><Mono>{e.schedule}</Mono><EventPill e={e} />
                      {e.runId && <Link className="underline" to={`/runs/${e.runId}`}><Mono>{e.runId}</Mono></Link>}
                      {e.detail && <span className="text-muted-ink">{e.detail}</span>}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </>)}
        </Data>
      </Page>
    </>
  );
}
