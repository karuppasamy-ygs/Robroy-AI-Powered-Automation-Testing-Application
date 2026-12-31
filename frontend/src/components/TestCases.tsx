import { useEffect, useState } from "react";
import { api, dateText, envText, timeText, type Meta, type TestCaseRun } from "../api";
import { Tests } from "./ReportView";
import SiteLogo from "./SiteLogo";

/** Every written test case of the newest runs, without opening a report. */
export default function TestCases({ meta }: { meta: Meta }) {
  const [runs, setRuns] = useState<TestCaseRun[] | null>(null);
  const [site, setSite] = useState("");
  const [error, setError] = useState("");
  useEffect(() => { api.testCases().then(setRuns).catch((e) => setError(String(e.message ?? e))); }, []);
  const shown = (runs ?? []).filter((r) => !site || r.site === site);
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
      <div className="card flex flex-wrap items-center gap-3 p-4 sm:p-5">
        <h1 className="text-xl font-semibold text-slate-900">Test cases</h1>
        <select aria-label="Site" value={site} onChange={(e) => setSite(e.target.value)} className="rounded-lg border border-slate-300 px-2 py-1.5 text-sm sm:ml-auto">
          <option value="">All sites</option>
          {meta.sites.map((s) => <option key={s.key} value={s.key}>{s.name}</option>)}
        </select>
      </div>
      {error && <div className="card border-red-200 bg-red-50 p-4 text-sm text-red-800">The test cases could not be loaded: {error}</div>}
      {runs && shown.length === 0 && <div className="card p-4 text-sm text-slate-600">No test cases yet. They appear here after the first finished run.</div>}
      {shown.map((r) => (
        <section key={r.run_id} className="grid grid-cols-[minmax(0,1fr)] gap-2">
          <a href={`#/runs/${r.run_id}`} className="flex flex-wrap items-center gap-2 text-sm text-slate-700 hover:underline">
            <SiteLogo site={r.site} small /><b className="font-semibold text-slate-900">{meta.sites.find((s) => s.key === r.site)?.name ?? r.site}</b>
            <span>{dateText(r.created_at)}, {timeText(r.created_at)} · {r.label} · {envText(r.env)}{r.prompt && ` · “${r.prompt}”`}</span>
          </a>
          {r.tests.length > 0 ? <Tests tests={r.tests} runId={r.run_id} repData={r.rep_data} /> : <p className="card p-4 text-sm text-slate-600">This run only opened pages and wrote no separate test cases.</p>}
        </section>
      ))}
    </div>
  );
}
