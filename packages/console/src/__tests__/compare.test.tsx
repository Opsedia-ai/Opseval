// I18: the comparison's verdict is the server's. A candidate with no regressions but missing
// scenarios is never drawn as "No regression", and dropped scenarios are named.
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Comparison, RunSummary } from "../lib/types";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
const run = (id: string): RunSummary => ({ id, suite: "smoke", startedAt: null, state: "finished", gate: "safe", passed: 1, failed: 0, unjudged: 0, flaky: 0, error: null, progress: null, origin: null, ci: null, schedule: null });

describe("comparing runs", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("draws the server's verdict and names what the comparison cannot see", async () => {
    const cmp: Comparison = {
      baseline: "b", candidate: "c", verdict: "gaps", summary: "No regression found, but the comparison cannot see: 1 scenario of the baseline not run.",
      regressed: [], improved: [], unjudged: [], added: [], removed: [{ testId: "rf-002", name: "dropped one", status: "passed" }], areas: [],
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => (url.includes("/compare") ? json(cmp) : json([run("c"), run("b")]))));
    const { default: Compare } = await import("../pages/Compare");
    render(<MemoryRouter><Compare /></MemoryRouter>);
    expect(await screen.findByText("No regression found, with gaps.")).toBeTruthy();
    expect(screen.queryByText("No regression.")).toBeNull();
    expect(screen.getByText("Not run in the candidate")).toBeTruthy();
    expect(screen.getByText("rf-002")).toBeTruthy();
  });
});
