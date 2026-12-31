import { useEffect, useState } from "react";
import { api, dateText, envText, type Answer, type CommitDay, type Interpretation, type Meta, type Question, type RepSheet, type RunBrief } from "../api";
import Questions from "./Questions";
import SiteLogo from "./SiteLogo";

const SCOPES = [
  { key: "latest", title: "Latest changes", hint: "Writes test cases for the newest commits and tests exactly those changes." },
  { key: "complete", title: "Complete site", hint: "Checks every area and the admin pages, and creates and deletes a test page on Dev." },
  { key: "custom", title: "Own request", hint: "Describe it in your words, for example a new page. You may get a few questions first." },
  { key: "reps", title: "Rep locator data", hint: "Upload the client's rep sheet. Every row is compared with what the website shows." },
];
const ENVS = [
  { key: "both", label: "Dev and Live", hint: "Test both and compare" },
  { key: "dev", label: "Only Dev", hint: "Forms may be sent" },
  { key: "live", label: "Only Live", hint: "Only reads, never changes" },
];

export default function Launch({ meta, onStarted }: { meta: Meta; onStarted: (runs: RunBrief[]) => void }) {
  const [sites, setSites] = useState<string[]>([]);
  const [scopes, setScopes] = useState<string[]>(["latest"]);
  const [answers, setAnswers] = useState<Answer[]>([]);
  const [questions, setQuestions] = useState<Question[]>([]);
  const [sheet, setSheet] = useState<RepSheet | null>(null);
  const [sheetNote, setSheetNote] = useState("");
  const [env, setEnv] = useState("both");
  const [prompt, setPrompt] = useState("");
  const [reading, setReading] = useState<Interpretation | null>(null);
  const [days, setDays] = useState<CommitDay[] | null>(null);
  const [daysError, setDaysError] = useState("");
  const [day, setDay] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const all = meta.sites.map((s) => s.key);
  const toggle = (key: string) => setSites((cur) => (cur.includes(key) ? cur.filter((k) => k !== key) : [...cur, key]));

  const custom = scopes.includes("custom");
  const reps = scopes.includes("reps");
  async function upload(file: File | undefined) {
    if (!file) return;
    setSheet(null);
    setSheetNote("Reading the sheet…");
    try {
      const found = await api.uploadReps(file);
      setSheet(found);
      setSheetNote("");
      // The sheet decides which rep locators are compared.
      if (sites.length === 0 || scopes.length === 1) setSites(found.sites.map((s) => s.site));
    } catch (e) {
      setSheetNote(e instanceof Error ? e.message : String(e));
    }
  }
  const flip = (key: string) => setScopes((cur) => (cur.includes(key) ? cur.filter((k) => k !== key) : [...cur, key]));
  // A changed request makes earlier questions and answers useless.
  useEffect(() => { setAnswers([]); setQuestions([]); }, [prompt, sites, scopes]);

  // What will the server do with this text? Shown before the tester presses Run.
  useEffect(() => {
    let old = false;
    const timer = setTimeout(() => api.interpret({ prompt, sites, env, scopes, answers }).then((r) => { if (!old) setReading(r); }).catch(() => undefined), 300);
    return () => { old = true; clearTimeout(timer); };
  }, [prompt, sites, scopes, env, answers]);

  const target = reading?.sites ?? [];
  const only = target.length === 1 ? target[0] : "";
  const showDays = scopes.includes("latest") && only !== "";
  useEffect(() => {
    setDays(null); setDay(""); setDaysError("");
    if (!showDays) return;
    let old = false;
    api.commits(only).then((d) => { if (!old) setDays(d); }).catch((e) => { if (!old) setDaysError(String(e.message ?? e)); });
    return () => { old = true; };
  }, [only, showDays]);

  async function start(given: Answer[]) {
    const started = await api.start({ sites, mode: "full_site", env, prompt, commit_day: showDays && day ? day : null, scopes, answers: given, rep_file: reps && sheet ? sheet.id : "" });
    onStarted(started);
  }

  /** An own request may lead to questions first; the run starts when nothing is unclear any more. */
  async function run(given: Answer[] = answers, ask = true) {
    setBusy(true);
    setError("");
    try {
      if (prompt.trim() && ask) {
        const open = await api.clarify({ prompt, sites, env, scopes, answers: given });
        setAnswers(given);
        setQuestions(open);
        if (open.length > 0) return;
      }
      await start(given);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const box = (on: boolean) => (on ? "border-indigo-500 bg-indigo-50 ring-1 ring-indigo-500" : "border-slate-200 bg-white hover:border-slate-400");

  return (
    <section className="card @container p-4 sm:p-5">
      <h1 className="text-xl font-semibold text-slate-900">Start a test run</h1>

      <div className="mt-5">
        <div className="flex items-center justify-between">
          <span className="label">1 · Site</span>
          <span className="mb-1.5 flex gap-2">
            <a href="#/logins" className="rounded-md bg-indigo-600 px-2 py-1 text-xs font-medium text-white hover:bg-indigo-700">Add Login</a>
            <button className="rounded-md bg-indigo-600 px-2 py-1 text-xs font-medium text-white hover:bg-indigo-700" onClick={() => setSites(sites.length === all.length ? [] : all)}>
              {sites.length === all.length ? "Clear All" : "Select All"}
            </button>
          </span>
        </div>
        <div className="grid gap-2 @md:grid-cols-2 @xl:grid-cols-3">
          {meta.sites.map((s) => {
            const logins = [s.admin_dev && "Dev", s.admin_live && "Live"].filter(Boolean).join(" + ");
            return (
              <button key={s.key} onClick={() => toggle(s.key)} aria-pressed={sites.includes(s.key)}
                className={`flex items-center gap-3 rounded-lg border px-3 py-2 text-left text-sm transition ${box(sites.includes(s.key))}`}>
                <SiteLogo site={s.key} />
                <span className="min-w-0">
                  <span className="block font-medium text-slate-900">{s.name}</span>
                  <span className={`block text-xs ${logins ? "text-emerald-700" : "text-slate-500"}`}>{logins ? `Admin login: ${logins}` : "No admin login"}</span>
                </span>
              </button>
            );
          })}
        </div>
      </div>

      <div className="mt-6">
        <span className="label">2 · Where</span>
        <div className="grid grid-cols-3 gap-2">
          {ENVS.map((e) => (
            <button key={e.key} onClick={() => setEnv(e.key)} aria-pressed={env === e.key} className={`rounded-lg border px-2 py-2 text-center text-sm ${box(env === e.key)}`}>
              <span className="block font-medium text-slate-900">{e.label}</span>
              <span className="block text-[11px] leading-tight text-slate-500">{e.hint}</span>
            </button>
          ))}
        </div>
      </div>

      <fieldset className="mt-6">
        <legend className="label">3 · What to test (one or more)</legend>
        <div className="grid gap-2 @lg:grid-cols-2">
          {SCOPES.map((o) => (
            <label key={o.key} className={`flex cursor-pointer items-start gap-3 rounded-lg border px-3 py-2 text-sm ${box(scopes.includes(o.key))}`}>
              <input type="checkbox" className="mt-1" checked={scopes.includes(o.key)} onChange={() => flip(o.key)} />
              <span><span className="font-medium text-slate-900">{o.title}</span><br /><span className="text-xs text-slate-500">{o.hint}</span></span>
            </label>
          ))}
        </div>
      </fieldset>

      {reps && (
        <div className="mt-4 rounded-lg border border-slate-300 bg-white p-3 text-sm">
          <label className="label" htmlFor="rep-sheet">The client's rep sheet (.csv or .xlsx)</label>
          <input id="rep-sheet" type="file" accept=".csv,.xlsx" onChange={(e) => upload(e.target.files?.[0])}
            className="block w-full text-sm text-slate-700 file:mr-3 file:rounded-lg file:border file:border-solid file:border-slate-300 file:bg-white file:px-3 file:py-1.5 file:text-sm file:font-medium" />
          {sheetNote && <p className="mt-2 text-slate-700" role="status">{sheetNote}</p>}
          {sheet && <ul className="mt-2 text-slate-800">
            {sheet.sites.map((s) => <li key={s.site}><b className="font-medium">{s.name}</b>: {s.places.toLocaleString()} places, {s.reps} reps</li>)}
            {sheet.other.map((o) => <li key={o.brand} className="text-slate-600">{o.brand}: {o.rows.toLocaleString()} rows, not tested (no site with this brand has a rep locator)</li>)}
          </ul>}
          <p className="mt-2 text-xs text-slate-600">Needed columns: County, State Abbr, Rep Code, and a Brand column or one tab per brand. Only the brands in the sheet are compared, each with its own site. The sheet stays on this server and is not sent to an AI model.</p>
        </div>
      )}

      <div className="mt-4">
        <label className="label" htmlFor="prompt">4 · {custom ? "Your request (needed)" : "Notes for the test (optional)"}</label>
        <textarea id="prompt" value={prompt} onChange={(e) => setPrompt(e.target.value)} rows={custom ? 4 : 3} maxLength={4000} required={custom}
          placeholder={custom ? 'For example: On Stahlin we built the new page /request-a-demo with a form. It must show "Request a demo".' : "For example: Look closely at the request headers and the page /literature."}
          className="w-full rounded-xl border border-slate-300 bg-white px-4 py-3 text-sm outline-none placeholder:text-slate-500 focus:border-indigo-500 focus:ring-2 focus:ring-indigo-200" />
      </div>

      {showDays && (
        <div className="mt-6">
          <span className="label">Which commits</span>
          {daysError ? <p className="text-sm text-red-700">The commits could not be read: {daysError}</p>
            : !days ? <p className="text-sm text-slate-500">Reading the latest commits…</p> : (
              <div className="grid max-h-72 gap-2 overflow-auto">
                <label className={`flex cursor-pointer items-center gap-3 rounded-lg border px-3 py-2 text-sm ${box(day === "")}`}>
                  <input type="radio" name="day" checked={day === ""} onChange={() => setDay("")} />
                  <span><b className="font-medium text-slate-900">Automatic</b> <span className="text-xs text-slate-500">The newest date, or the newest date that matches your text</span></span>
                </label>
                {days.map((d) => (
                  <label key={d.day} className={`flex cursor-pointer items-start gap-3 rounded-lg border px-3 py-2 text-sm ${box(day === d.day)}`}>
                    <input type="radio" name="day" className="mt-1" checked={day === d.day} onChange={() => setDay(d.day)} />
                    <span className="min-w-0">
                      <b className="font-medium text-slate-900">{dateText(`${d.day}T12:00:00`)}</b>
                      {d.commits.map((c) => (
                        <span key={c.hash} className="block text-xs text-slate-600">{c.subject} <span className="text-slate-400">({c.branches.map(envText).join(" + ")})</span></span>
                      ))}
                    </span>
                  </label>
                ))}
              </div>
            )}
        </div>
      )}

      {reading && (target.length > 0 || prompt.trim() !== "") && (
        <div className={`mt-3 rounded-lg border p-3 text-sm ${target.length ? "border-indigo-200 bg-indigo-50 text-slate-800" : "border-slate-200 bg-slate-50 text-slate-600"}`} aria-live="polite">
          {target.length === 0 ? reading.what : (
            <dl className="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-x-2 gap-y-1">
              <dt className="text-slate-500">Site</dt><dd className="font-medium">{reading.site_names.join(", ")}{reading.from_prompt && <span className="font-normal text-slate-500"> (from your text)</span>}</dd>
              <dt className="text-slate-500">Where</dt><dd className="font-medium">{envText(reading.env)}</dd>
              <dt className="text-slate-500">Will test</dt><dd className="font-medium">{reading.what}</dd>
            </dl>
          )}
          {reading.notes.map((n) => <p key={n} className="mt-1 text-xs text-slate-600">{n}</p>)}
        </div>
      )}

      {error && <div className="mt-4 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">{error}</div>}
      {questions.length > 0 ? (
        <Questions key={answers.length} questions={questions} round={new Set(answers.map((a) => a.round)).size + 1} busy={busy} canSkip={target.length > 0}
          onDone={(given) => run([...answers, ...given])} onSkip={() => run(answers, false)} />
      ) : (() => {
        const disabledReason = scopes.length === 0 ? "Select at least one item under “3 · What to test”."
          : custom && !prompt.trim() ? "Describe what you want tested in box 4."
            : reps && !sheet ? "Upload the client's rep sheet (.csv or .xlsx) first."
              : target.length === 0 && !prompt.trim() ? "Select a site under “1 · Site” to start."
                : "";
        return (
          <div className="mt-5 flex flex-wrap items-center gap-3">
            <button className="btn btn-primary w-full px-8 sm:w-auto" disabled={busy || Boolean(disabledReason)} onClick={() => run()}>
              {busy ? (prompt.trim() ? "Reading your request…" : "Starting…") : target.length > 1 ? `Run on ${target.length} sites` : "Run"}
            </button>
            {disabledReason && !busy && <span className="text-xs text-slate-600">{disabledReason}</span>}
          </div>
        );
      })()}
      <p className="mt-3 text-xs text-slate-600"><b>Always safe:</b> Live is never changed, and a CAPTCHA is never bypassed. Test data is <code>{meta.test_data.email}</code> and text that starts with <code>test</code>.</p>
    </section>
  );
}
