// The voice timeline places the record's spans and says what was not measured; it never
// draws an empty call for an old record, and never shows an unmeasured metric as 0.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import VoiceTimeline, { metricValue } from "../components/VoiceTimeline";
import type { VoiceTimeline as T } from "../lib/types";

const base: T = { mode: "duplex", codec: "pcm16", rate: 16000, durationMs: 1500, spans: [], events: [], metrics: [], noise: null };

describe("the voice timeline", () => {
  it("puts each span in its own lane, and Opseval's work apart from the agent's", () => {
    const { container } = render(<VoiceTimeline voice={{
      ...base,
      spans: [
        { kind: "speech", speaker: "caller", startMs: 0, endMs: 400, turn: 1, bargeIn: false, detail: null },
        { kind: "harness", speaker: null, startMs: 400, endMs: 500, turn: null, bargeIn: false, detail: "stt" },
        { kind: "speech", speaker: "agent", startMs: 600, endMs: 1200, turn: 1, bargeIn: false, detail: null },
        { kind: "speech", speaker: "caller", startMs: 900, endMs: 1500, turn: 2, bargeIn: true, detail: null },
      ],
      events: [{ atMs: 900, kind: "barge_in", speaker: "agent", detail: "(turn 1)" }],
    }} />);
    const lanes = [...container.querySelectorAll("rect")].map((r) => r.getAttribute("data-lane"));
    expect(lanes).toEqual(["caller", "harness", "agent", "caller"]);
    expect(container.querySelectorAll("rect[data-barge-in]").length).toBe(1);
    expect(container.querySelector('[data-event="barge_in"]')).not.toBeNull();
    expect(screen.getByText("full duplex")).toBeTruthy();
  });

  it("says an old record's timeline was not recorded, instead of an empty call", () => {
    const { container } = render(<VoiceTimeline voice={{ ...base, spans: null, durationMs: null, metrics: null }} />);
    expect(container.querySelector("svg")).toBeNull();
    expect(screen.getByText(/timeline not recorded/)).toBeTruthy();
    expect(screen.getByText(/not recorded on this attempt/)).toBeTruthy();
  });

  it("shows an unmeasured metric with its reason, never 0", () => {
    render(<VoiceTimeline voice={{ ...base, metrics: [
      { name: "voice.barge_in_yield_ms", turn: null, value: null, unit: "ms", degraded: false, reason: "NOT_MEASURABLE: none planted" },
      { name: "voice.dead_air_ms", turn: 1, value: 0, unit: "ms", degraded: true, reason: "UNPLACEABLE: gap left out" },
    ] }} />);
    expect(screen.getByText("NOT_MEASURABLE: none planted")).toBeTruthy();
    expect(screen.getByText("0 ms")).toBeTruthy(); // a measured 0 is a real 0
    expect(screen.getByText("partial")).toBeTruthy();
    expect(metricValue({ name: "x", turn: null, value: null, unit: "ms", degraded: false, reason: "r" })).toBe("");
  });
});
