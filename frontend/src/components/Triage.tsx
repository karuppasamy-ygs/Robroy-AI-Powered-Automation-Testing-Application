import { useState } from "react";
import { dateText, timeText, type Issue, type IssueStatus } from "../api";

export const STATUS: Record<Exclude<IssueStatus, "">, { text: string; style: string; help: string }> = {
  confirmed: { text: "Confirmed", style: "bg-red-100 text-red-800", help: "A real problem. It stays in the list until it is fixed." },
  known: { text: "Known issue", style: "bg-slate-200 text-slate-700", help: "Accepted for now. Next runs list it separately and do not count it." },
  false_positive: { text: "False positive", style: "bg-slate-200 text-slate-700", help: "Not a real problem. It is not counted, and the AI is told not to write this test again." },
  fixed: { text: "Fixed", style: "bg-emerald-100 text-emerald-800", help: "The next run checks it. If it is still there, it is shown as “Came back”." },
  wont_fix: { text: "Won't fix", style: "bg-slate-200 text-slate-700", help: "It stays as it is. Next runs do not count it." },
};

export function StatusChip({ status }: { status: IssueStatus }) {
  return status ? <span className={`chip ${STATUS[status].style}`}>{STATUS[status].text}</span> : null;
}

export function TrackChip({ issue }: { issue: Issue }) {
  if (!issue.track || issue.track === "known") return null;
  const style = issue.track === "back" ? "bg-red-600 text-white" : issue.track === "new" ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-700";
  return <span className={`chip ${style}`}>{issue.track_text.length > 40 ? "New" : issue.track_text}</span>;
}

/** The tester's decision about one problem, with notes. */
export default function Triage({ issue, onDecide }: { issue: Issue; onDecide: (id: string, status: IssueStatus | null, comment: string) => Promise<void> }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const save = (status: IssueStatus | null) => {
    setBusy(true); setError("");
    onDecide(issue.id, status, note).then(() => setNote("")).catch((e) => setError(String(e.message ?? e))).finally(() => setBusy(false));
  };
  return (
    <div className="mt-3 border-t border-slate-100 pt-3 text-sm">
      <div role="group" aria-label={`Status of: ${issue.title}`} className="flex flex-wrap items-center gap-1.5">
        <span className="mr-1 font-medium text-slate-900">Status</span>
        {(Object.keys(STATUS) as (keyof typeof STATUS)[]).map((key) => (
          <button key={key} type="button" disabled={busy} aria-pressed={issue.status === key} title={STATUS[key].help} onClick={() => save(issue.status === key ? "" : key)}
            className={`rounded-md border px-2.5 py-1 font-medium ${issue.status === key ? "border-indigo-600 bg-indigo-600 text-white" : "border-slate-300 bg-white text-slate-700 hover:border-indigo-400"}`}>{STATUS[key].text}</button>
        ))}
      </div>
      {issue.status && <p className="mt-1.5 text-xs text-slate-600">{STATUS[issue.status].help} Click the status again to remove it.</p>}
      {issue.comments.length > 0 && <ul className="mt-2 grid gap-1 rounded-lg bg-slate-50 px-3 py-2">
        {issue.comments.map((c, n) => <li key={n} className="break-words text-slate-800"><span className="text-xs text-slate-500">{dateText(c.at)}, {timeText(c.at)}, run #{c.run_id}: </span>
          {c.status != null && <b className="font-medium">{c.status ? STATUS[c.status].text : "Open again"}{c.text && ". "}</b>}{c.text}</li>)}
      </ul>}
      <form className="mt-2 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); if (note.trim()) save(null); }}>
        <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} aria-label="Note" placeholder="Write a note" className="min-w-0 flex-1 basis-48 rounded-lg border border-slate-300 px-3 py-1.5" />
        <button className="btn btn-ghost" disabled={busy || !note.trim()}>Save note</button>
      </form>
      {error && <p role="alert" className="mt-1 text-red-700">{error}</p>}
    </div>
  );
}
