import type * as T from "./types";

/** An API error carries the server's machine code, so the UI can say what to do about it. */
export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public detail?: unknown) {
    super(message);
  }
}

/**
 * The API answers only requests carrying the token `opseval serve` printed (ADR-0031). The
 * printed link carries it in the fragment (never sent to a server, never in logs); it is
 * kept for this browser and dropped from the address bar.
 */
const TOKEN_KEY = "opseval.token";
function adoptToken(): string | null {
  const m = window.location.hash.match(/(?:^#|&)token=([^&]+)/);
  try {
    if (m) {
      localStorage.setItem(TOKEN_KEY, decodeURIComponent(m[1]));
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    }
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return m ? decodeURIComponent(m[1]) : null; // storage blocked: this page view only
  }
}
const token = adoptToken();

/**
 * Accounts mode (ADR-0050) has no shared token: the browser holds a session cookie, and every
 * write carries the session's CSRF token. The mode is the server's answer to
 * `GET /auth/session`, asked once before any page loads (`loadSession`). Until it is known the
 * console behaves as before (the token, if there is one).
 */
let mode: T.Session["mode"] | "unknown" = "unknown";
let csrf: string | null = null;
const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

function headersFor(method: string): Record<string, string> {
  const headers: Record<string, string> = { "content-type": "application/json" };
  if (mode !== "accounts" && token) headers.authorization = `Bearer ${token}`;
  if (mode === "accounts" && csrf && UNSAFE.has(method)) headers["x-csrf-token"] = csrf;
  return headers;
}

function adopt(session: T.Session): T.Session {
  mode = session.mode;
  csrf = session.csrfToken;
  return session;
}

/** Who the console is talking as. Accounts mode answers it without credentials; shared-token
 * mode needs the token, so a 401 there is retried with it. */
export async function loadSession(): Promise<T.Session> {
  let res: Response;
  try {
    res = await fetch("/api/v1/auth/session", { headers: { "content-type": "application/json" } });
    if (res.status === 401 && token) {
      res = await fetch("/api/v1/auth/session", { headers: { "content-type": "application/json", authorization: `Bearer ${token}` } });
    }
  } catch {
    throw new ApiError(0, "OFFLINE", "Cannot reach the Opseval API. Start it with: opseval serve");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(res.status, body.code ?? `HTTP_${res.status}`, body.message ?? `Request failed (${res.status})`);
  }
  return adopt((await res.json()) as T.Session);
}

/** One request with the token, or the ApiError that says why not: shared by JSON and binary answers. */
async function request(path: string, init?: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(`/api/v1${path}`, { ...init, headers: headersFor((init?.method ?? "GET").toUpperCase()) });
  } catch {
    throw new ApiError(0, "OFFLINE", "Cannot reach the Opseval API. Start it with: opseval serve");
  }
  if (res.status === 401 && mode === "accounts" && !path.startsWith("/auth/")) {
    // The session ended (signed out elsewhere, idle, expired): sign in again.
    window.location.assign("/login");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = body.detail;
    throw new ApiError(res.status, body.code ?? `HTTP_${res.status}`, body.message ?? (typeof detail === "string" ? detail : `Request failed (${res.status})`), detail);
  }
  return res;
}

async function call<R>(path: string, init?: RequestInit): Promise<R> {
  return (await request(path, init)).json() as Promise<R>;
}

/** A binary answer (recorded audio) as a Blob, with the same token and error handling as `call`. */
export async function callBlob(path: string): Promise<Blob> {
  return (await request(path)).blob();
}
const post = <R,>(path: string, body: unknown) => call<R>(path, { method: "POST", body: JSON.stringify(body) });

/** The dashboards' query string: empty filters are left out (the server reads them as "any"). */
export function usageParams(q: T.UsageQuery | T.DashQuery | Record<string, string>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(q)) if (v) p.set(k, v);
  return p.toString();
}

