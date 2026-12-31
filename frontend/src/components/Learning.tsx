import { useState } from "react";
import { api, dateText, envText, type Knowledge, type LearnedRow, type TesterQuestion } from "../api";

const Title = ({ children }: { children: React.ReactNode }) => <h2 className="text-lg font-semibold text-slate-900">{children}</h2>;

/** Business questions that the page itself does not answer. */
export function TesterQuestions({ items, site, runId }: { items: TesterQuestion[]; site: string; runId: number }) {
  return (
    <section className="card border-l-4 border-l-amber-500 p-4 sm:p-5">
      <Title>Questions for you ({items.length})</Title>
      <p className="mt-1 text-sm text-slate-600">The tool did not want to guess. Your answer is saved for this site and used in the next runs. It is sent to the AI model, so do not write passwords or client data here.</p>
      <ul className="mt-3 divide-y divide-slate-100">{items.map((q) => <Question key={q.key} q={q} site={site} runId={runId} />)}</ul>
    </section>
  );
}

function Question({ q, site, runId }: { q: TesterQuestion; site: string; runId: number }) {
  const [saved, setSaved] = useState(q.answer ?? "");
  const [text, setText] = useState("");
  const [open, setOpen] = useState(!q.answer);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = (answer: string) => {
    setBusy(true); setError("");
    api.answer(site, q.key, q.question, answer).then((r) => { setSaved(r.answer); setText(""); setOpen(false); }).catch((e) => setError(String(e.message ?? e))).finally(() => setBusy(false));
  };
  return (
    <li className="py-3 text-sm">
      <p className="break-words font-medium text-slate-900">{q.question}</p>
      <p className="mt-0.5 break-words text-slate-600">{q.why} <span className="text-slate-500">({q.envs.map(envText).join(" and ")}, {q.page})</span>
        {q.screenshot && <> <button type="button" data-picture={api.file(runId, q.screenshot)} data-title={q.question} className="font-medium text-indigo-700 underline">Show the page</button></>}</p>
      {!open ? (
        <p className="mt-2 break-words rounded-lg bg-emerald-50 px-3 py-2 text-emerald-900"><b className="font-medium">Your answer:</b> {saved} <button type="button" className="ml-1 font-medium underline" onClick={() => { setText(saved); setOpen(true); }}>Change</button></p>
      ) : (
        <form className="mt-2 grid gap-2" onSubmit={(e) => { e.preventDefault(); if (text.trim()) save(text); }}>
          {q.options.length > 0 && <div className="flex flex-wrap gap-1.5">{q.options.map((o) => <button key={o} type="button" disabled={busy} onClick={() => save(o)} className="rounded-md border border-slate-300 bg-white px-2.5 py-1 font-medium text-slate-700 hover:border-indigo-400">{o}</button>)}</div>}
          <div className="flex flex-wrap gap-2">
            <input value={text} onChange={(e) => setText(e.target.value)} maxLength={1000} aria-label={`Answer to: ${q.question}`} placeholder="Write your answer" className="min-w-0 flex-1 basis-48 rounded-lg border border-slate-300 px-3 py-1.5" />
            <button className="btn btn-primary" disabled={busy || !text.trim()}>Save answer</button>
          </div>
        </form>
      )}
      {error && <p role="alert" className="mt-1 text-red-700">{error}</p>}
    </li>
  );
}

/** Steps that the tool solved in another way during this run. */
export function SelfLearned({ items }: { items: LearnedRow[] }) {
  return (
    <section className="card p-4 sm:p-5">
      <Title>Solved by the tool itself ({items.length})</Title>
      <p className="mt-1 text-sm text-slate-600">In these tests a step did not work at first and was done in another way.</p>
      <ul className="mt-2 divide-y divide-slate-100 text-sm">{items.map((x, n) => (
        <li key={n} className="py-2.5">
          <span className="chip mr-2 bg-slate-100 text-slate-700">{envText(x.env)}</span><b className="font-medium text-slate-900">{x.test}</b>
          {x.recovered.map((t) => <p key={t} className="mt-1 break-words text-slate-700">{t}</p>)}
          {x.learned.length > 0 && <p className="mt-1 text-xs text-emerald-800">Self-learned: saved for future runs.</p>}
        </li>))}</ul>
    </section>
  );
}

