import { useState } from "react";
import { RefreshCw, Scale } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useCan } from "../lib/session";
import type { Rescore as RescoreRow, RescoreBody } from "../lib/types";
import { useApi } from "../lib/useApi";
import { Button, Callout, Card, GatePill, Mono, Pill } from "./ui";

const field = "rounded-xl border border-line bg-white px-3 py-2 text-sm";

/**
 * Re-score a finished run with today's checks and judges (ADR-0013). The result is saved
 * beside the run, never over it, so the run's own verdicts stay what they were.
 */
export function RescorePanel({ run }: { run: string }) {
  const canStart = useCan("runs:start");
  const past = useApi(() => api.rescores(run), [run]);
  const [gate, setGate] = useState<NonNullable<RescoreBody["gate"]> | "">("");
  const [source, setSource] = useState<NonNullable<RescoreBody["source"]>>("snapshot");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [latest, setLatest] = useState<RescoreRow>();

  const go = async () => {
    setBusy(true); setError("");
    try {
      setLatest(await api.rescore(run, { gate: gate || null, source }));
      past.reload();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(false);
    }
  };

  const rows = past.data ?? [];
  return (
    <Card title="Re-score and calibrate" aside={<Button to={`/runs/${encodeURIComponent(run)}/calibrate`}><Scale size={14} />Calibrate judges</Button>}>
      <p className="mb-3 text-sm text-muted-ink">
        Grade the saved conversations again with today's checks, without calling the agent. The run itself is never changed; each re-score is kept beside it.
      </p>
      {canStart && (
        <div className="flex flex-wrap items-end gap-3" aria-label="Re-score">
          <label className="text-sm font-semibold">Scenarios from
            <select aria-label="Scenarios from" value={source} onChange={(e) => setSource(e.target.value as typeof source)} className={`${field} ml-2`}>
              <option value="snapshot">the run's own copy</option>
              <option value="catalogue">the catalogue as it is now</option>
            </select>
          </label>
          <label className="text-sm font-semibold">Gate
            <select aria-label="Gate" value={gate} onChange={(e) => setGate(e.target.value as typeof gate)} className={`${field} ml-2`}>
              <option value="">as the run was gated</option>
              <option value="strict">strict</option>
              <option value="standard">standard</option>
              <option value="lenient">lenient</option>
            </select>
          </label>
          <Button onClick={() => void go()} disabled={busy}><RefreshCw size={14} className={busy ? "animate-spin" : undefined} />{busy ? "Re-scoring…" : "Re-score"}</Button>
        </div>
      )}
      {error && <div className="mt-3"><Callout>{error}</Callout></div>}
      {latest && <div className="mt-3"><Callout tone="info"><b>Re-scored.</b> {summary(latest)}</Callout></div>}
      {rows.length > 0 && (
        <ul className="mt-4 divide-y divide-line text-sm" data-testid="rescores">
          {rows.map((r) => (
            <li key={r.stamp} className="py-2">
              <div className="flex flex-wrap items-center gap-2">
                <Mono>{r.stamp}</Mono><GatePill gate={r.gate} />
                <span className="text-muted-ink">{r.passed} passed · {r.failed} failed · {r.unjudged} not judged</span>
                {r.reusedJudgeScores > 0 && <Pill tone="mute">{r.reusedJudgeScores} judge scores reused</Pill>}
              </div>
              {r.verdictChanges.length > 0 && (
                <ul className="mt-1 pl-4 text-xs">
                  {r.verdictChanges.map((c) => <li key={c.testId}><Mono>{c.testId}</Mono>: {c.before} → <b>{c.after}</b></li>)}
                </ul>
              )}
              {r.scorerChanges.length > 0 && (
                <div className="mt-1 text-xs text-muted-ink">checks changed since the run: {r.scorerChanges.map((c) => `${c.scorerId} (${c.what})`).join(", ")}</div>
              )}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function summary(r: RescoreRow): string {
  const changed = r.verdictChanges.length;
  return `${changed === 0 ? "No verdict changed" : `${changed} verdict${changed === 1 ? "" : "s"} changed`}; ${r.passed} passed, ${r.failed} failed, ${r.unjudged} not judged.`;
}