export const api = {
  health: () => call<T.Health>("/health"),
  runs: () => call<T.RunSummary[]>("/runs"),
  run: (id: string) => call<T.RunDetail>(`/runs/${encodeURIComponent(id)}`),
  attempt: (run: string, test: string, index: number) =>
    call<T.AttemptRecord>(`/runs/${encodeURIComponent(run)}/attempts/${encodeURIComponent(test)}/${index}`),
  compare: (baseline: string, candidate: string) =>
    call<T.Comparison>(`/compare?baseline=${encodeURIComponent(baseline)}&candidate=${encodeURIComponent(candidate)}`),
  trend: () => call<T.TrendPoint[]>("/trend"),
  scenarioTrend: (suite: string) =>
    call<T.ScenarioTrend>(`/trend/scenarios${suite ? `?suite=${encodeURIComponent(suite)}` : ""}`),
  usage: () => call<T.RunUsage[]>("/usage"),
  costDashboard: (q: T.UsageQuery) => call<T.CostDashboard>(`/analytics/cost?${usageParams(q)}`),
  tokensDashboard: (q: T.UsageQuery) => call<T.TokensDashboard>(`/analytics/tokens?${usageParams(q)}`),
  latencyDashboard: (q: T.DashQuery) => call<T.LatencyDashboard>(`/analytics/latency?${usageParams(q)}`),
  qualityDashboard: (q: T.DashQuery) => call<T.QualityDashboard>(`/analytics/quality?${usageParams(q)}`),
  voiceDashboard: (q: T.DashQuery) => call<T.VoiceDashboard>(`/analytics/voice?${usageParams(q)}`),
  usageDashboard: (q: T.DashQuery) => call<T.UsageDashboard>(`/analytics/usage?${usageParams(q)}`),
  prices: () => call<T.Prices>("/prices"),
  addPrice: (body: T.PriceBody) => post<T.Price>("/prices", body),
  resolvePrice: (model: string, at: string) =>
    call<T.PriceResolved>(`/prices/resolve?${usageParams({ model, at })}`),
  scenarios: () => call<T.Catalogue>("/scenarios"),
  persona: (id: string) => call<T.Persona>(`/scenarios/${encodeURIComponent(id)}/persona`),
  scenarioById: (id: string) => call<T.ScenarioSource>(`/scenarios/${encodeURIComponent(id)}/source`),
  scenarioForm: () => call<T.ScenarioForm>("/scenarios/form"),
  draftScenario: (body: T.DraftBody) => post<T.Drafted>("/scenarios/draft", body),
  scenarioEdit: (file: string) => call<T.ScenarioEdit>(`/scenarios/edit?file=${encodeURIComponent(file)}`),
  scenarioFile: (file: string) => call<T.ScenarioSource>(`/scenarios/source?file=${encodeURIComponent(file)}`),
  saveScenarioFile: (file: string, text: string, etag: string) =>
    call<T.ScenarioSource>(`/scenarios/source?file=${encodeURIComponent(file)}`, { method: "PUT", body: JSON.stringify({ text, etag }) }),
  validateScenario: (body: { text: string; file?: string; family?: string; fileName?: string }) => post<T.ScenarioCheck>("/scenarios/validate", body),
  suites: () => call<T.Suite[]>("/suites"),
  checks: () => call<T.Check[]>("/checks"),
  gate: () => call<T.GateCatalog>("/gate"),
  resolveGate: (body: T.GateBody) => post<T.GateView>("/gate/resolve", body),
  readiness: () => call<T.Readiness[]>("/readiness"),
  config: () => call<T.SettingRow[]>("/config"),
  // Connecting the agent and the settings a person may edit (ADR-0067).
  agent: () => call<T.Agent>("/agent"),
  draftAgent: (body: T.AgentDraftBody) => post<T.AgentDrafted>("/agent/draft", body),
  testAgent: (body: T.AgentTestBody) => post<T.AgentTested>("/agent/test", body),
  saveAgent: (body: { transport: T.AgentTransport; target: string; profileYaml: string }) =>
    call<T.AgentSaved>("/agent", { method: "PUT", body: JSON.stringify(body) }),
  editableSettings: () => call<T.EditableSettings>("/settings"),
  saveSettings: (values: Record<string, string | null>) =>
    call<T.EditableSettings>("/settings", { method: "PUT", body: JSON.stringify({ values }) }),
  testLlm: (role: "simulator" | "judge") => post<T.LlmTested>("/settings/test-llm", { role }),
  rehearse: (scenarioId: string, transcript: T.Turn[]) => post<T.Rehearsal>("/simulator/rehearse", { scenarioId, transcript }),
  startRun: (body: T.LaunchBody) => post<T.Launched>("/runs", body),
  cancelRun: (id: string) => post<T.Cancelled>(`/runs/${encodeURIComponent(id)}/cancel`, {}),
  saveSuite: (body: T.SuiteBody) => call<T.Suite>("/suites", { method: "PUT", body: JSON.stringify(body) }),
  importScenarios: (family: string, files: { name: string; text: string }[]) =>
    post<{ imported: string[] }>("/scenarios/import", { family, files }),
  saveNewScenario,
  // Accounts and access (ADR-0050).
  login: async (email: string, password: string) => adopt(await post<T.Session>("/auth/login", { email, password })),
  logout: () => request("/auth/logout", { method: "POST" }).then(() => undefined),
  keys: () => call<T.ApiKey[]>("/auth/keys"),
  createKey: (body: T.KeyBody) => post<T.KeyCreated>("/auth/keys", body),
  revokeKey: (publicKey: string) => request(`/auth/keys/${encodeURIComponent(publicKey)}/revoke`, { method: "POST" }).then(() => undefined),
  // Operations that were CLI-only: re-score, calibrate, retention (server/operations.py).
  rescores: (run: string) => call<T.Rescore[]>(`/runs/${encodeURIComponent(run)}/rescores`),
  rescore: (run: string, body: T.RescoreBody) => post<T.Rescore>(`/runs/${encodeURIComponent(run)}/rescore`, body),
  calibrationTargets: (run: string, scorer?: string) =>
    call<T.CalibrationTargets>(`/runs/${encodeURIComponent(run)}/calibration${scorer ? `?scorer=${encodeURIComponent(scorer)}` : ""}`),
  calibrate: (run: string, body: T.CalibrateBody) => post<T.Calibration>(`/runs/${encodeURIComponent(run)}/calibrate`, body),
  retention: (days?: number) => call<T.Retention>(`/retention${days ? `?olderThanDays=${days}` : ""}`),
  prune: (body: T.PruneBody) => post<T.Pruned>("/retention/prune", body),
  // Schedules (ADR-0064): runs on a cron, and the two kinds of alert.
  schedules: () => call<T.Schedules>("/schedules"),
  saveSchedules: (body: T.ScheduleBody) => call<T.Schedules>("/schedules", { method: "PUT", body: JSON.stringify(body) }),
  scheduleHistory: () => call<T.ScheduleHistory>("/schedules/history"),
  // Generated test cases (ADR-0062): drafts under drafts/, accepted by a person.
  drafts: () => call<T.GeneratedDraft[]>("/scenarios/drafts"),
  generate: (body: T.GenerateBody) => post<T.Generated>("/scenarios/generate", body),
  acceptDraft: (file: string) => post<T.Accepted>("/scenarios/drafts/accept", { file }),
  discardDraft: (file: string) => request("/scenarios/drafts/discard", { method: "POST", body: JSON.stringify({ file }) }).then(() => undefined),
  labels: () => call<T.CatalogueLabel[]>("/catalogue/labels"),
  moveLabel: (body: T.LabelMove) => call<{ protected: boolean }>("/catalogue/labels", { method: "PUT", body: JSON.stringify(body) }),
  protectLabel: (label: string, protect: boolean) =>
    call<T.CatalogueLabel[]>("/catalogue/labels/protection", { method: "PUT", body: JSON.stringify({ label, protected: protect }) }),
  members: () => call<T.Member[]>("/auth/members"),
  setMember: (body: T.MemberBody) => call<T.Member[]>("/auth/members", { method: "PUT", body: JSON.stringify(body) }),
};

