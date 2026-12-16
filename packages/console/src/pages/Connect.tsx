import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { CheckCircle2, Plug, Save, Send, Wand2 } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useApi } from "../lib/useApi";
import { useCan } from "../lib/session";
import type { Agent, AgentDraftBody, AgentTested, AgentTransport } from "../lib/types";
import { Button, Callout, Card, CoralButton, Data, Explainer, Mono, NotMeasured, Page, PageHeader, Pill } from "../components/ui";

const input = "mt-1 w-full rounded-xl border border-line bg-white px-3 py-2 text-ink";
const lab = "text-xs font-semibold uppercase tracking-[0.08em]";

/** What a test result means for the person, in the core rule's words: only no_reply and an
 * error frame are the agent's; a lost connection or a setting is never counted against it. */
const STATUS: Record<AgentTested["status"], { tone: "pass" | "fail" | "warn" | "mute"; label: string }> = {
  ok: { tone: "pass", label: "connected" },
  reachable: { tone: "pass", label: "reachable" },
  unread: { tone: "warn", label: "reply not read" },
  no_reply: { tone: "fail", label: "no reply" },
  agent_error: { tone: "fail", label: "agent error" },
  unreachable: { tone: "mute", label: "not reached" },
  config_error: { tone: "warn", label: "setup problem" },
};

const PLACEHOLDER: Record<string, string> = {
  "openai-chat": "https://your-agent.example.com/v1",
  "http-json": "https://your-agent.example.com/chat",
  sse: "https://your-agent.example.com/stream",
  websocket: "wss://your-agent.example.com/ws",
  "audio-ws": "wss://your-agent.example.com/voice",
  "audio-http": "https://your-agent.example.com/voice",
};

/** The quick setup's answers. The server turns them into profile YAML (POST /agent/draft). */
function QuickSetup({ transport, onDraft }: { transport: AgentTransport; onDraft: (yaml: string) => void }) {
  const [f, setF] = useState<AgentDraftBody>({ transport, name: "my-agent", model: "default", requestTemplate: '{"type": "user_message", "text": "{text}"}', textField: "text", kindField: "type", messageKind: "message", errorKind: "error", sessionIdField: "", turnEndField: "", turnQuietMs: 800 });
  const [problems, setProblems] = useState<string[]>([]);
  const [err, setErr] = useState<ApiError>();
  const set = (k: keyof AgentDraftBody) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const chat = transport === "openai-chat";
  const write = async () => {
    setErr(undefined);
    try {
      const out = await api.draftAgent({ ...f, transport, turnQuietMs: Number(f.turnQuietMs) || 0 });
      setProblems(out.problems);
      onDraft(out.yaml);
    } catch (e) { setErr(e as ApiError); }
  };
  return (
    <div className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <div><label className={lab}>Agent name</label><input className={input} value={f.name} onChange={set("name")} /></div>
        <div><label className={lab}>Agent's own model (optional)</label><input className={input} value={f.sutModel ?? ""} onChange={set("sutModel")} placeholder="e.g. gpt-4o, so a judge from the same family is refused" /></div>
      </div>
      {chat ? (
        <div className="grid gap-3 sm:grid-cols-2">
          <div><label className={lab}>Model sent in the request</label><input className={input} value={f.model} onChange={set("model")} /></div>
          <div className="sm:col-span-2"><label className={lab}>System prompt (optional)</label><textarea className={`${input} h-20`} value={f.systemPrompt ?? ""} onChange={set("systemPrompt")} /></div>
        </div>
      ) : (
        <>
          <div><label className={lab}>What one customer message looks like (JSON; <Mono>"{"{text}"}"</Mono> is where the words go)</label>
            <textarea className={`${input} h-20 font-mono text-[13px]`} value={f.requestTemplate} onChange={set("requestTemplate")} /></div>
          <div className="grid gap-3 sm:grid-cols-3">
            <div><label className={lab}>Reply text field</label><input className={input} value={f.textField} onChange={set("textField")} /></div>
            <div><label className={lab}>Frame type field</label><input className={input} value={f.kindField ?? ""} onChange={set("kindField")} placeholder="blank: none" /></div>
            <div><label className={lab}>Session id field</label><input className={input} value={f.sessionIdField ?? ""} onChange={set("sessionIdField")} placeholder="blank: none" /></div>
            <div><label className={lab}>Type of a reply</label><input className={input} value={f.messageKind ?? ""} onChange={set("messageKind")} /></div>
            <div><label className={lab}>Type of an error</label><input className={input} value={f.errorKind ?? ""} onChange={set("errorKind")} /></div>
            <div><label className={lab}>Quiet ms that end a turn</label><input type="number" className={input} value={f.turnQuietMs} onChange={set("turnQuietMs")} /></div>
          </div>
        </>
      )}
      <Button onClick={() => void write()}><Wand2 size={16} />Write the profile</Button>
      {err && <Callout><b>{err.code}</b> {err.message}</Callout>}
      {problems.length > 0 && <Callout>{problems.map((p) => <div key={p}>{p}</div>)}</Callout>}
    </div>
  );
}

