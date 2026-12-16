import { useEffect, useMemo, useState } from "react";
import { api, ApiError } from "../lib/api";
import { useApi } from "../lib/useApi";
import GateEditor from "../components/GateEditor";
import StopEditor, { NEVER, stopFields } from "../components/StopEditor";
import type { GateBody, StopBody, StopView } from "../lib/types";
import { Button, Callout, Card, CoralButton, Data, Explainer, Mono, Page, PageHeader, Pill } from "../components/ui";
import { useCan } from "../lib/session";

const field = "mt-1 w-full rounded-xl border border-line bg-white px-3 py-2 text-ink";
const lab = "text-xs font-semibold uppercase tracking-[0.08em]";

const snake = (k: string) => k.replace(/[A-Z]/g, (c) => `_${c.toLowerCase()}`);

/** The suite's `stop:` block as an edit: a switch that is off is simply not set. */
function fromView(v: StopView | null): StopBody {
  if (!v) return {};
  return stopFields({
    failFast: v.failFast || null, stopOnCriticalFailure: v.stopOnCriticalFailure || null, stopOnRateLimit: v.stopOnRateLimit || null,
    maxConsecutiveFailures: v.maxConsecutiveFailures, maxWallClockSeconds: v.maxWallClockSeconds,
  });
}

