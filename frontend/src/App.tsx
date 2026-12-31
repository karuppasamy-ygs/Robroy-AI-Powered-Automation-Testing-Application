import { useEffect, useState } from "react";
import { api, type Meta, type RunBrief } from "./api";
import Pictures from "./components/Pictures";
import Launch from "./components/Launch";
import Logins from "./components/Logins";
import RunAlerts from "./components/RunAlerts";
import RunList from "./components/RunList";
import RunView from "./components/RunView";

function useHashRoute(): string {
  const [hash, setHash] = useState(window.location.hash || "#/");
  useEffect(() => {
    const on = () => setHash(window.location.hash || "#/");
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return hash;
}

const MENU = [
  ["#/", "New Run", "M7 4.5v15l12-7.5z"],
  ["#/history", "History", "M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z"],
  ["#/logins", "Login", "M7 11V8a5 5 0 0 1 10 0v3M6 11h12v9H6z"],
];

export default function App() {
  const hash = useHashRoute();
  const [meta, setMeta] = useState<Meta | null>(null);
  const [runs, setRuns] = useState<RunBrief[] | null>(null);   // null: not loaded yet
  const [error, setError] = useState("");

  const refreshRuns = () => api.runs().then(setRuns).catch(() => undefined);
  const refreshMeta = () => api.meta().then(setMeta).catch((e) => setError(String(e.message ?? e)));
  useEffect(() => {
    refreshMeta();
    refreshRuns();
    const timer = setInterval(refreshRuns, 5000);
    return () => clearInterval(timer);
  }, []);

  const runMatch = hash.match(/^#\/runs\/(\d+)/);
  const runId = runMatch ? Number(runMatch[1]) : null;
  const aiOn = meta ? Object.values(meta.ai).some((m) => m.available) : false;

  return (
    <div className="min-h-screen overflow-x-clip sm:pl-44 lg:pl-56">
      <Pictures />
      <aside className="flex flex-wrap items-center gap-x-4 gap-y-3 bg-indigo-700 px-4 py-3 text-white sm:fixed sm:inset-y-0 sm:left-0 sm:z-20 sm:h-dvh sm:w-44 sm:flex-col sm:flex-nowrap sm:items-stretch sm:gap-y-6 sm:overflow-y-auto sm:px-3 sm:py-5 lg:w-56 lg:px-4">
        <a href="#/" className="flex items-center gap-2.5 text-sm font-semibold leading-tight sm:px-2">
          <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-white text-sm font-bold text-indigo-700">QA</span>
          Robroy QA Platform
        </a>
        <nav aria-label="Main" className="order-last flex w-full gap-1 overflow-x-auto text-sm font-medium sm:order-none sm:flex-col">
          {MENU.map(([to, text, icon]) => (
            <a key={to} href={to} aria-current={hash === to ? "page" : undefined}
              className={`flex shrink-0 items-center gap-2.5 rounded-lg px-2.5 py-2 transition sm:px-3 sm:py-2.5 ${hash === to ? "bg-white text-indigo-700 shadow-sm" : "text-indigo-50 hover:bg-indigo-600"}`}>
              <svg viewBox="0 0 24 24" className="hidden h-5 w-5 shrink-0 sm:block" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={icon} /></svg>
              {text}
            </a>
          ))}
        </nav>
        <RunAlerts runs={runs} sites={meta?.sites ?? []} />
        {meta && (
          <span className="ml-auto flex items-center gap-2 text-xs font-medium text-indigo-50 sm:ml-0 sm:px-3"
            title={Object.entries(meta.ai).map(([k, v]) => `${k}: ${v.model || "not set"} ${v.available ? "✓" : "✗"}`).join("\n")}>
            <span className={`h-2 w-2 rounded-full ${aiOn ? "bg-emerald-400" : "bg-amber-400"}`} />{aiOn ? "AI model: on" : "AI model: off"}
          </span>
        )}
      </aside>

      <main className="min-w-0 w-full p-4 lg:px-7 lg:py-5">
        {error && <div className="card mb-4 border-red-200 bg-red-50 p-4 text-sm text-red-800">Could not reach the server: {error}</div>}
        {runId !== null ? (
          <RunView key={runId} runId={runId} meta={meta} onChange={refreshRuns} />
        ) : hash === "#/logins" ? (
          meta && <Logins meta={meta} onChange={refreshMeta} />
        ) : hash === "#/history" ? (
          <RunList runs={runs ?? []} sites={meta?.sites ?? []} />
        ) : hash === "#/" || hash === "" || hash === "#" ? (
          <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,1fr)_13rem] xl:grid-cols-[minmax(0,1fr)_18rem]">
            {meta ? <Launch meta={meta} onStarted={(started) => { refreshRuns(); if (started.length === 1) window.location.hash = `#/runs/${started[0].id}`; else window.location.hash = "#/history"; }} />
              : <div className="card p-6 text-sm text-slate-500">Loading…</div>}
            <div>
              <h2 className="label">Recent runs</h2>
              <RunList runs={(runs ?? []).slice(0, 8)} sites={meta?.sites ?? []} compact />
            </div>
          </div>
        ) : (
          <div className="card p-6 text-sm text-slate-700">
            <h1 className="text-lg font-semibold text-slate-900">Page not found</h1>
            <p className="mt-1 text-slate-600">
              {hash === "#/tests"
                ? "Test cases are now shown directly inside each test run result."
                : "This page does not exist."}
            </p>
            <div className="mt-4 flex flex-wrap gap-2">
              <a href="#/" className="btn btn-primary">Go to New Run</a>
              <a href="#/history" className="btn btn-ghost">Open History</a>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
