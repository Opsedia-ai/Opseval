// Schedules (ADR-0064): the page sends the whole list the server keeps, never invents a time
// (next runs come from the server), and draws the two kinds of alert apart.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ScheduleHistory, Schedules } from "../lib/types";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

const DATA: Schedules = {
  scheduler: { state: "running", detail: null, lastTickAt: null },
  gapHours: 24,
  suites: ["smoke", "full"],
  schedules: [
    { id: "nightly", cron: "0 2 * * *", suite: "smoke", timezone: "UTC", repeats: null, enabled: true,
      nextRunAt: "2026-12-17T02:00:00+00:00", running: null,
      last: { at: "2026-12-16T02:00:05+00:00", schedule: "nightly", kind: "finished", slot: null, runId: "r1", exitCode: 3, detail: null } },
  ],
};
const HISTORY: ScheduleHistory = {
  events: [],
  alerts: [
    { at: "2026-12-16T03:00:00+00:00", schedule: "nightly", kind: "agent_regression", message: "1 of 4 scenarios judged in both runs passed before and fail now", runId: "r2", baselineRunId: "r1", count: 1, of: 4, scenarios: ["refund-01"] },
    { at: "2026-12-16T04:00:00+00:00", schedule: "nightly", kind: "monitoring_gap", message: "no fully judged scheduled run for 25 h", runId: null, baselineRunId: "r1", count: null, of: null, scenarios: [] },
  ],
};

describe("schedules", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lists schedules, draws regressions and gaps apart, and adds one", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes("/schedules/history")) return json(HISTORY);
      if (init?.method === "PUT") return json(DATA);
      return json(DATA);
    });
    vi.stubGlobal("fetch", fetchMock);
    const { default: Page } = await import("../pages/Schedules");
    const { container } = render(<MemoryRouter><Page /></MemoryRouter>);
    await screen.findByText("0 2 * * *");
    expect(screen.getByText("finished · exit 3")).toBeTruthy();
    await screen.findByText("Agent regression");
    expect(container.querySelector('[data-kind="agent_regression"]')).not.toBeNull();
    expect(container.querySelector('[data-kind="monitoring_gap"]')).not.toBeNull();
    expect(screen.getByText("Monitoring gap", { selector: "span" })).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Schedule name"), { target: { value: "hourly" } });
    fireEvent.change(screen.getByLabelText("Suite"), { target: { value: "full" } });
    fireEvent.change(screen.getByLabelText("How often"), { target: { value: "0 * * * *" } });
    fireEvent.click(screen.getByText("Add schedule", { selector: "button" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([, i]) => (i as RequestInit | undefined)?.method === "PUT")).toBe(true));
    const put = fetchMock.mock.calls.find(([, i]) => (i as RequestInit | undefined)?.method === "PUT") as unknown as [string, RequestInit];
    const body = JSON.parse(String(put[1].body));
    expect(body.schedules.map((x: { id: string }) => x.id)).toEqual(["nightly", "hourly"]);
    expect(body.schedules[1]).toMatchObject({ cron: "0 * * * *", suite: "full", enabled: true });
    expect(JSON.stringify(body)).not.toContain("allowCommit");
  });

  it("says when this server does not run the schedules", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) =>
      url.includes("history") ? json({ events: [], alerts: [] }) : json({ ...DATA, scheduler: { state: "elsewhere", detail: null, lastTickAt: null } })));
    const { default: Page } = await import("../pages/Schedules");
    const { container } = render(<MemoryRouter><Page /></MemoryRouter>);
    await screen.findByText(/Another Opseval server/);
    expect(container.querySelector('[data-state="elsewhere"]')).not.toBeNull();
  });
});