export default function Suites() {
  const canWrite = useCan("catalogue:write");
  const suites = useApi(api.suites);
  const health = useApi(api.health);
  const readOnly = health.data?.readOnly === true;
  const catalogue = useApi(api.scenarios);
  const [sel, setSel] = useState("");
  const [file, setFile] = useState("");
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [repeats, setRepeats] = useState<number | "">("");
  const [gate, setGate] = useState<GateBody>({ preset: "standard", overrides: {} });
  // Sent only once edited: a suite listed with a load problem has no gate to show, and
  // saving it must not replace the gate in its file with the standard one.
  const [gateEdited, setGateEdited] = useState(false);
  const gatePreview = useApi(() => api.resolveGate(gate), [JSON.stringify(gate)]);
  const editGate = (g: GateBody) => { setGate(g); setGateEdited(true); };
  // As in the file: a field the suite does not set is null (it never stops for that reason).
  const [stop, setStop] = useState<StopBody>({});
  const [stopEdited, setStopEdited] = useState(false);
  const editStop = (v: StopBody) => { setStop(v); setStopEdited(true); };
  const [msg, setMsg] = useState<{ ok: boolean; text: string }>();

  // "include" patterns are file paths relative to the catalogue, so the picker works on scenario ids via the tag-free path list
  const ids = catalogue.data?.scenarios ?? [];
  useEffect(() => {
    const s = suites.data?.find((x) => x.file === sel);
    if (!s) return;
    setFile(s.file); setName(s.displayName); setDesc(s.description); setPicked(s.include); setRepeats(s.repeats ?? "");
    setGate({ preset: s.gate?.preset ?? "standard", overrides: s.gate?.overrides ?? {} });
    setGateEdited(false);
    setStop(fromView(s.stop ?? null)); setStopEdited(false);
  }, [sel, suites.data]);
  useEffect(() => { if (!sel && suites.data?.[0]) setSel(suites.data[0].file); }, [suites.data, sel]);

  // The gate block is the server's own serialisation (one serialiser, ADR-0032).
  const gateYaml = gatePreview.error ? "" : (gatePreview.data?.yaml ?? "");
  const stopSet = stopFields(stop);
  const stopYaml = Object.keys(stopSet).length ? ["stop:", ...Object.entries(stopSet).map(([k, v]) => `  ${snake(k)}: ${v}`)] : [];
  const yaml = useMemo(() => [`name: ${name}`, `description: ${desc}`, "include:", ...picked.map((f) => `  - ${f}`), ...(repeats === "" ? [] : ["overrides:", `  execution.repeats: ${repeats}`]), ...stopYaml].join("\n") + (gateYaml ? `\n${gateYaml.trimEnd()}` : ""), [name, desc, picked, repeats, gateYaml, stopYaml.join("|")]);
  const save = async () => {
    try {
      // Saving over the suite that is open in the editor is an edit; any other existing name is refused.
      // An empty repeats box clears the override (null); stop_at and every key this form does
      // not manage are left out, so the server keeps them as they are in the file.
      const s = await api.saveSuite({ file, displayName: name, description: desc, include: picked, repeats: repeats === "" ? null : repeats, ...(gateEdited ? { gate } : {}), ...(stopEdited ? { stop: Object.keys(stopSet).length ? stopSet : null } : {}), overwrite: file === sel });
      setMsg({ ok: true, text: `Saved. Resolves to ${s.scenarioCount} scenario(s).` }); suites.reload();
    } catch (e) { setMsg({ ok: false, text: (e as ApiError).message }); }
  };
  const toggle = (p: string) => setPicked((x) => (x.includes(p) ? x.filter((y) => y !== p) : [...x, p]));
  // I20: a scenario is selected by its exact catalogue-relative file, wherever it sits
  // (subfolders included), never by an id prefix that would also match rf-10 for rf-1.
  // A dataset or matrix expands one file into many ids: the file is listed once.
  const files = [...new Map(ids.map((s) => [s.file, s])).values()];
  const fileSet = new Set(files.map((s) => s.file));
  const otherPatterns = picked.filter((p) => !fileSet.has(p));

  return (
    <>
      <PageHeader title="Suites" sub="Named sets of scenarios plus the settings to run them with." aside={<>
        <select value={sel} onChange={(e) => setSel(e.target.value)} className="rounded-full border border-ink/25 bg-white px-4 py-2 text-sm text-ink">
          {suites.data?.map((s) => <option key={s.file} value={s.file}>{s.displayName} ({s.scenarioCount})</option>)}</select>
        <CoralButton className="bg-ink text-white hover:bg-ink-deep" disabled={readOnly || !canWrite} onClick={() => void save()}>Save suite</CoralButton></>} />
      <Page>
        <Explainer><b>A suite selects cases by pattern,</b> then applies settings. It is YAML today; here it is a form and the YAML is generated. Saving validates it against your catalogue first.</Explainer>
        {readOnly && <Callout><b>This is the built-in demo catalogue, which is read-only.</b> Create your own with <Mono>opseval init ./my-catalogue</Mono> and start <Mono>opseval serve --catalogue ./my-catalogue</Mono> to edit suites.</Callout>}
        {suites.data?.filter((x) => x.problem).map((x) => <Callout key={x.file} tone="warn"><b>{x.file}.yaml could not be read:</b> {x.problem}</Callout>)}
        <Data res={suites}>{() => (
          <div className="grid gap-5 lg:grid-cols-[3fr_2fr]">
            <div className="space-y-5">
              <Card title="Identity">
                <div className="grid gap-4 sm:grid-cols-2">
                  <div><label className={lab}>File name</label><input className={field} value={file} onChange={(e) => setFile(e.target.value)} /></div>
                  <div><label className={lab}>Display name</label><input className={field} value={name} onChange={(e) => setName(e.target.value)} /></div>
                </div>
                <label className={`${lab} mt-4 block`}>Description</label><input className={field} value={desc} onChange={(e) => setDesc(e.target.value)} />
                <div className="mt-4"><Callout><b>The file name labels your runs</b>, not the display name. Renaming a suite means a new file, otherwise old runs stop lining up in Compare and Trend.</Callout></div>
              </Card>
              <Card title="Settings"><label className={lab}>Repeats per scenario</label><input type="number" min={1} max={20} className={`${field} max-w-40`} value={repeats} placeholder="as authored" onChange={(e) => setRepeats(e.target.value === "" ? "" : +e.target.value)} /></Card>
              <GateEditor value={gate} onChange={editGate} preview={gatePreview} readOnly={readOnly} />
              <StopEditor value={stop} onChange={editStop} base={NEVER} baseLabel="not set" readOnly={readOnly} />
              <Card title="Which scenarios" aside={<Pill tone="pass">{picked.length} selected</Pill>}>
                {otherPatterns.length > 0 && (
                  <div className="mb-3" data-testid="suite-patterns">
                    <p className="mb-1 text-sm text-muted-ink">Patterns in the suite file (kept as written; the server resolves them when you save):</p>
                    <ul className="space-y-1">{otherPatterns.map((p) => (
                      <li key={p} className="flex items-center justify-between gap-3"><Mono>{p}</Mono><Button variant="ghost" onClick={() => toggle(p)} disabled={readOnly}>Remove</Button></li>))}</ul>
                  </div>
                )}
                <ul className="divide-y divide-line">{files.map((s) => (
                  <li key={s.file}><label className="flex items-center justify-between gap-3 py-2 text-ink">
                    <span className="flex items-center gap-3"><input type="checkbox" aria-label={`Include ${s.file}`} className="h-4 w-4 accent-coral" checked={picked.includes(s.file)} onChange={() => toggle(s.file)} />{s.title}</span><Mono>{s.file}</Mono></label></li>))}</ul>
              </Card>
            </div>
            <div className="space-y-5">
              <Card title="Generated YAML" tone="ink"><pre className="overflow-x-auto font-mono text-[13px] leading-relaxed text-ink-text">{yaml}</pre></Card>
              {msg && <Callout tone={msg.ok ? "info" : "warn"}>{msg.text}</Callout>}
            </div>
          </div>)}</Data>
      </Page>
    </>
  );
}
