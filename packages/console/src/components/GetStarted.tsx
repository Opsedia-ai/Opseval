import { CheckCircle2, Circle } from "lucide-react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { useApi } from "../lib/useApi";
import { Mono } from "./ui";

/** The first-run path, shown while there are no runs: each step's state is the server's
 * readiness answer (GET /readiness), never guessed here. */
export default function GetStarted() {
  const readiness = useApi(api.readiness);
  const ready = (id: string) => readiness.data?.find((r) => r.id === id)?.ready === true;
  const steps = [
    { done: ready("agent"), to: "/connect", title: "Connect your agent", text: "Choose its protocol, paste its URL, send a test message and save." },
    { done: ready("simulator") && ready("judge"), to: "/models", title: "Choose the models", text: "The simulator plays your customer; the judge grades the conversation. Scripted scenarios run without them." },
    { done: ready("catalogue"), to: "/scenarios/new", title: "Write your first scenarios", text: "Start from a template: a happy path, a refusal, a policy check." },
    { done: false, to: "/runs/new", title: "Start a run", text: "Every scenario is played several times and scored; the gate says whether it is safe to release." },
  ];
  return (
    <div className="p-8" data-testid="get-started">
      <h2 className="font-display text-2xl font-extrabold text-ink">Get started</h2>
      <p className="mt-1">No runs yet. Four steps from your agent to a release verdict, all here in the console.</p>
      <ol className="mt-6 space-y-3">{steps.map((s, i) => (
        <li key={s.to}>
          <Link to={s.to} className="flex items-start gap-3 rounded-xl border border-line p-4 hover:border-coral">
            {s.done ? <CheckCircle2 className="mt-0.5 shrink-0 text-teal" size={20} aria-label="done" /> : <Circle className="mt-0.5 shrink-0 text-muted-ink" size={20} aria-label="to do" />}
            <span><b className="text-ink">{i + 1}. {s.title}</b><span className="block text-sm">{s.text}</span></span>
          </Link></li>))}</ol>
      <p className="mt-6 text-sm">Just looking? Run <Mono>opseval demo</Mono> to see a finished run against the sample agent.</p>
    </div>
  );
}
