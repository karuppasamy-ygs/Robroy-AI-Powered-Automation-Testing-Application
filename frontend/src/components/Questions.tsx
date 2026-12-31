import { useState } from "react";
import type { Answer, Question } from "../api";

/** Questions back to the tester before an own request is tested. Every question may stay empty. */
export default function Questions({ questions, round, busy, canSkip, onDone, onSkip }: {
  questions: Question[]; round: number; busy: boolean; canSkip: boolean; onDone: (a: Answer[]) => void; onSkip: () => void;
}) {
  const [given, setGiven] = useState<Record<string, string>>({});
  const set = (id: string, value: string) => setGiven((cur) => ({ ...cur, [id]: value }));
  return (
    <form className="mt-5 rounded-xl border border-indigo-300 bg-indigo-50 p-4" onSubmit={(e) => {
      e.preventDefault();
      onDone(questions.map((q) => ({ id: q.id, question: q.question, answer: (given[q.id] ?? "").trim() || "No answer", round })));
    }}>
      <h2 className="text-base font-semibold text-slate-900">A few questions, so the right things are tested</h2>
      <ol className="mt-3 grid gap-4">
        {questions.map((q) => (
          <li key={q.id} className="text-sm">
            <label htmlFor={`q-${q.id}`} className="font-medium text-slate-900">{q.question}</label>
            {q.why && <p className="text-xs text-slate-600">{q.why}</p>}
            {q.options.length > 0 && <div className="mt-2 flex flex-wrap gap-2">
              {q.options.map((o) => (
                <button key={o} type="button" aria-pressed={given[q.id] === o} onClick={() => set(q.id, given[q.id] === o ? "" : o)}
                  className={`rounded-full border px-3 py-1 text-left text-sm ${given[q.id] === o ? "border-indigo-600 bg-indigo-600 text-white" : "border-slate-300 bg-white text-slate-800 hover:border-slate-500"}`}>{o}</button>
              ))}
            </div>}
            <input id={`q-${q.id}`} value={given[q.id] ?? ""} onChange={(e) => set(q.id, e.target.value)} maxLength={900}
              placeholder={q.example ? `For example: ${q.example}` : "Or write your own answer"} className="mt-2 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm placeholder:text-slate-500" />
          </li>
        ))}
      </ol>
      <div className="mt-4 flex flex-wrap gap-2">
        <button className="btn btn-primary" disabled={busy}>{busy ? "One moment…" : "Continue"}</button>
        {canSkip && <button type="button" className="btn btn-ghost" disabled={busy} onClick={onSkip}>Skip and run now</button>}
      </div>
    </form>
  );
}
