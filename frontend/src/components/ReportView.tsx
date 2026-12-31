import { Fragment, useState } from "react";
import { api, dateText, duration, envText, statusStyle, statusWord, verdictStyle, type Artifact, type FlowSummaryRow, type Health, type Issue, type IssueStatus, type Mode, type RepData, type Report, type Severity, type TestRow } from "../api";
import { LearnedKnowledge, SelfLearned } from "./Learning";
import RepDiff from "./RepDiff";
import Triage, { StatusChip, TrackChip } from "./Triage";

const EDGE: Record<string, string> = { error: "border-l-red-600", warning: "border-l-amber-500", info: "border-l-slate-400" };
const Title = ({ children, id }: { children: React.ReactNode; id?: string }) => <h2 id={id} className="text-lg font-semibold text-slate-900">{children}</h2>;

type Decide = (id: string, status: IssueStatus | null, comment: string) => Promise<void>;

export default function ReportView({ report, mode, onDecide }: { report: Report; mode: Mode; onDecide: Decide }) {
  const dev = mode === "developer";
  const v = report.view;
  const c = v.counts;
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
      <section className="card p-4 sm:p-5">
        <div className="grid gap-3 sm:grid-cols-[auto_minmax(0,1fr)] sm:gap-4">
          <span className={`justify-self-start rounded-lg px-5 py-3 text-xl font-bold ${verdictStyle(report.verdict)}`}>{v.result}</span>
          <div className="min-w-0 flex-1">
            <p className="text-base leading-relaxed text-slate-900">{report.summary}</p>
            {dev && report.plan.understanding && <p className="mt-1 text-sm text-slate-600">{report.plan.understanding}</p>}
          </div>
        </div>
        <dl className="mt-4 grid grid-cols-2 gap-3 text-center sm:grid-cols-5">
          {([["High priority", c.error, "text-red-700"], ["Medium priority", c.warnings, "text-amber-700"], ["Good to know", c.info, "text-slate-700"],
            ["Checks fine", c.passed, "text-emerald-700"], ["Not tested", v.not_tested.length, "text-slate-700"]] as const).map(([label, value, color]) => (
            <div key={label} className="flex flex-col-reverse rounded-lg bg-slate-50 p-3">
              <dt className="text-sm text-slate-600">{label}</dt>
              <dd className={`text-2xl font-semibold ${value ? color : "text-slate-400"}`}>{value}</dd>
            </div>
          ))}
        </dl>
        {v.track.new + v.track.back + v.track.known > 0 && <p className="mt-3 text-sm text-slate-700">Compared with earlier runs: <b className="font-medium">{v.track.new} new</b>, {v.track.back} came back, {v.track.seen} seen before, {v.track.known} known and not counted.</p>}
      </section>

      {report.rerun && report.rerun.length > 0 && <Rerun report={report} />}
      <Issues issues={v.issues} report={report} dev={dev} onDecide={onDecide} />
      <Known issues={dev ? v.known : v.known.filter((i) => i.status !== "false_positive")} dev={dev} onDecide={onDecide} />
      {v.artifacts && v.artifacts.length > 0 && <Artifacts items={v.artifacts} runId={report.run_id} />}
      {report.rep_data && <Reps data={report.rep_data} />}
      <Areas report={report} />
      {v.flow_summary && v.flow_summary.length > 0 && (() => {
        const excluded = dev ? new Set<string>() : new Set(v.known.filter((i) => i.status === "false_positive").flatMap((i) => i.ai_tests?.length ? i.ai_tests : [i.title]));
        const shown = v.flow_summary.filter((f) => !excluded.has(f.title));
        return shown.length > 0 ? <FlowSummary items={shown} runId={report.run_id} /> : null;
      })()}
      {dev && v.learned && v.learned.length > 0 && <SelfLearned items={v.learned} />}
      {dev && <LearnedKnowledge site={report.site.key} name={report.site.name} />}
      {dev && report.commits && report.commits.length > 0 && <Commits report={report} />}
      {dev && v.tests.length > 0 && <Tests tests={v.tests} runId={report.run_id} repData={report.rep_data} />}
      {dev && report.headers && report.headers.length > 0 && <Headers report={report} />}
      {dev && v.tests_to_review && v.tests_to_review.length > 0 && (
        <section className="card p-4 sm:p-5">
          <Title>Automated tests to review ({v.tests_to_review.length})</Title>
          <p className="mt-1 text-sm text-slate-600">These automated checks could not be confirmed automatically (for example, a page selector changed). They are <b>not</b> counted as website issues.</p>
          <ul className="mt-3 divide-y divide-slate-100 text-sm">
            {v.tests_to_review.map((i, idx) => (
              <li key={idx} className="py-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="chip bg-slate-100 text-slate-700">{i.where}</span>
                  <span className="font-medium text-slate-900">{i.title}</span>
                  <StatusChip status={i.status} />
                </div>
                {i.what && <p className="mt-1 text-slate-600">{i.what}</p>}
                <Triage issue={i} onDecide={onDecide} />
              </li>
            ))}
          </ul>
        </section>
      )}
      {v.not_tested.length > 0 && (
        <section className="card p-4 sm:p-5">
          <Title>Not tested</Title>
          <ul className="mt-2 divide-y divide-slate-100 text-sm">
            {v.not_tested.map((n) => <li key={n.title} className="py-2"><b className="font-medium text-slate-900">{n.title}</b>{n.envs.length > 0 && <span className="text-slate-500"> ({n.envs.map(envText).join(", ")})</span>}<div className="text-slate-600">{n.why}</div></li>)}
          </ul>
        </section>
      )}
      {dev && <Details report={report} />}
    </div>
  );
}

