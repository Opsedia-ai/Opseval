// ADR-0067: the agent is connected from the console. The test result keeps the core rule as
// the console draws it (a connection that failed is "not reached", never the agent's fault),
// and a secret setting is never shown, only set or not set.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Agent, AgentTested, EditableSettings } from "../lib/types";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

const agent: Agent = {
  transport: null, target: null, source: "none", profileFile: "profile.yaml",
  profileYaml: "name: bot\n", profileName: "bot", writable: true, tokenSet: false, scenarioCount: 3, problems: [],
  transports: [
    { name: "openai-chat", label: "OpenAI-compatible chat", description: "d", schemes: ["https", "http"], voice: false },
    { name: "websocket", label: "WebSocket", description: "d", schemes: ["wss", "ws"], voice: false },
  ],
};

const tested = (over: Partial<AgentTested>): AgentTested => ({ status: "ok", message: "m", latencyMs: 12, reply: null, frames: [], hint: null, ...over });

async function renderConnect(testOut: AgentTested) {
  const fetchMock = vi.fn(async (url: string) => (url.endsWith("/agent/test") ? json(testOut) : json(agent)));
  vi.stubGlobal("fetch", fetchMock);
  const { default: Connect } = await import("../pages/Connect");
  render(<MemoryRouter><Connect /></MemoryRouter>);
  await screen.findByLabelText("Agent URL");
  fireEvent.change(screen.getByLabelText("Agent URL"), { target: { value: "https://agent.test/v1" } });
  fireEvent.click(screen.getByText("Send test message"));
  return fetchMock;
}

describe("connecting the agent", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows the agent's reply and the latency when it answered", async () => {
    await renderConnect(tested({ reply: "Hi, how can I help?" }));
    expect(await screen.findByText("connected")).toBeTruthy();
    expect(screen.getByText("Hi, how can I help?")).toBeTruthy();
    expect(screen.getByText("12 ms")).toBeTruthy();
  });

  it("calls a failed connection not reached, with latency not measured, never a failure", async () => {
    await renderConnect(tested({ status: "unreachable", latencyMs: null, message: "could not talk to it (not judged)" }));
    expect(await screen.findByText("not reached")).toBeTruthy();
    expect(screen.getByText("latency not measured")).toBeTruthy();
    expect(screen.queryByText("no reply")).toBeNull();
  });

  it("shows how to fix a reply the profile could not read", async () => {
    await renderConnect(tested({ status: "unread", hint: "the reply has no 'text' field" }));
    expect(await screen.findByText("reply not read")).toBeTruthy();
    expect(screen.getByText(/the reply has no 'text' field/)).toBeTruthy();
  });

  it("sends the chosen transport, the URL and the profile", async () => {
    const fetchMock = await renderConnect(tested({}));
    await screen.findByTestId("agent-test");
    const call = fetchMock.mock.calls.find(([u]) => String(u).endsWith("/agent/test")) as unknown as [string, RequestInit];
    expect(JSON.parse(String(call[1].body))).toMatchObject({ transport: "openai-chat", target: "https://agent.test/v1", profileYaml: "name: bot\n" });
  });
});

describe("models and keys", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("never shows a secret's value, only whether it is set", async () => {
    const settings: EditableSettings = { file: "/srv/.env", settings: [
      { key: "OPSEVAL_JUDGE_API_KEY", group: "Judge (grades the conversation)", label: "API key", help: "", kind: "secret", value: null, isSet: true, fromEnvironment: false },
      { key: "OPSEVAL_JUDGE_MODEL", group: "Judge (grades the conversation)", label: "Model", help: "", kind: "text", value: "judge-1", isSet: true, fromEnvironment: false },
    ] };
    vi.stubGlobal("fetch", vi.fn(async () => json(settings)));
    const { default: Models } = await import("../pages/Models");
    render(<MemoryRouter><Models /></MemoryRouter>);
    const key = (await screen.findByLabelText(/API key/)) as HTMLInputElement;
    expect(key.value).toBe("");
    expect(key.type).toBe("password");
    expect(screen.getByText("set")).toBeTruthy();
    expect((screen.getByLabelText(/Model/) as HTMLInputElement).value).toBe("judge-1");
    await waitFor(() => expect(screen.getByText("Save changes").closest("button")?.disabled).toBe(true));
  });
});
