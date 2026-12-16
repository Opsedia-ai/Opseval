import { useState } from "react";
import { FlaskConical, Save } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useApi } from "../lib/useApi";
import { useCan } from "../lib/session";
import type { EditableSetting, EditableSettings, LlmTested } from "../lib/types";
import { Button, Callout, Card, CoralButton, Data, Explainer, Mono, Page, PageHeader, Pill } from "../components/ui";

const input = "mt-1 w-full rounded-xl border border-line bg-white px-3 py-2 text-ink disabled:bg-paper";
const lab = "text-xs font-semibold uppercase tracking-[0.08em]";

/** One setting. A secret is never shown: it is set or not set, and typing replaces it. */
function Field({ row, value, onChange }: { row: EditableSetting; value: string | undefined; onChange: (v: string | null) => void }) {
  const secret = row.kind === "secret";
  const shown = value ?? (secret ? "" : row.value ?? "");
  return (
    <div>
      <label className={lab} htmlFor={row.key}>{row.label} {secret && (row.isSet ? <Pill tone="pass">set</Pill> : <Pill tone="mute">not set</Pill>)}</label>
      <div className="flex gap-2">
        <input id={row.key} className={input} type={secret ? "password" : "text"} autoComplete="off" disabled={row.fromEnvironment}
          value={shown} placeholder={secret && row.isSet ? "•••••••• (type to replace)" : ""} onChange={(e) => onChange(e.target.value)} />
        {secret && row.isSet && !row.fromEnvironment && <Button className="mt-1" onClick={() => onChange(null)}>Clear</Button>}
      </div>
      <p className="mt-1 text-xs"><Mono>{row.key}</Mono>{row.fromEnvironment && " — set in the server's environment, which wins; change it there."} {row.help}</p>
    </div>
  );
}

function SettingsForm({ data, reload }: { data: EditableSettings; reload: () => void }) {
  const canManage = useCan("manage");
  const [edits, setEdits] = useState<Record<string, string | null>>({});
  const [err, setErr] = useState<ApiError>();
  const [saved, setSaved] = useState(false);
  const [tests, setTests] = useState<Record<string, LlmTested | "busy">>({});
  const groups = [...new Set(data.settings.map((r) => r.group))];
  const changed = Object.keys(edits).length > 0;

  const save = async () => {
    setErr(undefined); setSaved(false);
    try { await api.saveSettings(edits); setEdits({}); setSaved(true); reload(); } catch (e) { setErr(e as ApiError); }
  };
  const test = async (role: "simulator" | "judge") => {
    setTests((t) => ({ ...t, [role]: "busy" }));
    try { const out = await api.testLlm(role); setTests((t) => ({ ...t, [role]: out })); } catch (e) { setTests((t) => ({ ...t, [role]: { role, ok: false, detail: (e as ApiError).message } })); }
  };

  return (
    <div className="space-y-5">
      {!data.file && <Callout>This server reads no <Mono>.env</Mono> file (<Mono>OPSEVAL_DOTENV=false</Mono>): settings can only be changed in its environment.</Callout>}
      {groups.map((g) => {
        const role = g.startsWith("Simulator") ? "simulator" : g.startsWith("Judge") ? "judge" : null;
        const t = role ? tests[role] : undefined;
        return (
          <Card key={g} title={g} aside={role && <Button disabled={changed || t === "busy"} onClick={() => void test(role)} title={changed ? "save first" : "spends one token"}><FlaskConical size={16} />{t === "busy" ? "Testing…" : "Test"}</Button>}>
            <div className="grid gap-4 sm:grid-cols-2">{data.settings.filter((r) => r.group === g).map((r) => (
              <div key={r.key} className={r.kind === "hosts" ? "sm:col-span-2" : ""}>
                <Field row={r} value={r.key in edits ? edits[r.key] ?? "" : undefined} onChange={(v) => setEdits({ ...edits, [r.key]: v })} /></div>))}</div>
            {t && t !== "busy" && <div className="mt-3">{t.ok ? <Pill tone="pass">works</Pill> : <Pill tone="fail">failed</Pill>} <span className="text-sm">{t.detail}</span></div>}
          </Card>);
      })}
      {err && <Callout><b>{err.code}</b> {err.message}</Callout>}
      {saved && <Callout tone="info">Saved to <Mono>{data.file}</Mono> and applied to this server.</Callout>}
      <CoralButton disabled={!changed || !data.file || !canManage} onClick={() => void save()}><Save size={16} />Save changes</CoralButton>
    </div>
  );
}

export default function Models() {
  const res = useApi(api.editableSettings);
  return (
    <>
      <PageHeader title="Models & keys" sub="The simulator that plays your customer, the judge that grades the conversation, voice providers and the hosts Opseval may reach." />
      <Page>
        <Explainer><b>Any OpenAI-compatible endpoint works</b> (OpenAI, Azure, a gateway, or a local model). Keys are sent to the server and saved in its <Mono>.env</Mono> file (readable by its owner only); they never come back to the browser. Every host here must also be in <b>Allowed hosts</b>.</Explainer>
        <Data res={res}>{(d) => <SettingsForm data={d} reload={res.reload} />}</Data>
      </Page>
    </>
  );
}
