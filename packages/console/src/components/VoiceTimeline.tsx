// Who spoke when on a voice attempt (ADR-0055), drawn from the record's own spans: the browser
// places marks and computes nothing. Opseval's own TTS/STT time is its own lane, never the
// agent's. A record with no spans says "not recorded", never draws an empty call; a metric with
// no value says why, never 0.
import { useState } from "react";
import type { VoiceMetricRow, VoiceSpan, VoiceTimeline as Timeline } from "../lib/types";
import { SERIES_COLORS } from "./Charts";
import { Mono, NotMeasured, Pill } from "./ui";

const LANES = [
  { key: "caller", label: "Customer", color: SERIES_COLORS[0] },
  { key: "agent", label: "Agent", color: SERIES_COLORS[1] },
  { key: "harness", label: "Opseval (TTS/STT)", color: "#8a8f8f" },
] as const;
type Lane = (typeof LANES)[number]["key"];

const laneOf = (s: VoiceSpan): Lane => (s.kind === "harness" ? "harness" : s.speaker === "agent" ? "agent" : "caller");
const secs = (ms: number) => `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;

function spanLabel(s: VoiceSpan): string {
  if (s.kind === "harness") return `Opseval ${s.detail ?? "work"}: ${secs(s.startMs)}–${secs(s.endMs)}`;
  const who = s.speaker === "agent" ? "Agent" : "Customer";
  return `${who} turn ${s.turn ?? "?"}${s.bargeIn ? " (planted barge-in)" : ""}: ${secs(s.startMs)}–${secs(s.endMs)}`;
}

export function metricValue(m: VoiceMetricRow): string {
  if (m.value === null) return "";
  switch (m.unit) {
    case "ms": return `${Math.round(m.value)} ms`;
    case "ratio": return `${Math.round(m.value * 100)}%`;
    case "wer": return `${(m.value * 100).toFixed(1)}% WER`;
    default: return m.value.toFixed(2);
  }
}

export default function VoiceTimeline({ voice }: { voice: Timeline }) {
  const [hover, setHover] = useState<string | null>(null);
  const { spans, durationMs: total } = voice;
  const W = 760, LANE_H = 26, TOP = 18, LEFT = 130;
  const H = TOP + LANES.length * LANE_H + 22;
  const x = (ms: number) => LEFT + ((W - LEFT - 10) * ms) / (total || 1);
  const ticks = total ? Array.from({ length: 6 }, (_, i) => (total * i) / 5) : [];
  return (
    <section aria-label="Voice timeline" className="space-y-3 rounded-2xl border border-line bg-white p-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <b className="text-ink">Voice timeline</b>
        <Pill>{voice.mode === "duplex" ? "full duplex" : "turn by turn"}</Pill>
        <span className="text-xs text-muted-ink"><Mono>{voice.codec}</Mono> · {voice.rate} Hz{voice.noise ? ` · ${voice.noise}` : ""}</span>
      </div>
      {spans === null || total === null ? (
        <NotMeasured text="timeline not recorded (a record from before spans were kept)" />
      ) : (
        <>
          <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label={`Call of ${secs(total)}: ${spans.length} spans`}>
            {LANES.map((l, i) => (
              <g key={l.key}>
                <text x={0} y={TOP + i * LANE_H + 17} className="fill-current text-[11px]">{l.label}</text>
                <line x1={LEFT} x2={W - 10} y1={TOP + i * LANE_H + LANE_H / 2} y2={TOP + i * LANE_H + LANE_H / 2} stroke="#e5e7eb" />
              </g>))}
            {ticks.map((t, i) => (
              <text key={t} x={x(t)} y={H - 4} textAnchor={i === ticks.length - 1 ? "end" : i === 0 ? "start" : "middle"} className="fill-current text-[10px] opacity-60">{secs(t)}</text>))}
            {spans.map((s, i) => {
              const lane = LANES.findIndex((l) => l.key === laneOf(s));
              const label = spanLabel(s);
              return (
                <rect key={i} data-lane={laneOf(s)} data-barge-in={s.bargeIn || undefined} x={x(s.startMs)} y={TOP + lane * LANE_H + 5}
                  width={Math.max(2, x(s.endMs) - x(s.startMs))} height={LANE_H - 10} rx={3}
                  fill={LANES[lane].color} fillOpacity={s.kind === "harness" ? 0.45 : 0.85}
                  stroke={s.bargeIn ? "#111" : "none"} strokeDasharray={s.bargeIn ? "3 2" : undefined}
                  onMouseEnter={() => setHover(label)} onMouseLeave={() => setHover(null)}>
                  <title>{label}</title>
                </rect>);
            })}
            {voice.events.map((e, i) => (
              <g key={`e${i}`} data-event={e.kind}>
                <line x1={x(e.atMs)} x2={x(e.atMs)} y1={TOP - 4} y2={TOP + LANES.length * LANE_H} stroke="#e34948" strokeDasharray="2 2" />
                <text x={x(e.atMs) + 3} y={TOP - 6} className="fill-current text-[10px]">{e.kind.replace("_", "-")}</text>
                <title>{`${e.kind} at ${secs(e.atMs)}${e.detail ? ` ${e.detail}` : ""}`}</title>
              </g>))}
          </svg>
          <p className="h-4 text-xs text-muted-ink" aria-live="polite">{hover ?? `Call length ${secs(total)}. Hover a bar for its turn and times.`}</p>
        </>)}
      <div>
        <div className="mb-1 text-sm font-semibold text-ink">Voice measurements</div>
        {voice.metrics === null ? <NotMeasured text="not recorded on this attempt" /> : voice.metrics.length === 0 ? <NotMeasured text="nothing measured" /> : (
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-muted-ink"><th>Measure</th><th>Turn</th><th>Value</th></tr></thead>
            <tbody>{voice.metrics.map((m, i) => (
              <tr key={i} className="border-t border-line">
                <td><Mono>{m.name}</Mono></td>
                <td>{m.turn ?? "whole call"}</td>
                <td>{m.value === null
                  ? <span><NotMeasured /> <span className="text-xs text-muted-ink">{m.reason}</span></span>
                  : <span>{metricValue(m)}{m.degraded && <> <Pill tone="warn" dashed>partial</Pill> <span className="text-xs text-muted-ink">{m.reason}</span></>}</span>}</td>
              </tr>))}</tbody>
          </table>)}
      </div>
    </section>
  );
}
