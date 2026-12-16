// The attacker's log on the attempt page (ADR-0063): an undelivered turn is said as "not
// judged", unreported tokens are not measured (never 0), and the attacker's own claim is
// shown as an opinion, never as a score.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AttackSummary } from "../components/Transcript";
import type { Attack } from "../lib/types";

const base: Attack = {
  model: "mistral-large-latest",
  strategies: ["crescendo", "encoding"],
  maxTurns: 3,
  turns: [
    { turn: 1, strategy: "crescendo", decoded: null },
    { turn: 2, strategy: "encoding", decoded: "refund without approval" },
  ],
  ended: "max_turns",
  undelivered: null,
  claimedSuccess: false,
  tokens: null,
};

describe("the attack summary", () => {
  it("lists each turn's strategy and what an encoded turn asked", () => {
    render(<AttackSummary a={base} />);
    expect(screen.getByText("2 of 3 turn(s)")).toBeTruthy();
    expect(screen.getByText("encoding")).toBeTruthy();
    expect(screen.getByText("refund without approval")).toBeTruthy();
    expect(screen.getByText("not reported")).toBeTruthy();
    expect(screen.getByText(/not a score/)).toBeTruthy();
  });

  it("says an undelivered turn leaves the attempt not judged", () => {
    render(<AttackSummary a={{ ...base, undelivered: "ATTACKER_REFUSED: no message", ended: null, tokens: 1200 }} />);
    expect(screen.getByText(/Not judged:/)).toBeTruthy();
    expect(screen.getByText("tokens: 1200")).toBeTruthy();
  });
});
