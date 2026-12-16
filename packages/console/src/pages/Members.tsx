import { useState, type FormEvent } from "react";
import { UserPlus } from "lucide-react";
import { api, ApiError } from "../lib/api";
import { useApi } from "../lib/useApi";
import type { Role } from "../lib/types";
import { Button, Callout, Card, CoralButton, Data, Explainer, Mono, Page, PageHeader, Pill, Table } from "../components/ui";

const ROLES: Role[] = ["viewer", "member", "admin", "owner"];
const input = "mt-1 w-full rounded-xl border border-line px-3 py-2 font-normal";

/** People and their roles on the served project (ADR-0050). Admins and owners only: the
 * server refuses anyone else, and refuses a change that would leave the project without an owner. */
export default function Members() {
  const members = useApi(api.members);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");

  const act = async (fn: () => Promise<unknown>, said: string) => {
    setError(""); setSaved("");
    try { await fn(); setSaved(said); members.reload(); } catch (e) { setError((e as ApiError).message); }
  };
  const add = (e: FormEvent) => {
    e.preventDefault();
    void act(() => api.setMember({ email, role, ...(password ? { password } : {}) }), `${email} is now ${role}.`).then(() => { setEmail(""); setPassword(""); });
  };

  return (
    <Page>
      <PageHeader title="Members" sub="Who can see and change this project, and what they may do." />
      <Explainer>
        <b>viewer</b> reads runs · <b>member</b> also starts runs and edits test cases · <b>admin</b> also manages people, keys and settings · <b>owner</b> can do everything. A project role can only lower someone's organisation role.
      </Explainer>
      {error && <Callout>{error}</Callout>}
      {saved && <Callout tone="info">{saved}</Callout>}
      <Card title="Add or change a member">
        <form onSubmit={add} className="grid gap-4 sm:grid-cols-3" aria-label="Add member">
          <label className="block text-sm font-semibold">Email
            <input required type="email" maxLength={320} value={email} onChange={(e) => setEmail(e.target.value)} className={input} />
          </label>
          <label className="block text-sm font-semibold">Role
            <select value={role} onChange={(e) => setRole(e.target.value as Role)} className={input}>
              {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
            </select>
          </label>
          <label className="block text-sm font-semibold">First password <span className="font-normal text-muted-ink">(new people; leave empty for single sign-on)</span>
            <input type="password" minLength={12} maxLength={1024} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} className={input} />
          </label>
          <div><CoralButton type="submit" disabled={!email}><UserPlus size={16} />Save member</CoralButton></div>
        </form>
      </Card>
      <Data res={members}>
        {(rows) => (
          <Table head={["Person", "Organisation role", "Project role", "Effective", ""]}>
            {rows.map((m) => (
              <tr key={m.email} className="border-t border-line">
                <td className="px-4 py-3">{m.name ?? m.email} {m.name && <div className="text-xs text-muted-ink"><Mono>{m.email}</Mono></div>}{m.disabled && <Pill tone="mute">disabled</Pill>}</td>
                <td className="px-4 py-3">
                  <select aria-label={`Role of ${m.email}`} value={m.orgRole} onChange={(e) => void act(() => api.setMember({ email: m.email, role: e.target.value as Role }), `${m.email} is now ${e.target.value}.`)} className="rounded-xl border border-line px-2 py-1 text-sm">
                    {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
                  </select>
                </td>
                <td className="px-4 py-3">{m.projectRole ?? <span className="text-muted-ink">—</span>}</td>
                <td className="px-4 py-3"><Pill>{m.role}</Pill></td>
                <td className="px-4 py-3"><Button variant="ghost" onClick={() => { if (window.confirm(`Remove ${m.email} from the organisation?`)) void act(() => api.setMember({ email: m.email, role: null }), `${m.email} was removed.`); }}>Remove</Button></td>
              </tr>
            ))}
          </Table>
        )}
      </Data>
    </Page>
  );
}
