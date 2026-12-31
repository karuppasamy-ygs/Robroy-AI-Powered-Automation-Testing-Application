import { useState } from "react";
import type { DiffRow, RepData } from "../api";

const KIND = {
  modified: { mark: "~", word: "Changed", row: "", chip: "bg-yellow-200 text-yellow-950" },
  added: { mark: "+", word: "Missing on the website", row: "bg-green-100", chip: "bg-green-200 text-green-950" },
  removed: { mark: "−", word: "Not in the sheet", row: "bg-red-100", chip: "bg-red-200 text-red-950" },
} as const;
type Kind = keyof typeof KIND;
const KINDS = Object.keys(KIND) as Kind[];

/** How many rows are changed, new or removed, in the colours of the table. */
export function DiffCounts({ counts }: { counts: Record<string, number> }) {
  return <span className="flex flex-wrap gap-1.5">{KINDS.map((k) => <span key={k} className={`chip ${KIND[k].chip}`}>{KIND[k].mark} {counts[k] ?? 0} {KIND[k].word.toLowerCase()}</span>)}</span>;
}

/** Client's sheet and website like in Git: yellow = other value, green = new in the sheet, red = only on the website.
 *  `only` shows one part, for example "places:modified". */
export default function RepDiff({ data, only = "" }: { data: RepData; only?: string }) {
  const [part, kind] = only.split(":");
  const diff = data.diff;
  if (!diff) return null;
  const pick = (rows: DiffRow[]) => rows.filter((r) => !kind || r.kind === kind);
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
      {(!part || part === "places") && <Table title="Places" first="Place" rows={pick(diff.places)} columns={{ code: "Rep code", ...diff.columns }} />}
      {(!part || part === "zips") && <Table title="Zip code search" note="Green: the zip code search on the website finds nobody." first="Place" rows={pick(diff.zips ?? [])} columns={{ zip_code: "Zip code", code: "Rep code", why: "Note", ...diff.columns }} />}
      {(!part || part === "reps") && <Table title="Contact details of the reps" first="Rep code" rows={pick(diff.reps)} columns={diff.columns} />}
    </div>
  );
}

function Table({ title, note = "", first, rows, columns }: { title: string; note?: string; first: string; rows: DiffRow[]; columns: Record<string, string> }) {
  const [all, setAll] = useState(false);
  if (rows.length === 0) return null;
  const counts = Object.fromEntries(KINDS.map((k) => [k, rows.filter((r) => r.kind === k).length]));
  const cell = "border border-slate-200 px-2 py-1.5 text-left align-top";
  return (
    <div className="min-w-0">
      <div className="mb-1.5 flex flex-wrap items-center gap-2"><h3 className="text-sm font-semibold text-slate-900">{title} ({rows.length})</h3><DiffCounts counts={counts} /></div>
      <p className="mb-1.5 text-xs text-slate-600">In a yellow cell: client's sheet → website. {note}</p>
      <div className="max-h-[70vh] overflow-auto rounded-lg border border-slate-200 bg-white" tabIndex={0} role="region" aria-label={title}>
        <table className="w-full min-w-max border-collapse text-sm">
          <thead className="sticky top-0 z-10 bg-slate-100 text-xs text-slate-700"><tr>{["", "Row", first, ...Object.values(columns)].map((h, i) => <th key={i} className={`${cell} font-semibold`}>{h || <span className="sr-only">Change</span>}</th>)}</tr></thead>
          <tbody>{(all ? rows : rows.slice(0, 15)).map((r, n) => (
            <tr key={n} className={KIND[r.kind].row}>
              <td className={`${cell} text-center font-bold ${KIND[r.kind].chip}`} title={KIND[r.kind].word}><span aria-hidden>{KIND[r.kind].mark}</span><span className="sr-only">{KIND[r.kind].word}</span></td>
              <td className={cell}>{r.line ?? "–"}</td>
              <td className={`${cell} font-medium text-slate-900`}>{r.name}</td>
              {Object.keys(columns).map((c) => {
                const v = r.cells[c];
                return typeof v === "object"
                  ? <td key={c} className={`${cell} max-w-64 bg-yellow-200 text-yellow-950 [overflow-wrap:anywhere]`}><b className="font-semibold">{v.sheet || "empty"}</b> → <b className="font-semibold">{v.site || "empty"}</b></td>
                  : <td key={c} className={`${cell} max-w-64 text-slate-800 [overflow-wrap:anywhere]`}>{v || "–"}</td>;
              })}
            </tr>))}</tbody>
        </table>
      </div>
      {rows.length > 15 && <button className="btn btn-ghost mt-2" onClick={() => setAll(!all)}>{all ? "Show less" : `Show all ${rows.length} rows`}</button>}
    </div>
  );
}
