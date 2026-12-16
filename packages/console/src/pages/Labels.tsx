import { useState, type FormEvent } from "react";
import { Lock, LockOpen, Tag } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useCan } from "../lib/session";
import { useApi } from "../lib/useApi";
import type { LabelMove } from "../lib/types";
import { Button, Callout, Card, CoralButton, Data, Explainer, Mono, Page, PageHeader, Pill, Table } from "../components/ui";

const KINDS: LabelMove["kind"][] = ["scenario", "suite", "profile", "dataset"];
const input = "mt-1 w-full rounded-xl border border-line px-3 py-2 font-normal";

/**
 * Versions and labels of the stored catalogue (ADR-0047/0049), like Langfuse prompt labels:
 * a label such as `production` points at one version of each item, and CI pulls a label.
 * Moving a protected label needs `label:protected`; protecting one needs `manage`.
 */
export default function Labels() {
  const labels = useApi(api.labels);
  const canMove = useCan("catalogue:label");
  const canManage = useCan("manage");
  const [move, setMove] = useState<LabelMove>({ kind: "scenario", name: "", version: 1, label: "" });
  const [error, setError] = useState("");
  const [said, setSaid] = useState("");

  const act = async (fn: () => Promise<unknown>, done: string) => {
    setError(""); setSaid("");
    try { await fn(); setSaid(done); labels.reload(); } catch (e) { setError((e as ApiError).message); }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void act(() => api.moveLabel(move), `${move.label} now points at ${move.kind} ${move.name} v${move.version}.`);
  };

  return (
    <Page>
      <PageHeader title="Versions & labels" sub="Which version of each test case, suite and profile a label points at." />
      <Explainer>Every push to the catalogue keeps a new version. Point a label at a version to release it: <Mono>opseval run --label production</Mono> and the CI templates pull what the label points at. <Mono>production</Mono> is always protected.</Explainer>
      {error && <Callout>{error}</Callout>}
      {said && <Callout tone="info">{said}</Callout>}
      {canMove && (
        <Card title="Move a label">
          <form onSubmit={submit} className="grid gap-4 sm:grid-cols-5" aria-label="Move a label">
            <label className="block text-sm font-semibold">Kind
              <select value={move.kind} onChange={(e) => setMove({ ...move, kind: e.target.value as LabelMove["kind"] })} className={input}>
                {KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
              </select>
            </label>
            <label className="block text-sm font-semibold sm:col-span-2">Name
              <input required maxLength={200} value={move.name} onChange={(e) => setMove({ ...move, name: e.target.value })} className={input} />
            </label>
            <label className="block text-sm font-semibold">Version
              <input required type="number" min={1} value={move.version} onChange={(e) => setMove({ ...move, version: Number(e.target.value) })} className={input} />
            </label>
            <label className="block text-sm font-semibold">Label
              <input required maxLength={36} value={move.label} onChange={(e) => setMove({ ...move, label: e.target.value })} className={input} />
            </label>
            <div><CoralButton type="submit" disabled={!move.name || !move.label}><Tag size={16} />Move label</CoralButton></div>
          </form>
        </Card>
      )}
      <Data res={labels}>
        {(rows) => rows.length === 0 ? (
          <Callout tone="info">Nothing is stored yet. Push a catalogue folder first (<Mono>opseval catalogue push</Mono>).</Callout>
        ) : (
          <Table head={["Item", "Label", "Version", "Protection"]}>
            {rows.map((r) => (
              <tr key={`${r.kind}/${r.name}/${r.label}`} className="border-t border-line">
                <td className="px-4 py-3"><Pill tone="mute">{r.kind}</Pill> <Mono>{r.name}</Mono></td>
                <td className="px-4 py-3"><Mono>{r.label}</Mono></td>
                <td className="px-4 py-3">
                  <Mono>v{r.version}</Mono>
                  {canMove && <Button variant="ghost" onClick={() => setMove({ kind: r.kind as LabelMove["kind"], name: r.name, version: r.version, label: r.label })}>Edit</Button>}
                </td>
                <td className="px-4 py-3">
                  {r.protected ? <Pill tone="warn">protected</Pill> : <Pill tone="mute">open</Pill>}
                  {canManage && r.label !== "production" && r.label !== "latest" && (
                    <Button variant="ghost" onClick={() => void act(() => api.protectLabel(r.label, !r.protected), `${r.label} is now ${r.protected ? "open" : "protected"}.`)}>
                      {r.protected ? <><LockOpen size={14} />Unprotect</> : <><Lock size={14} />Protect</>}
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Data>
    </Page>
  );
}
