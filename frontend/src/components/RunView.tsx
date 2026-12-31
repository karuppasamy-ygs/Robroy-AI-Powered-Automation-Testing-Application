import { useEffect, useMemo, useRef, useState } from "react";
import { api, dateText, duration, envText, statusStyle, statusWord, timeText, type Meta, type Mode, type RunDetail, type RunEvent } from "../api";
import ReportView from "./ReportView";
import SiteLogo from "./SiteLogo";

const STAGES: Record<string, string> = {
  git_sync: "Read the commits", analysis: "Understand the changes", coordinator: "Choose the tests", agents: "Test the site", report: "Write the report",
};
interface CaseEvent { id: string; title: string; status: string; env: string }

export default function RunView({ runId, meta, onChange }: { runId: number; meta: Meta | null; onChange: () => void }) {
  const [run, setRun] = useState<RunDetail | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [error, setError] = useState("");
  const [now, setNow] = useState(Date.now());
  const [mode, setModeState] = useState<Mode>(() => (localStorage.getItem("report-view") === "client" ? "client" : "developer"));
  const setMode = (m: Mode) => { localStorage.setItem("report-view", m); setModeState(m); };
  const [starting, setStarting] = useState(false);
  const [problem, setProblem] = useState("");
  const seen = useRef(new Set<number>());

  useEffect(() => {
    const raf = requestAnimationFrame(() => {
      const max = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
      if (window.scrollY > max) window.scrollTo(0, max);
    });
    return () => cancelAnimationFrame(raf);
  }, [mode]);

  const load = () => api.run(runId).then((r) => { setRun(r); return r; }).catch((e) => { setError(String(e.message ?? e)); return null; });

  useEffect(() => {
    let closed = false;
    let source: EventSource | null = null;
    load().then((loaded) => {
      if (closed || !loaded) return; // do not open SSE if run returned 404 or failed to load
      source = new EventSource(`/api/runs/${runId}/events`);
      source.onmessage = (msg) => {
        const ev = JSON.parse(msg.data) as RunEvent;
        if (seen.current.has(ev.id)) return;
        seen.current.add(ev.id);
        setEvents((cur) => [...cur, ev]);
        if (ev.kind === "done") load().then(onChange);
      };
      source.addEventListener("end", () => { source?.close(); if (!closed) load(); });
      source.onerror = () => { if (source?.readyState === EventSource.CLOSED && !closed) source.close(); };
    });
    return () => { closed = true; source?.close(); };
  }, [runId]);

  const active = run?.status === "running" || run?.status === "queued";
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [active]);

  if (error) return <div className="card border-red-200 bg-red-50 p-4 text-sm text-red-800">{error}</div>;
  if (!run) return <div className="card p-6 text-sm text-slate-500">Loading run…</div>;
  const name = meta?.sites.find((s) => s.key === run.site)?.name ?? run.site;
  const seconds = active ? (now - Date.parse(run.started_at ?? run.created_at)) / 1000 : run.finished_at ? (Date.parse(run.finished_at) - Date.parse(run.started_at ?? run.created_at)) / 1000 : null;

  const report = run.report;
  const failed = report ? report.view.issues.filter((i) => i.severity !== "info").length + (report.view.tests_to_review?.length ?? 0) : 0;
  const rerun = () => {
    setStarting(true); setProblem("");
    api.rerun(run.id).then((next) => { onChange(); location.hash = `#/runs/${next.id}`; }).catch((e) => setProblem(String(e.message ?? e))).finally(() => setStarting(false));
  };

  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
      <div className="card flex flex-wrap items-center gap-4 p-5">
        <SiteLogo site={run.site} />
        <div className="min-w-0 flex-1 basis-48">
          <h1 className="text-xl font-semibold text-slate-900">{name} <span className="font-normal text-slate-500">· run #{run.id}</span></h1>
          <p className="text-sm font-medium text-slate-800">
            <time dateTime={run.created_at}>{dateText(run.created_at)}, {timeText(run.created_at)}</time>
            {seconds != null && <> · {active ? "running for" : "test time"} {duration(Math.max(0, seconds))}</>}
          </p>
          <p className="text-sm text-slate-600">{run.label} · {envText(run.env)}{run.prompt && <> · “{run.prompt}”</>}</p>
        </div>
        {active && <button className="btn btn-ghost" onClick={() => api.cancel(run.id).then(load)}>Stop run</button>}
        {report && <div className="flex w-full flex-wrap items-center gap-3 border-t border-slate-100 pt-4">
          <div role="group" aria-label="Report view" className="inline-flex rounded-lg bg-slate-100 p-1 text-sm">
            {([["client", "Client view"], ["developer", "Developer view"]] as const).map(([key, text]) => (
              <button key={key} type="button" aria-pressed={mode === key} onClick={() => setMode(key)}
                className={`rounded-md px-3 py-1.5 font-medium ${mode === key ? "bg-indigo-600 text-white" : "text-slate-700 hover:bg-slate-200"}`}>{text}</button>
            ))}
          </div>
          <p className="min-w-0 flex-1 basis-48 text-xs text-slate-600">{mode === "client" ? "Plain words, numbers and screenshots only." : "With technical details, test steps, headers, logs and your decisions."}</p>
          {mode === "developer" && failed > 0 && <button className="btn btn-ghost w-full sm:w-auto" disabled={starting} onClick={rerun}>{starting ? "Starting…" : "Re-run failed tests only"}</button>}
          <a className="btn btn-primary w-full sm:w-auto" href={api.pdfUrl(run.id, mode)} download>Download {mode} PDF</a>
          {problem && <p role="alert" className="w-full text-sm text-red-700">{problem}</p>}
        </div>}
      </div>
      {run.status === "error" && <div className="card border-red-200 bg-red-50 p-4 text-sm text-red-800"><b>The run stopped before it finished.</b> {run.summary}</div>}
      {run.status === "cancelled" && <div className="card p-4 text-sm text-slate-700">This run was stopped. There is no report.</div>}
      {run.report ? <ReportView report={run.report} mode={mode} onDecide={(id, status, comment) => api.decide(run.id, id, status, comment).then((r) => { setRun(r); onChange(); })} /> : <Progress events={events} active={active} meta={meta} />}
      {(!report || mode === "developer") && <Log events={events} meta={meta} />}
    </div>
  );
}