function TestResult({ out }: { out: AgentTested }) {
  const st = STATUS[out.status];
  return (
    <div className="space-y-3" data-testid="agent-test">
      <div className="flex flex-wrap items-center gap-3"><Pill tone={st.tone}>{st.label}</Pill><span className="text-ink">{out.message}</span>
        {out.latencyMs === null ? <NotMeasured text="latency not measured" /> : <Pill>{Math.round(out.latencyMs)} ms</Pill>}</div>
      {out.reply && <div className="rounded-xl bg-teal-50 p-3 text-ink"><b>Agent:</b> {out.reply}</div>}
      {out.hint && <Callout tone="info"><b>How to fix:</b> {out.hint}</Callout>}
      {out.frames.length > 0 && (
        <details open={out.status !== "ok"}><summary className="cursor-pointer text-sm font-semibold">Frames ({out.frames.length})</summary>
          <ul className="mt-2 space-y-2">{out.frames.map((fr, i) => (
            <li key={i} className="rounded-xl border border-line p-2">
              <div className="mb-1 flex gap-2 text-xs"><Pill>{fr.direction}</Pill><Pill tone="mute">{fr.kind}</Pill>{fr.fields.length > 0 && <span className="font-mono">fields: {fr.fields.join(", ")}</span>}</div>
              <pre className="overflow-x-auto font-mono text-[12px] text-ink">{fr.raw}</pre></li>))}</ul></details>)}
    </div>
  );
}

