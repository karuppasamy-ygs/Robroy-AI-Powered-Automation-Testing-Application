import { useState } from "react";
import { api, type Meta, type SiteInfo } from "../api";
import SiteLogo from "./SiteLogo";

export default function Logins({ meta, onChange }: { meta: Meta; onChange: () => void }) {
  return (
    <section className="card p-4 sm:p-6">
      <h1 className="text-xl font-semibold text-slate-900">Admin logins</h1>
      <p className="mt-1 max-w-3xl text-sm text-slate-600">
        With a Drupal admin login the platform can also test the admin pages, the status report and the log, and create and delete a test page on Dev.
        Logins are encrypted before they are saved on this server. The key is kept outside the project. A saved login is never shown again, not here, not in reports,
        and it is not sent to an AI model. Use a separate test account, not your personal one.
      </p>
      <div className="mt-5 divide-y divide-slate-200">
        {meta.sites.map((s) => (
          <div key={s.key} className="grid gap-4 py-4 lg:grid-cols-[220px_1fr_1fr]">
            <div className="flex items-center gap-3 self-start"><SiteLogo site={s.key} /><span className="font-medium text-slate-900">{s.name}</span></div>
            <LoginForm site={s} env="dev" saved={s.admin_dev} onChange={onChange} />
            <LoginForm site={s} env="live" saved={s.admin_live} onChange={onChange} />
          </div>
        ))}
      </div>
    </section>
  );
}

function LoginForm({ site, env, saved, onChange }: { site: SiteInfo; env: "dev" | "live"; saved: boolean; onChange: () => void }) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const id = `${site.key}-${env}`;
  const label = env === "dev" ? "Dev" : "Live";

  async function act(what: string, job: () => Promise<{ ok: boolean; text: string }>) {
    setBusy(what);
    setNote(null);
    try { setNote(await job()); } catch (e) { setNote({ ok: false, text: e instanceof Error ? e.message : String(e) }); }
    setBusy("");
    onChange();
  }
  const test = async () => {
    const r = await api.testLogin(site.key, env);
    return { ok: r.ok, text: r.ok ? "Login works." : r.reason };
  };
  const save = (e: React.FormEvent) => {
    e.preventDefault();
    act("Saving and testing…", async () => {
      await api.saveLogin(site.key, env, name, password);
      setPassword(""); setName(""); setOpen(false);
      const r = await test();
      return { ok: r.ok, text: r.ok ? "Saved. Login works." : `Saved, but the login does not work: ${r.text}` };
    });
  };

  return (
    <div className="text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <b className="font-medium text-slate-900">{label}</b>
        <span className={`chip ${saved ? "bg-emerald-100 text-emerald-800" : "bg-slate-200 text-slate-700"}`}>{saved ? "Saved" : "Not set"}</span>
        <button className="text-xs font-medium text-indigo-700 underline" onClick={() => setOpen((v) => !v)}>{saved ? "Replace" : "Add"}</button>
        {saved && <button className="text-xs font-medium text-indigo-700 underline disabled:opacity-50" disabled={!!busy} onClick={() => act("Testing…", test)}>Test login</button>}
        {saved && <button className="text-xs font-medium text-red-700 underline disabled:opacity-50" disabled={!!busy}
          onClick={() => act("Removing…", async () => { await api.removeLogin(site.key, env); return { ok: true, text: "Removed." }; })}>Remove</button>}
      </div>
      {open && (
        <form onSubmit={save} className="mt-2 grid gap-2" autoComplete="off">
          <label className="text-xs text-slate-600" htmlFor={`${id}-u`}>User name
            <input id={`${id}-u`} required value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" className="mt-0.5 w-full rounded-lg border border-slate-300 px-2 py-1.5 text-sm text-slate-900" /></label>
          <label className="text-xs text-slate-600" htmlFor={`${id}-p`}>Password
            <input id={`${id}-p`} required type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" className="mt-0.5 w-full rounded-lg border border-slate-300 px-2 py-1.5 text-sm text-slate-900" /></label>
          <div className="flex flex-wrap gap-2">
            <button className="btn btn-primary w-fit" disabled={!!busy || !name.trim() || !password}>Save and test</button>
            <button type="button" className="btn btn-ghost w-fit" disabled={!!busy} onClick={() => { setOpen(false); setName(""); setPassword(""); }}>Cancel</button>
          </div>
        </form>
      )}
      {busy && <p className="mt-1 text-xs text-slate-500">{busy}</p>}
      {note && <p className={`mt-1 text-xs ${note.ok ? "text-emerald-700" : "text-red-700"}`} role="status">{note.text}</p>}
    </div>
  );
}