function Progress({ events, active, meta }: { events: RunEvent[]; active: boolean; meta: Meta | null }) {
  const stages = useMemo(() => {
    const out: Record<string, { state: string; message: string }> = {};
    for (const ev of events) if (ev.kind === "stage") out[ev.stage] = { state: ev.data.state, message: ev.message };
    return out;
  }, [events]);
  const plan = events.find((e) => e.kind === "plan");
  const areas = ((plan?.data.assignments ?? []) as { agent: string; title: string }[]).map((a) => {
    const mine = events.filter((e) => e.agent === a.agent);
    const cases = mine.filter((e) => e.kind === "case").map((e) => e.data.case as CaseEvent);
    const state = [...mine].reverse().find((e) => e.kind === "agent")?.data.state ?? "queued";
    return { ...a, state, cases, pages: [...mine].reverse().map((e) => /(\d+)\/(\d+) pages checked/.exec(e.message)).find(Boolean) ?? null };
  });
  const finished = areas.filter((a) => a.state !== "queued" && a.state !== "running").length;
  return (
    <section className="card p-5">
      <ol className="grid gap-2 sm:grid-cols-5">
        {(meta?.stages ?? Object.keys(STAGES)).map((s, i) => {
          const st = stages[s]?.state ?? "pending";
          const color = st === "done" ? "border-emerald-500 text-emerald-800" : st === "running" ? "border-indigo-600 text-indigo-800" : st === "error" ? "border-red-500 text-red-800" : "border-slate-200 text-slate-500";
          return <li key={s} className={`border-t-4 pt-2 text-sm font-medium ${color}`}>{i + 1}. {STAGES[s] ?? s}<span className="block text-xs font-normal">
            {st === "done" ? "Done" : st === "running" ? "Working…" : st === "error" ? "Problem" : st === "skipped" ? "Not needed" : "Waiting"}</span></li>;
        })}
      </ol>
      {plan && <p className="mt-4 text-sm text-slate-700">{plan.message}</p>}
      {areas.length > 0 && <>
        <p className="mt-4 text-sm font-medium text-slate-900">{finished} of {areas.length} areas finished</p>
        <ul className="mt-2 divide-y divide-slate-100">
          {areas.map((a) => (
            <li key={a.agent} className="py-2 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`chip ${statusStyle(a.state === "skipped" ? "not_tested" : a.state)}`}>{statusWord(a.state)}</span>
                <b className="font-medium text-slate-900">{a.title}</b>
                {a.cases.length > 0 && <span className="text-xs text-slate-600">{a.cases.filter((c) => c.status === "passed").length} passed, {a.cases.filter((c) => c.status === "failed").length} with a problem</span>}
              </div>
              {a.state === "running" && a.pages && <p className="mt-1 text-xs text-slate-600">{a.pages[1]} of {a.pages[2]} pages opened</p>}
              {a.cases.some((c) => c.status === "failed") && <ul className="mt-1 grid gap-1 text-sm text-slate-800">
                {a.cases.filter((c) => c.status === "failed").map((c, i) => <li key={i} className="break-words"><b className="font-medium text-red-700">Problem</b> on {envText(c.env)}: {c.title}</li>)}
              </ul>}
              {a.cases.length > 0 && <details open className="mt-1 text-xs text-slate-600"><summary className="cursor-pointer">Test cases ({a.cases.length})</summary>
                <ul className="mt-1 grid gap-0.5">{a.cases.map((c, i) => <li key={i} className="break-words">{statusWord(c.status)} · {envText(c.env)} · {c.title}</li>)}</ul></details>}
            </li>
          ))}
        </ul>
      </>}
      {active && events.length === 0 && <p className="mt-4 text-sm text-slate-500">Waiting for the run to start…</p>}
    </section>
  );
}

/** For developers: every message of the run, closed by default. */
function Log({ events, meta }: { events: RunEvent[]; meta: Meta | null }) {
  const title = (a: string) => meta?.agents.find((x) => x.key === a)?.label ?? a;
  return (
    <details className="card p-4 text-sm">
      <summary className="cursor-pointer font-medium text-slate-700">Technical log for developers ({events.length} messages)</summary>
      <div className="mt-3 max-h-96 overflow-y-auto rounded-lg bg-slate-50 p-3 font-mono text-xs leading-relaxed">
        {events.filter((e) => e.message).map((ev) => (
          <div key={ev.id} className={"break-words " + (ev.level === "error" ? "text-red-700" : ev.level === "warning" ? "text-amber-700" : "text-slate-700")}>
            <span className="text-slate-500">{new Date(ev.ts).toLocaleTimeString()}{ev.agent && ` ${title(ev.agent)}`}: </span>{ev.message}
          </div>
        ))}
      </div>
    </details>
  );
}
