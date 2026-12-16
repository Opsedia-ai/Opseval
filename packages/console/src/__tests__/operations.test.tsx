// Operations that were CLI-only, now in the console: calibration is blind until the labels are
// in and an unmeasured agreement is "not measured", never 0%; retention deletes nothing until
// the person ticks runs and confirms, and sends only those.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Calibration, Retention } from "../lib/types";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const RUN = "20261002T000000Z-abc123";

function bodyOf(fetchMock: ReturnType<typeof vi.fn>, path: string): unknown {
  const call = fetchMock.mock.calls.find(([u]) => String(u).includes(path)) as unknown as [string, RequestInit] | undefined;
  return call ? JSON.parse(String(call[1].body)) : undefined;
}

describe("calibrating a judge", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("labels blind, then shows agreement with unmeasured values as not measured", async () => {
    const out: Calibration = {
      runId: RUN, status: "not_measured", summary: "too few usable labels",
      scorers: [{ scorerId: "judge.goal_achievement", status: "not_measured", reason: "too few", labels: 1, usable: 0, agreed: 0, agreement: null, kappa: null, falsePass: 0, falseFail: 0, falsePassRate: null }],
    };
    const fetchMock = vi.fn(async (url: string) => {
      if (url.includes("/calibrate")) return json(out);
      if (url.includes("scorer=")) return json({ scorers: ["judge.goal_achievement"], attempts: [{ testId: "t-001", attemptIndex: 0 }] });
      return json({ scorers: ["judge.goal_achievement"], attempts: [] });
    });
    vi.stubGlobal("fetch", fetchMock);
    const { default: Calibrate } = await import("../pages/Calibrate");
    render(<MemoryRouter initialEntries={[`/runs/${RUN}/calibrate`]}><Routes><Route path="/runs/:id/calibrate" element={<Calibrate />} /></Routes></MemoryRouter>);
    fireEvent.change(await screen.findByLabelText("Judge"), { target: { value: "judge.goal_achievement" } });
    fireEvent.click(await screen.findByLabelText("should fail"));
    expect(screen.queryByText(/passed by the judge/i)).toBeNull();
    fireEvent.click(screen.getByText(/Compare with the judge/));
    await screen.findByText("too few usable labels");
    expect(bodyOf(fetchMock, "/calibrate")).toEqual({ labels: [{ testId: "t-001", attemptIndex: 0, scorerId: "judge.goal_achievement", verdict: "failed" }] });
    expect(screen.getAllByText("not measured").length).toBeGreaterThanOrEqual(3); // agreement, rate, kappa
    expect(screen.queryByText("0%")).toBeNull();
  });
});

describe("retention", () => {
  afterEach(() => vi.unstubAllGlobals());

  const plan: Retention = {
    olderThanDays: 90, audioRetentionDays: 30, audioRuns: [],
    runs: [
      { runId: "20200101T000000Z-aaaaaa", action: "delete", reason: "older than 90 days", startedAt: "2020-01-01T00:00:00Z" },
      { runId: "20200102T000000Z-bbbbbb", action: "delete", reason: "older than 90 days", startedAt: "2020-01-02T00:00:00Z" },
      { runId: "20991231T000000Z-cccccc", action: "keep", reason: "newer", startedAt: null },
    ],
  };

  it("deletes only the ticked runs, and only after a confirmation", async () => {
    const fetchMock = vi.fn(async (url: string) => (url.includes("/prune") ? json({ deleted: ["20200101T000000Z-aaaaaa"], audioEmptied: [], kept: [], failed: [] }) : json(plan)));
    vi.stubGlobal("fetch", fetchMock);
    const { default: Retention } = await import("../pages/Retention");
    render(<MemoryRouter><Retention /></MemoryRouter>);
    expect(screen.queryByLabelText("Delete 20991231T000000Z-cccccc")).toBeNull(); // not due: no box
    fireEvent.click(await screen.findByLabelText("Delete 20200101T000000Z-aaaaaa"));
    fireEvent.click(screen.getByText(/Delete selected/));
    expect(bodyOf(fetchMock, "/prune")).toBeUndefined(); // nothing sent before the confirmation
    fireEvent.click(screen.getByText("Delete for good"));
    await waitFor(() => expect(bodyOf(fetchMock, "/prune")).toEqual({ olderThanDays: 90, runIds: ["20200101T000000Z-aaaaaa"], audioRunIds: [] }));
    expect(await screen.findByText(/Deleted 1 run/)).toBeTruthy();
  });
});
