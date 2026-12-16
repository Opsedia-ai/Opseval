import { useState } from "react";
import { Check, Sparkles, Trash2 } from "lucide-react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../lib/api";
import { useApi } from "../lib/useApi";
import type { GeneratedDraft, Generated } from "../lib/types";
import { Button, Callout, Card, CoralButton, Data, Explainer, Mono, Page, PageHeader, Pill } from "../components/ui";

/**
 * Propose test cases (ADR-0062): the server runs the same code as `opseval generate`. Drafts
 * are written to the catalogue's drafts/ and run nowhere until a person accepts them here.
 * The browser generates nothing and decides nothing about a draft.
 */
export default function Propose() {
  const [source, setSource] = useState("");
  const [count, setCount] = useState(5);
  const [busy, setBusy] = useState(false);
  const [last, setLast] = useState<Generated>();
  const [error, setError] = useState("");
  const [accepted, setAccepted] = useState<string[]>([]);
  const drafts = useApi(() => api.drafts(), []);

  const propose = async () => {
    setBusy(true); setError(""); setLast(undefined);
    try {
      setLast(await api.generate({ source, count }));
      drafts.reload();
    } catch (e) {
      const err = e as ApiError;
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  const act = async (f: () => Promise<unknown>) => {
    setError("");
    try {
      await f();
      drafts.reload();
    } catch (e) {
      setError((e as ApiError).message);
    }
  };

  return (
    <>
      <PageHeader title="Propose test cases" sub="Describe your agent; a model proposes draft test cases for you to review." />
      <Page>
        <Explainer>
          Paste what your agent is for: its job, rules, policies and tools. The generator model (set it on the{" "}
          <Link to="/models" className="underline">Models</Link> page) reads only this text, never your agent's answers, so it cannot copy a bug into an expected result.
          Every draft passes the same checks as a test case you write, and never allows an irreversible action. Use only material your team owns.
        </Explainer>
        <Card title="Your agent">
          <textarea
            aria-label="Agent description"
            value={source}
            onChange={(e) => setSource(e.target.value)}
            rows={10}
            placeholder="A refund assistant for an online shop. It looks up the order, checks eligibility, and proposes a refund the customer must approve…"
            className="w-full rounded-xl border border-line px-3 py-2 font-mono text-sm"
          />
          <div className="mt-3 flex items-center gap-4">
            <label className="text-sm">
              <input aria-label="How many" type="number" min={1} max={20} value={count} onChange={(e) => setCount(Number(e.target.value))} className="w-20 rounded-xl border border-line px-3 py-2" /> test cases
            </label>
            <CoralButton onClick={() => void propose()} disabled={busy || !source.trim()}>
              <Sparkles size={14} />{busy ? "Proposing…" : "Propose test cases"}
            </CoralButton>
          </div>
        </Card>
        {error && <Callout>{error}</Callout>}
        {last && (
          <Callout tone="info">
            <b>{last.drafts.length} draft(s) written</b>
            {last.invalid > 0 && <>, {last.invalid} of {last.requested} proposal(s) dropped because they did not pass the checks</>}.
            {last.notes.map((n) => <div key={n}>⚠ {n}</div>)}
          </Callout>
        )}
        {accepted.length > 0 && (
          <Callout tone="info">Accepted into the catalogue: {accepted.map((f) => <Mono key={f}>{f} </Mono>)}. They now run with your suites.</Callout>
        )}
        <Data res={drafts}>
          {(list) => list.length === 0 ? (
            <p className="text-sm text-muted-ink">No drafts waiting for review.</p>
          ) : (
            <div className="space-y-4">
              {list.map((d) => (
                <DraftCard
                  key={d.file}
                  draft={d}
                  onAccept={() => void act(async () => { const r = await api.acceptDraft(d.file); setAccepted((xs) => [...xs, r.file]); })}
                  onDiscard={() => void act(() => api.discardDraft(d.file))}
                />
              ))}
            </div>
          )}
        </Data>
      </Page>
    </>
  );
}

function DraftCard({ draft, onAccept, onDiscard }: { draft: GeneratedDraft; onAccept: () => void; onDiscard: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <Card
      title={draft.name ?? draft.file}
      aside={<Pill tone="warn">draft, not reviewed</Pill>}
    >
      <div className="text-sm"><Mono>{draft.file}</Mono></div>
      {draft.problems.length > 0 && (
        <Callout><b>Does not load:</b><ul className="list-disc pl-5">{draft.problems.map((p) => <li key={p}>{p}</li>)}</ul></Callout>
      )}
      {draft.warnings.length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-sm text-muted-ink">{draft.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
      )}
      <button type="button" className="mt-2 text-sm underline" onClick={() => setOpen(!open)}>{open ? "Hide YAML" : "Show YAML"}</button>
      {open && <pre className="mt-2 overflow-x-auto rounded-xl bg-soft p-3 text-xs">{draft.yaml}</pre>}
      <div className="mt-3 flex gap-3">
        <CoralButton onClick={onAccept} disabled={draft.problems.length > 0}><Check size={14} />Accept</CoralButton>
        <Button to={`/scenarios/edit?file=${encodeURIComponent(draft.file)}`}>Edit</Button>
        <Button onClick={onDiscard}><Trash2 size={14} />Discard</Button>
      </div>
    </Card>
  );
}
