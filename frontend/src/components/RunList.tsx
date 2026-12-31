import { useState } from "react";
import { api, between, dateText, duration, envText, resultText, statusStyle, statusWord, timeText, verdictStyle, type RunBrief, type RepData, type SiteInfo } from "../api";
import RepDiff, { DiffCounts } from "./RepDiff";
import SiteLogo from "./SiteLogo";

export default function RunList({ runs, sites, compact = false }: {
  runs: RunBrief[]; sites: SiteInfo[]; compact?: boolean;
}) {
  const siteName = (key: string) => sites.find((s) => s.key === key)?.name ?? key;
  if (runs.length === 0) return <div className="card p-4 text-sm text-slate-500">No runs yet.</div>;
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-2">
      {!compact && <h1 className="mb-1 text-xl font-semibold text-slate-900">History</h1>}
      {runs.map((r) => {
        const took = duration(between(r.started_at, r.finished_at));
        return (
          <div key={r.id} className="card p-3 text-sm hover:border-indigo-400">
          <a href={`#/runs/${r.id}`} className="block">
            <div className="flex flex-wrap items-center gap-2">
              <SiteLogo site={r.site} small />
              <span className="font-medium text-slate-900">{siteName(r.site)}</span>
              <span className="text-slate-500">#{r.id}</span>
              <span className={`chip ml-auto shrink-0 whitespace-nowrap ${r.status === "done" ? verdictStyle(r.verdict) : statusStyle(r.status)}`}>{r.status === "done" ? resultText(r.verdict) : statusWord(r.status)}</span>
            </div>
            <div className="mt-2 text-sm font-semibold text-slate-900">
              <time dateTime={r.created_at}>{dateText(r.created_at)}, {timeText(r.created_at)}</time>
              {took && <span className="whitespace-nowrap font-normal text-slate-600"> · took {took}</span>}
            </div>
            <div className="mt-0.5 text-xs text-slate-600">{r.label} · {envText(r.env)}</div>
            {r.prompt && <div className={`mt-0.5 text-xs text-slate-600 ${compact ? "truncate" : ""}`}>“{r.prompt}”</div>}
            {!compact && r.summary && <div className="mt-1 line-clamp-2 text-xs text-slate-600">{r.summary}</div>}
          </a>
          {r.track && r.track.new + r.track.back + r.track.known > 0 && <div className="mt-2 flex flex-wrap gap-2">
            {r.track.new > 0 && <span className="chip bg-indigo-100 text-indigo-800">{r.track.new} new</span>}
            {r.track.back > 0 && <span className="chip bg-red-100 text-red-800">{r.track.back} came back</span>}
            {r.track.known > 0 && <span className="chip bg-slate-200 text-slate-700">{r.track.known} known</span>}
          </div>}
          {r.rep_changes && (compact ? <div className="mt-2"><DiffCounts counts={r.rep_changes} /></div> : <Changes run={r} />)}
          </div>
        );
      })}
    </div>
  );
}

/** The changed rep data of one run, loaded when it is opened. */
function Changes({ run }: { run: RunBrief }) {
  const [data, setData] = useState<RepData | null>(null);
  const [text, setText] = useState("Loading…");
  const load = () => { if (!data) api.run(run.id).then((d) => { setData(d.report?.rep_data ?? null); setText("No data."); }).catch(() => setText("The data could not be loaded.")); };
  return (
    <details className="mt-2" onToggle={(e) => e.currentTarget.open && load()}>
      <summary className="cursor-pointer"><span className="inline-flex flex-wrap items-center gap-2 align-middle"><DiffCounts counts={run.rep_changes!} /><span className="font-medium text-indigo-700">Show the changed data</span></span></summary>
      <div className="mt-3">{data ? <RepDiff data={data} /> : <p className="text-slate-600">{text}</p>}</div>
    </details>
  );
}