/** Everything the tool remembers about a site. Loaded when it is opened. */
export function LearnedKnowledge({ site, name }: { site: string; name: string }) {
  const [data, setData] = useState<Knowledge | null>(null);
  const [error, setError] = useState("");
  const load = () => api.memory(site).then(setData).catch((e) => setError(String(e.message ?? e)));
  const forget = (kind: keyof Knowledge, id: number) => api.forget(kind, id).then(load).catch((e) => setError(String(e.message ?? e)));
  const Remove = ({ kind, id, what }: { kind: keyof Knowledge; id: number; what: string }) =>
    <button type="button" aria-label={`Forget: ${what}`} onClick={() => { if (confirm("Forget this entry? The tool may learn it again.")) forget(kind, id); }} className="shrink-0 self-start text-xs font-medium text-slate-500 underline hover:text-red-700">Forget</button>;
  const Count = ({ r }: { r: { hits: number; misses: number; stale: boolean; site: string } }) => (
    <span className="text-xs text-slate-500">worked {r.hits}×{r.misses > 0 && `, failed ${r.misses}×`}{r.site !== site && `, learned on ${r.site}`}{r.stale && <b className="font-medium text-amber-800"> · out of date, will be looked up again</b>}</span>
  );
  return (
    <details className="card p-4 sm:p-5" onToggle={(e) => { if (e.currentTarget.open) load(); }}>
      <summary className="cursor-pointer text-lg font-semibold text-slate-900">Learned knowledge about {name}</summary>
      {error && <p role="alert" className="mt-2 text-sm text-red-700">{error}</p>}
      {data && <div className="mt-3 grid gap-5 text-sm">
        <div><h3 className="font-semibold text-slate-900">Lessons ({data.lessons.length})</h3>
          <ul className="mt-1 divide-y divide-slate-100">{data.lessons.map((r) => <li key={r.id} className="flex gap-3 py-2"><div className="min-w-0 flex-1 break-words text-slate-800">{r.lesson}<div><code className="text-xs text-slate-500">{r.page_pattern}</code> <Count r={r} /></div></div><Remove kind="lessons" id={r.id} what={r.lesson} /></li>)}</ul>
          {data.lessons.length === 0 && <p className="text-slate-600">Nothing yet. A lesson is saved when the tool solves a blocked step.</p>}</div>
        <div><h3 className="font-semibold text-slate-900">Your answers ({data.answers.length})</h3>
          <ul className="mt-1 divide-y divide-slate-100">{data.answers.map((a) => <li key={a.id} className="flex gap-3 py-2"><div className="min-w-0 flex-1 break-words"><span className="text-slate-700">{a.question}</span> <b className="font-medium text-slate-900">{a.answer}</b> <span className="text-xs text-slate-500">{dateText(a.updated_at)}</span></div><Remove kind="answers" id={a.id} what={a.question} /></li>)}</ul>
          {data.answers.length === 0 && <p className="text-slate-600">No answers yet.</p>}</div>
        <div><h3 className="font-semibold text-slate-900">Buttons and fields that work ({data.selectors.length})</h3>
          <ul className="mt-1 max-h-96 divide-y divide-slate-100 overflow-y-auto">{data.selectors.map((r) => <li key={r.id} className="flex gap-3 py-2"><div className="min-w-0 flex-1 break-words text-slate-800">{r.purpose || "Used by a test"}<div className="break-all"><code className="text-xs text-slate-500">{r.page_pattern} · {r.selector}</code></div><Count r={r} /></div><Remove kind="selectors" id={r.id} what={r.selector} /></li>)}</ul>
          {data.selectors.length === 0 && <p className="text-slate-600">Nothing yet.</p>}</div>
      </div>}
    </details>
  );
}
