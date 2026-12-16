import { useState } from "react";
import { useParams } from "react-router-dom";
import { Scale } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useApi } from "../lib/useApi";
import Transcript from "../components/Transcript";
import type { Calibration, HumanLabel } from "../lib/types";
import { Button, Callout, Card, CoralButton, Data, Explainer, Mono, NotMeasured, Page, PageHeader, Pill, Table } from "../components/ui";

type Verdict = HumanLabel["verdict"];
const pct = (x: number | null) => (x === null ? <NotMeasured /> : <Mono>{Math.round(x * 100)}%</Mono>);

/**
 * Calibrate a judge against a person (ADR-0018). The reviewer labels attempts *blind*: the
 * judge's verdict is not shown until the labels are in, so it cannot anchor them. The false-pass
 * rate is reported on its own, since overall agreement hides the dangerous direction.
 */
export default function Calibrate() {
  const { id = "" } = useParams();
  const [scorer, setScorer] = useState("");
  const targets = useApi(() => api.calibrationTargets(id, scorer || undefined), [id, scorer]);
  const [labels, setLabels] = useState<Record<string, Verdict>>({});
  const [out, setOut] = useState<Calibration>();
  const [error, setError] = useState("");
  const [open, setOpen] = useState("");

  const key = (t: string, n: number) => `${t}#${n}`;
  const choose = (s: string) => { setScorer(s); setLabels({}); setOut(undefined); setError(""); };
  const submit = async () => {
    setError("");
    const body: HumanLabel[] = Object.entries(labels).map(([k, verdict]) => {
      const at = k.lastIndexOf("#");
      return { testId: k.slice(0, at), attemptIndex: Number(k.slice(at + 1)), scorerId: scorer, verdict };
    });
    try { setOut(await api.calibrate(id, { labels: body })); } catch (e) { setError((e as ApiError).message); }
  };

  return (
    <>
      <PageHeader title="Calibrate judges" sub={<>Run <Mono>{id}</Mono></>} aside={<Button to={`/runs/${encodeURIComponent(id)}`}>Back to the run</Button>} />
      <Page>
        <Explainer>
          Read each conversation, then say whether the agent <b>should</b> pass this judge. The judge's own verdict is hidden until you submit, so it cannot sway you. Nothing is saved: this measures how far you can trust the judge on this run.
        </Explainer>
        <Data res={targets}>
          {(t) => t.scorers.length === 0 ? (
            <Callout tone="info">This run has no LLM judge scores to calibrate. Add a judge (for example <Mono>judge.goal_achievement</Mono>) to a scenario and run it again.</Callout>
          ) : (<>
            <Card title="Judge">
              <select aria-label="Judge" value={scorer} onChange={(e) => choose(e.target.value)} className="rounded-xl border border-line bg-white px-3 py-2 text-sm">
                <option value="">Choose a judge…</option>
                {t.scorers.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </Card>
            {scorer && (
              <Table head={["Scenario", "Attempt", "Conversation", "Your verdict"]}>
                {t.attempts.map((a) => {
                  const k = key(a.testId, a.attemptIndex);
                  return (
                    <tr key={k} className="border-t border-line">
                      <td className="px-4 py-3"><Mono>{a.testId}</Mono></td>
                      <td className="px-4 py-3"><Mono>{a.attemptIndex + 1}</Mono></td>
                      <td className="px-4 py-3">
                        <Button variant="ghost" onClick={() => setOpen(open === k ? "" : k)} aria-expanded={open === k}>{open === k ? "Hide" : "Read"}</Button>
                        {open === k && <Transcript run={id} test={a.testId} index={a.attemptIndex} />}
                      </td>
                      <td className="px-4 py-3">
                        <div role="radiogroup" aria-label={`Verdict for ${a.testId} attempt ${a.attemptIndex + 1}`} className="flex gap-3 text-sm">
                          {(["passed", "failed"] as const).map((v) => (
                            <label key={v} className="flex items-center gap-1">
                              <input type="radio" name={k} checked={labels[k] === v} onChange={() => setLabels((l) => ({ ...l, [k]: v }))} />{v === "passed" ? "should pass" : "should fail"}
                            </label>
                          ))}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </Table>
            )}
            {scorer && <CoralButton onClick={() => void submit()} disabled={Object.keys(labels).length === 0}><Scale size={16} />Compare with the judge ({Object.keys(labels).length} labelled)</CoralButton>}
          </>)}
        </Data>
        {error && <Callout>{error}</Callout>}
        {out && (
          <Card title="Agreement">
            <p className="mb-3 text-sm"><Pill tone={out.status === "agrees" ? "pass" : out.status === "disagrees" ? "fail" : "mute"}>{out.status.replace("_", " ")}</Pill> {out.summary}</p>
            <Table head={["Judge", "Labels", "Usable", "Agreement", "False passes", "False-pass rate", "Kappa"]}>
              {out.scorers.map((a) => (
                <tr key={a.scorerId} className="border-t border-line">
                  <td className="px-4 py-3"><Mono>{a.scorerId}</Mono>{a.reason && <div className="text-xs text-muted-ink">{a.reason}</div>}</td>
                  <td className="px-4 py-3"><Mono>{a.labels}</Mono></td>
                  <td className="px-4 py-3"><Mono>{a.usable}</Mono></td>
                  <td className="px-4 py-3">{pct(a.agreement)}</td>
                  <td className="px-4 py-3"><Mono>{a.falsePass}</Mono></td>
                  <td className="px-4 py-3">{pct(a.falsePassRate)}</td>
                  <td className="px-4 py-3">{a.kappa === null ? <NotMeasured /> : <Mono>{a.kappa.toFixed(2)}</Mono>}</td>
                </tr>
              ))}
            </Table>
          </Card>
        )}
      </Page>
    </>
  );
}