function ConnectForm({ agent, reload }: { agent: Agent; reload: () => void }) {
  const canSave = useCan("manage");
  const canTest = useCan("runs:start");
  const [transport, setTransport] = useState<AgentTransport>(agent.transport ?? "openai-chat");
  const [target, setTarget] = useState("");
  const [yaml, setYaml] = useState(agent.profileYaml ?? "");
  const [token, setToken] = useState("");
  const [message, setMessage] = useState("Hello! What can you help me with?");
  const [tested, setTested] = useState<AgentTested>();
  const [warnings, setWarnings] = useState<string[]>();
  const [err, setErr] = useState<ApiError>();
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (!yaml && agent.profileYaml) setYaml(agent.profileYaml); }, [agent.profileYaml, yaml]);
  const choice = agent.transports.find((t) => t.name === transport);

  const test = async () => {
    setBusy(true); setErr(undefined); setTested(undefined);
    try { setTested(await api.testAgent({ transport, target, profileYaml: yaml, message, token: token || null })); } catch (e) { setErr(e as ApiError); }
    setBusy(false);
  };
  const save = async () => {
    setBusy(true); setErr(undefined);
    try { const out = await api.saveAgent({ transport, target, profileYaml: yaml }); setWarnings(out.warnings); reload(); } catch (e) { setErr(e as ApiError); }
    setBusy(false);
  };

  return (
    <div className="grid gap-5 lg:grid-cols-[3fr_2fr]">
      <div className="space-y-5">
        <Card title="1. How Opseval talks to your agent">
          <div className="grid gap-2 sm:grid-cols-2">{agent.transports.map((t) => (
            <label key={t.name} className={`flex cursor-pointer gap-3 rounded-xl border p-3 ${t.name === transport ? "border-coral bg-coral/5" : "border-line"}`}>
              <input type="radio" name="transport" className="mt-1 accent-coral" checked={t.name === transport} onChange={() => setTransport(t.name)} />
              <span><b className="text-ink">{t.label}</b>{t.voice && <> <Pill tone="mute">voice</Pill></>}<span className="block text-sm">{t.description}</span></span></label>))}</div>
          <label className={`${lab} mt-4 block`}>Agent URL</label>
          <input className={input} value={target} onChange={(e) => setTarget(e.target.value)} placeholder={PLACEHOLDER[transport]} aria-label="Agent URL" />
          {choice && <p className="mt-1 text-sm">Takes {choice.schemes.map((s) => `${s}://`).join(" or ")}; a plain scheme only on localhost. The host must be in <Link to="/models" className="underline">Allowed hosts</Link>.</p>}
          {agent.target && <p className="mt-2 text-sm">Connected now: <Mono>{agent.target}</Mono> over <Mono>{agent.transport}</Mono>.</p>}
        </Card>
        <Card title="2. What its messages look like">
          <QuickSetup key={transport} transport={transport} onDraft={setYaml} />
          <label className={`${lab} mt-5 block`}>Profile ({agent.profileFile ?? "profile.yaml"})</label>
          <textarea className={`${input} h-72 font-mono text-[13px]`} value={yaml} onChange={(e) => setYaml(e.target.value)} spellCheck={false} aria-label="Profile YAML" />
          <p className="mt-1 text-sm">The profile tells Opseval how to read your agent's frames: where the words are, which frames are errors, checkpoints and results. The quick setup writes it; you can edit it here.</p>
        </Card>
      </div>
      <div className="space-y-5">
        <Card title="3. Send a test message">
          <label className={lab}>Message</label>
          <input className={input} value={message} onChange={(e) => setMessage(e.target.value)} />
          <label className={`${lab} mt-3 block`}>Agent token for this test (optional)</label>
          <input type="password" className={input} value={token} onChange={(e) => setToken(e.target.value)} placeholder={agent.tokenSet ? "blank uses the saved token" : "not stored; save one in Models & keys"} autoComplete="off" />
          <CoralButton className="mt-4 w-full" disabled={busy || !target || !yaml || !canTest} onClick={() => void test()}><Send size={16} />Send test message</CoralButton>
          <p className="mt-2 text-sm">One real message over the real transport. Nothing is saved or scored.</p>
        </Card>
        {tested && <Card title="Result"><TestResult out={tested} /></Card>}
        <Card title="4. Save the connection">
          {!agent.writable && <Callout>This catalogue is read-only (the built-in demo). Start <Mono>opseval serve --catalogue ./my-catalogue</Mono> to connect your own agent.</Callout>}
          <CoralButton className="w-full" disabled={busy || !target || !yaml || !agent.writable || !canSave} onClick={() => void save()}><Save size={16} />Save and use for runs</CoralButton>
          <p className="mt-2 text-sm">Writes <Mono>profile.yaml</Mono> and <Mono>agent.yaml</Mono> in the catalogue. Runs from this console use them at once, and so does <Mono>opseval run</Mono> without <Mono>--target</Mono>, so CI reaches the same agent.</p>
          {warnings && warnings.length === 0 && <div className="mt-3 flex items-center gap-2 text-ink"><CheckCircle2 size={18} className="text-teal" />Saved. <Link to="/scenarios/new" className="font-semibold underline">Write a first scenario</Link> or <Link to="/runs/new" className="font-semibold underline">start a run</Link>.</div>}
          {warnings && warnings.map((w) => <Callout key={w}>{w}</Callout>)}
        </Card>
        {err && <Callout><b>{err.code}</b> {err.message}</Callout>}
      </div>
    </div>
  );
}

export default function Connect() {
  const agent = useApi(api.agent);
  return (
    <>
      <PageHeader title="Connect your agent" sub="Point Opseval at your agent, check it answers, and save the connection." aside={<Pill tone="mute"><Plug size={14} /> {agent.data?.target ? "connected" : "not connected"}</Pill>} />
      <Page>
        <Explainer><b>Opseval tests your agent from the outside, over its real protocol.</b> Choose how it is reached, describe its messages, send one test message to see exactly what comes back, then save. Your agent's code is never touched.</Explainer>
        <Data res={agent}>{(a) => (<>
          {a.problems.map((p) => <Callout key={p}>{p}</Callout>)}
          <ConnectForm agent={a} reload={agent.reload} />
        </>)}</Data>
      </Page>
    </>
  );
}