/**
 * Write one new scenario file (the never-overwrite import) and return where the server put
 * it: a flat catalogue has no scenarios/ folder, so the path is never assumed. Shared by the
 * form and the YAML editor, so the rule after a save lives in one place.
 */
async function saveNewScenario(family: string, name: string, text: string): Promise<string> {
  const out = await post<{ imported: string[] }>("/scenarios/import", { family, files: [{ name, text }] });
  const id = out.imported[0];
  if (out.imported.length !== 1 || !id) throw new ApiError(422, "NOT_IMPORTED", "nothing was written; check the folder and file name");
  try {
    return (await call<T.ScenarioSource>(`/scenarios/${encodeURIComponent(id)}/source`)).file;
  } catch {
    // Written, but not found by its id: say so rather than invite a second save.
    throw new ApiError(0, "SAVED_NOT_LISTED", `saved as ${family}/${name}, but the catalogue does not list ${id}; open it from Test cases`);
  }
}

/**
 * A voice attempt's recorded audio as a Blob (ADR-0053): a turn by its seq, or the whole
 * call. An <audio src> cannot carry the token, so the bytes are fetched here, with it, and
 * played from a blob: URL that the component revokes. The server decrypts in memory and
 * answers no-store; an unplayable turn is an ApiError with its code (AUDIO_PRUNED, …).
 * `raw`: an undecodable agent turn's bytes, as the agent sent them.
 */
export function fetchAudio(run: string, test: string, index: number, which: number | "call", opts: { mono?: boolean; raw?: boolean } = {}): Promise<Blob> {
  const query = opts.raw ? "?raw=true" : opts.mono ? "?mono=true" : "";
  return callBlob(`/runs/${encodeURIComponent(run)}/attempts/${encodeURIComponent(test)}/${index}/audio/${which}${query}`);
}