const STATE = { fixed: ["Fixed", "passed"], still: ["Still there", "failed"], unclear: ["Not tested", "skipped"] } as const;

function Artifacts({ items, runId }: { items: Artifact[]; runId: number }) {
  return (
    <section className="card overflow-x-auto p-4 sm:p-5">
      <Title>Downloaded &amp; generated files ({items.length})</Title>
      <p className="mt-1 text-sm text-slate-600">Files actually downloaded and verified during this test run.</p>
      <table className="mt-3 w-full min-w-[520px] text-left text-sm">
        <thead className="text-xs text-slate-500"><tr><th className="py-1 pr-3">File</th><th className="pr-3">Test</th><th className="pr-3">Size</th><th className="pr-3">Result</th><th>Open</th></tr></thead>
        <tbody className="divide-y divide-slate-100">
          {items.map((a, i) => (
            <tr key={i} className="align-top">
              <td className="py-2 pr-3"><b className="font-medium text-slate-900">{a.filename}</b><div className="text-xs text-slate-500">{a.label} · {envText(a.env)}</div></td>
              <td className="py-2 pr-3 text-slate-700">{a.case_title}</td>
              <td className="whitespace-nowrap py-2 pr-3 text-slate-700">{a.size_text}</td>
              <td className="py-2 pr-3"><span className={`chip whitespace-nowrap ${statusStyle(a.status)}`}>{a.status === "passed" ? (a.is_pdf ? "Valid PDF" : "Verified") : "Problem"}</span></td>
              <td className="whitespace-nowrap py-2"><a className="font-medium text-indigo-700 underline" href={api.file(runId, a.rel_path)} target="_blank" rel="noreferrer">Download</a></td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function FlowSummary({ items, runId }: { items: FlowSummaryRow[]; runId: number }) {
  return (
    <section className="card p-4 sm:p-5">
      <Title>How we tested &amp; what happened ({items.length})</Title>
      <p className="mt-1 text-sm text-slate-600">Plain-English summary of every flow checked during this run, what data was used, and the outcome.</p>
      <ul className="mt-3 divide-y divide-slate-100 text-sm">
        {items.map((f, idx) => (
          <li key={idx} className="grid gap-3 py-3 sm:grid-cols-[minmax(0,1fr)_160px]">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`chip whitespace-nowrap ${statusStyle(f.status)}`}>{statusWord(f.status)}</span>
                <span className="chip bg-slate-100 text-slate-700">{envText(f.env)}</span>
                <b className="font-medium text-slate-900">{f.title}</b>
              </div>
              {f.steps && f.steps.length > 0 ? (
                <ol className="mt-1.5 list-decimal space-y-0.5 pl-5 text-slate-700">
                  {f.steps.map((s, i) => <li key={i} className="break-words">{s}</li>)}
                </ol>
              ) : f.what ? <p className="mt-1.5 break-words text-slate-700"><b className="font-medium text-slate-900">Steps:</b> {f.what}</p> : null}
              {f.inputs.length > 0 && <p className="mt-1 break-words text-xs text-slate-600"><b className="font-medium text-slate-800">Test data used:</b> {f.inputs.join(" · ")}</p>}
              {f.outputs.length > 0 && <p className="mt-1 break-words text-xs text-emerald-800"><b className="font-medium">Output:</b> {f.outputs.join(" · ")}</p>}
              {f.outcome && <p className="mt-1 break-words text-xs text-slate-600"><b className="font-medium text-slate-800">Result:</b> {f.outcome}</p>}
              {f.note && <p className="mt-1 break-words text-xs text-amber-800"><b className="font-medium">Note:</b> {f.note}</p>}
            </div>
            {f.screenshot && <div className="min-w-0"><Shot runId={runId} rel={f.screenshot} label={f.title} /></div>}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** After a re-run: is each old problem gone? */
function Rerun({ report }: { report: Report }) {
  const rows = report.rerun!;
  const fixed = rows.filter((r) => Object.values(r.states).every((s) => s === "fixed")).length;
  return (
    <section className="card overflow-x-auto p-4 sm:p-5">
      <Title>Failed tests of <a className="text-indigo-700 underline" href={`#/runs/${report.rerun_of}`}>run #{report.rerun_of}</a>, tested again</Title>
      <p className="mt-1 text-sm text-slate-700">{fixed} of {rows.length} problems are fixed.</p>
      <table className="mt-3 w-full text-left text-sm">
        <thead className="text-xs text-slate-500"><tr><th className="py-1 pr-3">Problem</th>{report.envs.map((e) => <th key={e} className="pr-3">{envText(e)}</th>)}</tr></thead>
        <tbody className="divide-y divide-slate-100">{rows.map((r, n) => (
          <tr key={n} className="align-top"><td className="py-2 pr-3 text-slate-900">{r.title}</td>
            {report.envs.map((e) => <td key={e} className="py-2 pr-3">{r.states[e] ? <span className={`chip whitespace-nowrap ${statusStyle(STATE[r.states[e]][1])}`}>{STATE[r.states[e]][0]}</span> : <span className="text-slate-400">–</span>}</td>)}</tr>
        ))}</tbody>
      </table>
    </section>
  );
}

/** Accepted problems: still found, but not counted. */
function Known({ issues, dev, onDecide }: { issues: Issue[]; dev: boolean; onDecide: Decide }) {
  if (issues.length === 0) return null;
  return (
    <details className="card p-4 sm:p-5">
      <summary className="cursor-pointer text-lg font-semibold text-slate-900">Known issues, not counted ({issues.length})</summary>
      <ul className="mt-2 divide-y divide-slate-100 text-sm">
        {issues.map((i, n) => (
          <li key={`${i.id}-${n}`} className="py-3">
            <div className="flex flex-wrap items-center gap-2"><StatusChip status={i.status} /><span className="chip bg-slate-100 text-slate-700">{i.where}</span><b className="font-medium text-slate-900">{i.title}</b></div>
            {i.what && <p className="mt-1 break-words text-slate-600">{i.what}</p>}
            {dev && <Triage issue={i} onDecide={onDecide} />}
          </li>
        ))}
      </ul>
    </details>
  );
}

function Areas({ report }: { report: Report }) {
  return (
    <section className="card p-4 sm:p-5">
      <Title>What was tested</Title>
      <ul className="mt-2 divide-y divide-slate-100 text-sm">
        {report.view.areas.map((a) => {
          const total = a.passed + a.failed + a.warning + a.not_tested || 1;
          const words = [a.passed && `${a.passed} passed`, a.failed && `${a.failed} failed`, a.warning && `${a.warning} with a warning`, a.not_tested && `${a.not_tested} not tested`].filter(Boolean).join(", ");
          return (
            <li key={a.agent} className="grid gap-x-4 gap-y-2 py-3 md:grid-cols-[minmax(0,1fr)_minmax(0,18rem)]">
              <div>
                <div className="flex flex-wrap items-center gap-2"><b className="font-medium text-slate-900">{a.title}</b><span className={`chip ${statusStyle(a.status)}`}>{a.status === "error" ? "Problems found" : statusWord(a.status)}</span></div>
                <div className="text-xs text-slate-600">{a.text}</div>
              </div>
              <div>
                <div className="flex h-2.5 overflow-hidden rounded bg-slate-200" aria-hidden>
                  {([[a.passed, "bg-emerald-500"], [a.failed, "bg-red-600"], [a.warning, "bg-amber-400"]] as const).map(([n, color]) => n > 0 && <span key={color} className={color} style={{ width: `${(100 * n) / total}%` }} />)}
                </div>
                <div className="mt-1 text-xs text-slate-600">{words ? `${words} (${a.unit})` : a.summary} · {duration(a.seconds)}</div>
              </div>
            </li>
          );
        })}
      </ul>
      {(() => {
        const sumAreas = report.view.areas.reduce((acc, a) => acc + (a.seconds || 0), 0);
        const totalSec = report.view.timing.seconds;
        const faster = report.view.areas.length > 1 && totalSec != null && totalSec < sumAreas;
        return (
          <p className="mt-2 text-xs text-slate-500">
            {faster
              ? `Areas ran in parallel, so total test time (${report.view.timing.text || "see above"}) is shorter than all areas combined (${duration(sumAreas)}).`
              : `Total test time: ${report.view.timing.text || "see above"}.`}
          </p>
        );
      })()}
    </section>
  );
}

function Commits({ report }: { report: Report }) {
  return (
    <section className="card p-4 sm:p-5">
      <Title>Commits tested</Title>
      <ul className="mt-2 divide-y divide-slate-100 text-sm">
        {report.commits!.map((c) => {
          const tests = report.view.tests.filter((t) => t.commit === c.hash).length;
          return (
            <li key={c.hash} className="py-2">
              <b className="font-medium text-slate-900">{c.subject}</b>
              <div className="text-xs text-slate-600">{dateText(c.time)} · {c.author} · on {c.branches.map(envText).join(" and ")} · {c.files.length} file{c.files.length === 1 ? "" : "s"} · <code>{c.hash}</code></div>
              <div className="text-xs text-slate-700">{tests > 0 && `${tests} test${tests === 1 ? "" : "s"} written for this commit. `}{c.note}</div>
              <details className="text-xs text-slate-600"><summary className="cursor-pointer">Changed files</summary><ul className="ml-4 list-disc break-all">{c.files.map((f) => <li key={f}>{f}</li>)}</ul></details>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function Shot({ runId, rel, label }: { runId: number; rel?: string; label: string }) {
  if (!rel) return null;
  return (
    <figure className="min-w-0">
      <figcaption className="mb-1 text-xs font-semibold text-slate-700">{label}</figcaption>
      <button type="button" data-picture={api.file(runId, rel)} data-title={label} title="Click to see the picture larger" className="block w-full cursor-zoom-in">
        <span className="block max-h-80 overflow-hidden rounded border border-slate-300 bg-white"><img src={api.file(runId, rel)} alt={label} loading="lazy" className="block w-full" /></span>
      </button>
    </figure>
  );
}

function Issues({ issues, report, dev, onDecide }: { issues: Issue[]; report: Report; dev: boolean; onDecide: Decide }) {
  const runId = report.run_id;
  const [level, setLevel] = useState<"all" | "new" | Severity>("all");
  const [retesting, setRetesting] = useState<string>("");
  const [retestErr, setRetestErr] = useState<string>("");
  const pageHref = (i: Issue, path: string) => {
    const base = i.envs.includes("live") && !i.envs.includes("dev") ? report.site.live_url : (report.site.dev_url || report.site.live_url);
    return base ? `${base.replace(/\/$/, "")}${path.startsWith("/") ? path : `/${path}`}` : "";
  };
  const retest = (issueId: string) => {
    setRetesting(issueId); setRetestErr("");
    api.rerunIssue(runId, issueId)
      .then((next) => { window.location.hash = `#/runs/${next.id}`; })
      .catch((e) => setRetestErr(String(e.message ?? e)))
      .finally(() => setRetesting(""));
  };
  const fresh = (i: Issue) => i.track === "new" || i.track === "back";
  const count = (l: Severity) => issues.filter((i) => i.severity === l).length;
  const shown = issues.filter((i) => level === "all" || (level === "new" ? fresh(i) : i.severity === level));
  // high priority first, everything else under its category
  const groups = new Map<string, Issue[]>();
  for (const i of shown) {
    const name = i.severity === "error" ? "Fix first: high priority" : i.category_title || i.area;
    groups.set(name, [...(groups.get(name) ?? []), i]);
  }
  return (
    <section className="card p-4 sm:p-5">
      <div className="flex flex-wrap items-center gap-2">
        <Title>Problems found</Title>
        {issues.length > 0 && <div className="flex flex-wrap gap-1 text-sm sm:ml-auto">
          {([["all", "All", issues.length], ["error", "High", count("error")], ["warning", "Medium", count("warning")], ["info", "Good to know", count("info")], ["new", "New", issues.filter(fresh).length]] as const).map(([key, text, n]) => (
            <button key={key} onClick={() => setLevel(key)} aria-pressed={level === key}
              className={`rounded-md px-3 py-1 font-medium ${level === key ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-700 hover:bg-slate-200"}`}>{text} ({n})</button>
          ))}
        </div>}
      </div>
      {retestErr && <p role="alert" className="mt-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">{retestErr}</p>}
      {issues.length === 0 && <p className="mt-2 text-sm text-emerald-700">No website issues were found.</p>}
      {issues.length > 0 && shown.length === 0 && <p className="mt-3 text-sm text-slate-600">No {level === "error" ? "high priority" : level === "warning" ? "medium priority" : level === "new" ? "new" : "good to know"} issues in this run.</p>}
      {[...groups].map(([name, list]) => (
      <div key={name} className="mt-4">
      <h3 className="text-sm font-semibold text-slate-900">{name} <span className="font-normal text-slate-600">({list.length})</span></h3>
      <ul className="mt-2 grid gap-3">
        {list.map((i, n) => (
          <li key={`${i.id}-${n}`} className={`rounded-lg border border-l-4 border-slate-200 p-4 text-sm ${EDGE[i.severity]}`}>
            <div className="flex flex-wrap items-center gap-2">
              <span className={`chip ${i.severity === "info" ? "bg-slate-200 text-slate-700" : statusStyle(i.severity)}`}>{i.priority}</span>
              <span className="chip bg-slate-100 text-slate-700">{i.where}</span>
              {i.new && <span className="chip bg-indigo-100 text-indigo-800">Only on Dev so far</span>}
              <TrackChip issue={i} /><StatusChip status={i.status} />
              <span className="text-xs text-slate-500">{i.severity === "error" && i.category_title ? i.category_title : i.area}</span>
              {i.severity !== "info" && i.id && (
                <button type="button" disabled={retesting === i.id} onClick={() => retest(i.id)}
                  className="ml-auto rounded-md border border-indigo-300 bg-white px-2.5 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-50 disabled:opacity-50">
                  {retesting === i.id ? "Starting re-test…" : "Re-test this issue"}
                </button>
              )}
            </div>
            <h4 className="mt-2 break-words text-base font-medium text-slate-900">{i.title}</h4>
            <dl className="mt-2 grid gap-x-3 gap-y-1.5 sm:grid-cols-[8.5rem_minmax(0,1fr)]">
              {([["What is wrong", i.what], ["What it means", i.why], ["How it should be", i.expected]] as const).map(([k, text]) => text && (
                <Fragment key={k}><dt className="font-medium text-slate-900">{k}</dt><dd className="min-w-0 break-words text-slate-800">{text}</dd></Fragment>
              ))}
              {i.steps && i.steps.length > 0 && (
                <><dt className="font-medium text-slate-900">Steps to reproduce</dt>
                  <dd className="min-w-0 break-words text-slate-800">
                    <ol className="list-decimal space-y-0.5 pl-4">{i.steps.map((s, idx) => <li key={idx}>{s}</li>)}</ol>
                  </dd></>
              )}
              {i.viewport && (
                <><dt className="font-medium text-slate-900">Screen size</dt><dd className="min-w-0 font-semibold text-black">{i.viewport}</dd></>
              )}
              {i.pages.length > 0 && (
                <><dt className="font-medium text-slate-900">{i.pages.length === 1 ? "Page" : `${i.pages.length} pages`}</dt>
                  <dd className="flex min-w-0 flex-wrap items-center gap-2 break-words text-slate-800">
                    {i.pages.slice(0, 6).map((p) => {
                      const href = pageHref(i, p);
                      const label = p === "/" ? "Home page (/)" : p;
                      return (
                        <span key={p} className="inline-flex items-center gap-1.5">
                          <span>{label}</span>
                          {href && <a href={href} target="_blank" rel="noreferrer" className="rounded bg-indigo-50 px-1.5 py-0.5 text-xs font-medium text-indigo-700 hover:bg-indigo-100">Open page ↗</a>}
                        </span>
                      );
                    })}
                    {i.pages.length > 6 && <span>and {i.pages.length - 6} more</span>}
                  </dd></>
              )}
            </dl>
            {i.track === "new" && i.track_text.length > 40 && <p className="mt-2 break-words text-slate-700">{i.track_text}</p>}
            {dev && (i.check || i.hint) && <details className="mt-2 rounded-lg bg-slate-50 px-3 py-2 text-slate-800"><summary className="cursor-pointer font-medium">For the developer</summary>
              {i.hint && <p className="mt-1"><b className="font-medium">How to fix it:</b> {i.hint}</p>}{i.check && <p className="mt-1"><b className="font-medium">How to see it:</b> {i.check}</p>}</details>}
            {dev && i.by_ai && <p className="mt-2 text-xs text-slate-500">Explained by AI. Original message: {i.technical}</p>}
            {(i.shots.dev || i.shots.live || i.diff) && (i.severity !== "info" || i.diff) && (
              <div data-pictures className="mt-3 grid gap-3 sm:grid-cols-2">
                <Shot runId={runId} rel={i.shots.dev} label={i.envs.includes("dev") ? "Dev (problem)" : "Dev (same page)"} />
                <Shot runId={runId} rel={i.shots.live} label={i.envs.includes("live") ? "Live (problem)" : "Live (same page)"} />
                <Shot runId={runId} rel={i.diff} label="Differences in red" />
              </div>
            )}
            {dev && <Triage issue={i} onDecide={onDecide} />}
          </li>
        ))}
      </ul>
      </div>
      ))}
    </section>
  );
}

const hasDiff = (t: TestRow, data?: RepData | null) => {
  const [part, kind] = (t.diff || "").split(":");
  return Boolean(part && data?.diff && (data.diff[part as "places" | "reps" | "zips"] ?? []).some((r) => r.kind === kind));
};

export function Tests({ tests, runId, repData }: { tests: TestRow[]; runId: number; repData?: RepData | null }) {
  const [open, setOpen] = useState<number | null>(null);
  const envs = ["dev", "live"].filter((e) => tests.some((t) => t.results[e]));
  return (
    <section className="card overflow-x-auto p-4 sm:p-5">
      <Title>Test cases ({tests.length})</Title>
      <p className="text-sm text-slate-600">Click a test to see its steps and screenshots.</p>
      <table className="mt-3 w-full text-left text-sm">
        <thead className="text-xs text-slate-500"><tr><th className="py-1 pr-3">Test</th>{envs.map((e) => <th key={e} className="pr-3">{envText(e)}</th>)}<th>Time</th></tr></thead>
        <tbody className="divide-y divide-slate-100">
          {tests.map((t, n) => (
            <Fragment key={n}>
              <tr className="align-top hover:bg-slate-50">
                <td className="py-2 pr-3">
                  <button className="text-left font-medium text-slate-900 hover:underline" aria-expanded={open === n} onClick={() => setOpen(open === n ? null : n)}>{t.title}</button>
                  <div className="text-xs text-slate-500">{t.area} · {t.kind === "positive" ? "Positive: correct use works" : "Negative: wrong use is refused"}{t.source === "ai" && " · written by AI"}</div>
                </td>
                {envs.map((e) => <td key={e} className="py-2 pr-3">{t.results[e] ? <span className={`chip whitespace-nowrap ${statusStyle(t.results[e].status)}`}>{statusWord(t.results[e].status)}</span> : <span className="text-slate-400">–</span>}</td>)}
                <td className="whitespace-nowrap py-2 text-slate-600">{duration(Object.values(t.results).reduce((a, r) => a + (r.seconds || 0), 0))}</td>
              </tr>
              {open === n && (
                <tr><td colSpan={envs.length + 2} className="bg-slate-50 p-4">
                  {t.expected && <p className="mb-3 break-words"><b className="font-medium">Expected:</b> {t.expected}</p>}
                  {hasDiff(t, repData) && <div className="mb-4"><RepDiff data={repData!} only={t.diff} /></div>}
                  <div data-pictures className="grid gap-5 lg:grid-cols-2">
                    {envs.filter((e) => t.results[e]).map((e) => {
                      const r = t.results[e];
                      return (
                        <div key={e} className="min-w-0">
                          <p className="font-medium text-slate-900">{envText(e)}: {statusWord(r.status)}</p>
                          {r.reason && !hasDiff(t, repData) && <p className="break-words text-slate-700">{r.reason}</p>}
                          <ol className="my-2 ml-5 list-decimal text-xs text-slate-700">
                            {r.steps.map((s, i) => <li key={i} className="break-words py-0.5"><span className={s.status === "failed" ? "font-semibold text-red-700" : ""}>{s.text}</span>
                              {s.status !== "passed" && ` (${statusWord(s.status).toLowerCase()})`}{s.detail && !hasDiff(t, repData) && <span className="text-slate-500">: {s.detail}</span>}</li>)}
                          </ol>
                          <Shot runId={runId} rel={r.steps.find((s) => s.status === "failed" && s.screenshot)?.screenshot || (r.status === "skipped" || r.status === "blocked" ? "" : r.screenshot)} label={`${envText(e)} at the end of the test`} />
                        </div>
                      );
                    })}
                  </div>
                </td></tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Headers({ report }: { report: Report }) {
  const [at, setAt] = useState(0);
  const page = report.headers![at];
  return (
    <section className="card overflow-x-auto p-4 sm:p-5">
      <div className="flex flex-wrap items-center gap-3">
        <Title>HTTP headers</Title>
        <select aria-label="Page" value={at} onChange={(e) => setAt(Number(e.target.value))} className="rounded-lg border border-slate-300 px-2 py-1 text-sm">
          {report.headers!.map((h, i) => <option key={h.path} value={i}>{h.path}</option>)}
        </select>
        <span className="text-xs text-slate-600">{report.envs.map((e) => `${envText(e)}: ${page.loads[e].requests} requests, ${page.loads[e].bad.length} failed`).join(" · ")}</span>
      </div>
      <table className="mt-3 w-full min-w-[640px] table-fixed text-left text-xs">
        <thead className="text-slate-500"><tr><th className="w-40 py-1">Header</th>{report.envs.map((e) => <th key={e}>{envText(e)}</th>)}<th className="w-24">Result</th></tr></thead>
        <tbody className="divide-y divide-slate-100">
          {page.rows.map((r) => (
            <tr key={r.name} className={`align-top ${r.result === "ok" ? "" : "bg-amber-50"}`}>
              <td className="break-words py-1.5 pr-3 font-semibold text-slate-900">{r.name}</td>
              {report.envs.map((e) => <td key={e} className="break-words py-1.5 pr-3 text-slate-700"><span className="line-clamp-4" title={r[e] ?? ""}>{r[e] || <i className="text-slate-500">not sent</i>}</span></td>)}
              <td className="py-1.5"><span className={`chip ${statusStyle(r.result === "ok" ? "passed" : r.result === "different" ? "warning" : "failed")}`}>{r.text}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

/** Raw data for developers. Closed by default. */
function Details({ report }: { report: Report }) {
  const packages = report.changes?.packages.filter((p) => p.kind !== "library") ?? [];
  const visits = Object.entries(report.sweep).flatMap(([env, roles]) => Object.values(roles).flatMap((rows) => rows.map((r) => ({ env, ...r }))));
  const health = Object.values(report.health);
  if (!packages.length && !visits.length && !health.length) return null;
  const sum = "cursor-pointer text-sm font-medium text-slate-800";
  return (
    <section className="card grid grid-cols-[minmax(0,1fr)] gap-3 p-4 sm:p-5">
      <Title>More details</Title>
      {health.length > 0 && <details open><summary className={sum}>Drupal status and logs</summary><div className="mt-2 grid gap-3 lg:grid-cols-2">{health.map((h) => <HealthCard key={h.env} h={h} runId={report.run_id} />)}</div></details>}
      {packages.length > 0 && <details className="overflow-x-auto"><summary className={sum}>Updated modules ({packages.length})</summary>
        <table className="mt-2 w-full min-w-[520px] text-left text-sm"><thead className="text-xs text-slate-500"><tr><th>Module</th><th>From</th><th>To</th><th>Why it was released</th></tr></thead>
          <tbody className="divide-y divide-slate-100">{packages.map((p) => {
            const rel = report.releases.find((r) => `drupal/${r.project}` === p.name || (p.kind === "core" && r.project === "drupal"));
            return <tr key={p.name} className="align-top"><td className="py-1 font-medium">{p.name}{rel?.security && <span className="chip ml-2 bg-red-100 text-red-800">security</span>}</td><td>{p.old ?? "new"}</td><td>{p.new ?? "removed"}</td>
              <td className="text-xs text-slate-600">{rel?.summary} {rel?.release_link && <a className="text-indigo-700 underline" href={rel.release_link} target="_blank" rel="noreferrer">release notes</a>}</td></tr>;
          })}</tbody></table></details>}
      {visits.length > 0 && <details className="overflow-x-auto"><summary className={sum}>All pages visited ({visits.length})</summary>
        <table className="mt-2 w-full min-w-[520px] text-left text-xs"><thead className="text-slate-500"><tr><th>Where</th><th>As</th><th>Page</th><th>Answer</th><th>Result</th></tr></thead>
          <tbody className="divide-y divide-slate-100">{[...visits].sort((a, b) => Number(a.ok) - Number(b.ok)).map((r, i) => (
            <tr key={i} className="align-top"><td className="py-1">{envText(r.env)}</td><td>{r.role === "admin" ? "Admin" : "Visitor"}</td><td className="max-w-xs break-words">{r.path}</td><td>{r.status ?? "none"}</td><td className={`break-words ${r.ok ? "text-emerald-700" : "text-slate-800"}`}>{r.ok ? "OK" : r.problems.join("; ")}</td></tr>))}</tbody></table></details>}
    </section>
  );
}

function HealthCard({ h, runId }: { h: Health; runId: number }) {
  if (!h.checked) return <div className="rounded-lg border border-slate-200 bg-slate-50 p-4 text-sm"><b>{envText(h.env)}: not checked.</b> {h.skipped_reason}</div>;
  const rows = [...h.status_errors.map((e) => ({ level: "error", ...e })), ...h.status_warnings.map((e) => ({ level: "warning", ...e }))];
  return (
    <div className="min-w-0 rounded-lg border border-slate-200 p-4 text-sm">
      <p><b>{envText(h.env)}</b>: Drupal <b>{h.core_version || "unknown"}</b>{h.core_match === true && " (as expected)"}{h.core_match === false && <b className="text-red-700"> (expected {h.expected_core})</b>}{h.php_version && `, PHP ${h.php_version}`}</p>
      <h4 className="mt-3 font-medium">Status report</h4>
      {rows.length === 0 ? <p className="text-emerald-700">No errors or warnings.</p> : <ul className="grid gap-1">{rows.map((e, i) => <li key={i} className="break-words"><span className={`chip ${statusStyle(e.level)}`}>{statusWord(e.level)}</span> <b className="font-medium">{e.title}</b> {e.detail}</li>)}</ul>}
      {h.modules.length > 0 && <><h4 className="mt-3 font-medium">Updated modules</h4><ul>{h.modules.map((m) => <li key={m.name} className={m.ok ? "" : "text-red-700"}>{m.name}: expected {m.expected}, installed {m.installed || "unknown"} {m.note}</li>)}</ul></>}
      <h4 className="mt-3 font-medium">Log problems since {h.log_since}</h4>
      {h.log_entries.length === 0 ? <p className="text-emerald-700">None.</p> : <ul className="max-h-40 overflow-auto text-xs">{h.log_entries.map((l, i) => <li key={i} className="border-b border-slate-100 py-1"><b>{l.severity}</b> {l.date} · {l.type} · {l.message}</li>)}</ul>}
      <div data-pictures className="mt-3 grid gap-3 sm:grid-cols-2"><Shot runId={runId} rel={h.screenshots.status} label="Status report" /><Shot runId={runId} rel={h.screenshots.dblog} label="Log messages" /></div>
    </div>
  );
}

/** The client's rep sheet next to the website. */
function Reps({ data }: { data: RepData }) {
  const [all, setAll] = useState(false);
  return (
    <section className="card p-4 sm:p-5">
      <Title>The client's rep sheet and the website</Title>
      <p className="mt-1 text-sm text-slate-700">{data.file}: {data.right} of {data.places} places show the right rep. The contact details of {data.reps_right} of {data.reps} reps are correct.
        {data.zips && ` Zip code search: ${data.zips.right} of ${data.zips.asked} zip codes (one of every county) show the right rep.${data.zips.same_as_county ? ` ${data.zips.same_as_county} show the same difference as the search by county.` : ""}`}</p>
      <div className="mt-4"><RepDiff data={data} /></div>
      {data.notes.length > 0 && <>
        <h3 className="mt-4 text-sm font-semibold text-slate-900">Points to correct in the sheet ({data.notes.length})</h3>
        <ul className="mt-1 list-disc pl-5 text-sm text-slate-700">{(all ? data.notes : data.notes.slice(0, 15)).map((n) => <li key={n}>{n}</li>)}</ul>
        {data.notes.length > 15 && <button className="btn btn-ghost mt-3" onClick={() => setAll(!all)}>{all ? "Show less" : "Show all"}</button>}
      </>}
    </section>
  );
}
