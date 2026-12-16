import { useState } from "react";
import { Trash2 } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useApi } from "../lib/useApi";
import type { Pruned } from "../lib/types";
import { Button, Callout, Card, CoralButton, Data, Explainer, Mono, Page, PageHeader, Pill, Table } from "../components/ui";

/**
 * Retention (ADR-0037): the same plan `opseval prune` prints. Nothing is deleted until the
 * person ticks runs and confirms, and the server deletes only runs a fresh plan still marks,
 * so a run that started meanwhile, or is still going, is kept.
 */
export default function Retention() {
  const [days, setDays] = useState<number>();
  const plan = useApi(() => api.retention(days), [days]);
  const [runs, setRuns] = useState<string[]>([]);
  const [audio, setAudio] = useState<string[]>([]);
  const [confirming, setConfirming] = useState(false);
  const [done, setDone] = useState<Pruned>();
  const [error, setError] = useState("");

  const flip = (set: (f: (xs: string[]) => string[]) => void, id: string) => set((xs) => (xs.includes(id) ? xs.filter((x) => x !== id) : [...xs, id]));
  const prune = async (olderThanDays: number) => {
    setError("");
    try {
      setDone(await api.prune({ olderThanDays, runIds: runs, audioRunIds: audio }));
      setRuns([]); setAudio([]); setConfirming(false);
      plan.reload();
    } catch (e) {
      setError((e as ApiError).message);
    }
  };

  return (
    <>
      <PageHeader title="Retention" sub="Delete old runs and old call audio. Only finished runs are ever offered." />
      <Page>
        <Explainer>Deleting a run removes its folder: results, conversations, reports and audio. It cannot be undone. Audio retention empties only a run's recorded calls; the verdicts and transcripts stay.</Explainer>
        {done && (
          <Callout tone="info">
            <b>Deleted {done.deleted.length} run(s)</b>{done.audioEmptied.length > 0 && <>, emptied the audio of {done.audioEmptied.length}</>}.
            {done.kept.length > 0 && <> Kept {done.kept.length} you ticked that are no longer due: <Mono>{done.kept.join(", ")}</Mono>.</>}
            {done.failed.length > 0 && <ul className="mt-1 list-disc pl-5">{done.failed.map((f) => <li key={f}>{f}</li>)}</ul>}
          </Callout>
        )}
        {error && <Callout>{error}</Callout>}
        <Data res={plan}>
          {(p) => {
            const due = p.runs.filter((r) => r.action === "delete");
            return (<>
              <Card title="Runs older than">
                <label className="text-sm">
                  <input aria-label="Days" type="number" min={1} max={36500} defaultValue={p.olderThanDays} onBlur={(e) => { const n = Number(e.target.value); if (n >= 1) setDays(n); }} className="w-24 rounded-xl border border-line px-3 py-2" /> days
                </label>
                <span className="ml-4 text-sm text-muted-ink">{due.length} of {p.runs.length} run(s) are due</span>
              </Card>
              <Table head={["", "Run", "Started", "Plan", "Why"]}>
                {p.runs.map((r) => (
                  <tr key={r.runId} className="border-t border-line">
                    <td className="px-4 py-3">{r.action === "delete" && <input type="checkbox" aria-label={`Delete ${r.runId}`} checked={runs.includes(r.runId)} onChange={() => flip(setRuns, r.runId)} />}</td>
                    <td className="px-4 py-3"><Mono>{r.runId}</Mono></td>
                    <td className="px-4 py-3">{r.startedAt ?? "—"}</td>
                    <td className="px-4 py-3"><Pill tone={r.action === "delete" ? "warn" : "mute"}>{r.action}</Pill></td>
                    <td className="px-4 py-3 text-sm text-muted-ink">{r.reason}</td>
                  </tr>
                ))}
              </Table>
              {p.audioRuns.length > 0 && (
                <Card title={`Call audio older than ${p.audioRetentionDays} days`}>
                  <ul className="space-y-1 text-sm">
                    {p.audioRuns.map((id) => (
                      <li key={id}><label className="flex items-center gap-2"><input type="checkbox" aria-label={`Empty audio of ${id}`} checked={audio.includes(id)} onChange={() => flip(setAudio, id)} /><Mono>{id}</Mono></label></li>
                    ))}
                  </ul>
                </Card>
              )}
              {!confirming ? (
                <Button onClick={() => setConfirming(true)} disabled={runs.length + audio.length === 0}><Trash2 size={14} />Delete selected…</Button>
              ) : (
                <Callout>
                  <b>Delete {runs.length} run(s){audio.length > 0 && <> and empty the audio of {audio.length}</>}? This cannot be undone.</b>
                  <div className="mt-3 flex gap-3">
                    <CoralButton onClick={() => void prune(p.olderThanDays)}><Trash2 size={14} />Delete for good</CoralButton>
                    <Button onClick={() => setConfirming(false)}>Cancel</Button>
                  </div>
                </Callout>
              )}
            </>);
          }}
        </Data>
      </Page>
    </>
  );
}
