// Proposing test cases (ADR-0062): the browser sends the description and shows the server's
// drafts; a draft is accepted only by a click, and one that does not load cannot be accepted.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GeneratedDraft } from "../lib/types";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

const DRAFT: GeneratedDraft = {
  file: "drafts/refund-damaged.yaml", id: "refund-damaged", name: "Refund for a damaged order",
  yaml: "id: refund-damaged\n", warnings: ["provenance: a generated draft nobody has accepted yet"], problems: [],
};
const BROKEN: GeneratedDraft = { ...DRAFT, file: "drafts/broken.yaml", id: null, name: null, problems: ["goal: Field required"] };

describe("proposing test cases", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends the description, lists the drafts and accepts one on a click", async () => {
    let drafts: GeneratedDraft[] = [];
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes("/scenarios/generate")) {
        drafts = [DRAFT, BROKEN];
        return json({ drafts, requested: 3, invalid: 1, dropped: ["goal: x"], notes: [] });
      }
      if (url.includes("/drafts/accept")) {
        drafts = [BROKEN];
        return json({ file: "scenarios/refund-damaged.yaml" });
      }
      void init;
      return json(drafts);
    });
    vi.stubGlobal("fetch", fetchMock);
    const { default: Propose } = await import("../pages/Propose");
    render(<MemoryRouter><Propose /></MemoryRouter>);
    await screen.findByText("No drafts waiting for review.");
    fireEvent.change(screen.getByLabelText("Agent description"), { target: { value: "A refund agent." } });
    fireEvent.click(screen.getByText("Propose test cases", { selector: "button" }));
    await screen.findByText("Refund for a damaged order");
    expect(screen.getByText(/1 of 3 proposal\(s\) dropped/)).toBeTruthy();
    const call = fetchMock.mock.calls.find(([u]) => String(u).includes("/scenarios/generate")) as unknown as [string, RequestInit];
    expect(JSON.parse(String(call[1].body))).toEqual({ source: "A refund agent.", count: 5 });
    const accepts = screen.getAllByText("Accept", { selector: "button" }) as HTMLButtonElement[];
    expect(accepts[1].disabled).toBe(true); // a draft that does not load cannot be accepted
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/accept"))).toBe(false);
    fireEvent.click(accepts[0]);
    await screen.findByText(/Accepted into the catalogue/);
    await waitFor(() => expect(screen.queryByText("Refund for a damaged order")).toBeNull());
  });
});
