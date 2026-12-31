// Types and calls for the FastAPI backend.

export interface SiteInfo {
  key: string; name: string; dev_url: string; live_url: string; dev_branch: string; live_branch: string;
  subsystems: string[]; has_dev: boolean; has_live: boolean; admin_dev: boolean; admin_live: boolean;
}
export interface Meta {
  sites: SiteInfo[];
  modes: { key: string; label: string }[]; offered_modes: string[];
  agents: { key: string; label: string }[];
  stages: string[];
  ai: Record<string, { model: string; available: boolean }>;
  test_data: { email: string; prefix: string };
}
export interface RunBrief {
  id: number; label: string; batch_id: string; site: string; mode: string; env: string; prompt: string;
  status: "queued" | "running" | "done" | "error" | "cancelled";
  verdict: string; summary: string; created_at: string; started_at: string | null; finished_at: string | null;
  track?: Track | null;
  rep_changes?: Record<string, number> | null;
}
export interface Track { new: number; back: number; seen: number; known: number }
export type IssueStatus = "" | "confirmed" | "known" | "false_positive" | "fixed" | "wont_fix";
export interface IssueNote { at: string; run_id: number; text: string; status?: IssueStatus }
export type Mode = "client" | "developer";
export type Severity = "error" | "warning" | "info";
export interface Issue {
  category: string; category_title: string; severity: Severity; agent: string; area: string; title: string; what: string; why: string; check: string; expected: string; hint: string; priority: string; technical?: string; by_ai?: boolean; pages: string[];
  envs: string[]; where: string; new: boolean; shots: Record<string, string>; diff: string; test: boolean; ai_tests?: string[];
  steps?: string[]; viewport?: string;
  id: string; status: IssueStatus; comments: IssueNote[]; track: "" | "new" | "back" | "seen" | "known"; track_text: string; sources: [string, string][];
}
export interface TestResult {
  status: string; reason: string; seconds: number; screenshot: string;
  steps: { text: string; status: string; detail: string; screenshot: string }[];
}
export interface TestRow { title: string; kind: string; agent: string; area: string; expected: string; diff?: string; commit: string; source: string; results: Record<string, TestResult> }
export interface Area {
  agent: string; title: string; text: string; unit: string; status: "passed" | "warning" | "error" | "not_tested";
  done: number; passed: number; failed: number; warning: number; not_tested: number; seconds: number; summary: string;
}
export interface Artifact {
  filename: string; rel_path: string; size_bytes: number; size_text: string;
  is_pdf: boolean; label: string; env: string; case_title: string; status: string;
}
export interface FlowSummaryRow {
  title: string; area: string; env: string; status: string; what: string;
  steps?: string[]; inputs: string[]; outputs: string[]; outcome: string; note?: string; screenshot: string;
}
export interface TesterQuestion { key: string; question: string; why: string; options: string[]; page: string; test: string; envs: string[]; screenshot: string; answer?: string }
export interface LearnedRow { test: string; env: string; recovered: string[]; learned: string[] }
interface Remembered { id: number; site: string; subsystem: string; page_pattern: string; selector: string; hits: number; misses: number; stale: boolean; source: string; updated_at: string }
export interface Knowledge {
  selectors: (Remembered & { purpose: string; confidence: number })[];
  lessons: (Remembered & { lesson: string; cause: string; action: string; workflow_id: string })[];
  answers: { id: number; question_key: string; question: string; answer: string; updated_at: string }[];
}
export interface View {
  questions_for_tester?: TesterQuestion[]; learned?: LearnedRow[];
  version?: number;
  known: Issue[]; track: Track;
  issues: Issue[]; tests_to_review?: Issue[]; tests: TestRow[]; areas: Area[];
  not_tested: { title: string; why: string; envs: string[] }[];
  flow_summary?: FlowSummaryRow[];
  artifacts?: Artifact[];
  result: string; what: string;
  counts: { error: number; warnings: number; info: number; review?: number; passed: number; failed: number; warning: number; not_tested: number };
  timing: { started: string | null; finished: string | null; seconds: number | null; text: string };
}
export interface Commit { hash: string; author: string; date: string; time: string; subject: string; branches: string[] }
export interface CommitDay { day: string; commits: Commit[] }
export interface HeaderPage {
  path: string; screenshot: string; rows: ({ name: string; result: "ok" | "different" | "missing" | "exposed"; text: string } & Record<string, string | null>)[];
  loads: Record<string, { status: number | null; requests: number; seconds: number; bad: { url: string; problem: string; own: boolean }[] }>;
}
export interface Interpretation { sites: string[]; site_names: string[]; from_prompt: boolean; env: string; mode: string; what: string; notes: string[] }
export interface RunEvent {
  id: number; ts: string; kind: "stage" | "log" | "case" | "plan" | "agent" | "done";
  stage: string; agent: string; level: "info" | "warning" | "error"; message: string;
  data: Record<string, any>;
}
export interface Capture { env: string; path: string; viewport: string; status: number | null; screenshot: string; issues: string[]; error: string; fold_screenshot?: string }
export interface Comparison {
  path: string; viewport: string; dev: Capture | null; live: Capture | null; diff_image: string;
  diff_ratio: number | null; height_delta: number; new_on_dev: string[]; style_changes?: string[]; dom_changes?: string[]; vision_summary: string;
  vision_issues: { severity: string; area: string; description: string }[];
}
export interface Health {
  env: string; checked: boolean; skipped_reason: string; core_version: string; expected_core: string;
  core_match: boolean | null; php_version: string; log_since: string;
  status_errors: { title: string; detail: string }[]; status_warnings: { title: string; detail: string }[];
  modules: { name: string; expected: string; installed: string; enabled: boolean; ok: boolean; note: string }[];
  log_entries: { severity: string; type: string; date: string; message: string }[];
  screenshots: Record<string, string>;
}
export interface Report {
  rerun_of?: number | null; rerun?: { title: string; priority: string; states: Record<string, "fixed" | "still" | "unclear"> }[];
  run_id: number; site: SiteInfo; mode: string; envs: string[]; prompt: string; verdict: string;
  summary: string; summary_by: string;
  plan: { understanding: string; brain: string; assignments: { agent: string; title: string; focus: string; reason: string; paths: string[] }[] };
  agents: { agent: string; title: string; status: string; summary: string; brain: string; seconds: number }[];
  changes: null | {
    base_ref: string; head_ref: string; commits: { hash: string; author: string; date: string; subject: string }[];
    files: { path: string; status: string; bucket: string }[]; counts: Record<string, number>;
    packages: { name: string; old: string | null; new: string | null; kind: string }[];
  };
  releases: { project: string; old: string | null; new: string | null; security: boolean; summary: string; release_link: string; areas: string[]; advisories: string[] }[];
  health: Record<string, Health>;
  sweep: Record<string, Record<string, { path: string; role: string; status: number | null; ok: boolean; problems: string[]; screenshot: string }[]>>;
  visual: Comparison[]; view: View; headers?: HeaderPage[]; rep_data?: RepData | null;
  commits?: (Commit & { files: string[]; note: string })[];
}
export interface RunDetail extends RunBrief { report: Report | null }
export interface RunRequest {
  sites: string[]; mode: string; env: string; prompt: string; commit_day: string | null; scopes: string[]; rep_file: string; answers: Answer[];
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail ?? detail; } catch { /* keep status text */ }
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return res.json() as Promise<T>;
}

const send = (method: string, body?: unknown): RequestInit =>
  ({ method, headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });

export interface Question { id: string; question: string; why: string; options: string[]; example: string }
export interface Answer { id: string; question: string; answer: string; round: number }
export interface Ask { prompt: string; sites: string[]; env: string; scopes: string[]; answers: Answer[] }
export interface TestCaseRun { run_id: number; site: string; env: string; label: string; prompt: string; created_at: string; tests: TestRow[]; rep_data?: RepData | null }

export interface RepSheet { id: string; name: string; sites: { site: string; name: string; places: number; reps: number }[]; other: { brand: string; rows: number }[] }
export type DiffCell = string | { sheet: string; site: string };
export interface DiffRow { kind: "modified" | "added" | "removed"; line: number | null; name: string; cells: Record<string, DiffCell> }
export interface RepData {
  diff?: { columns: Record<string, string>; places: DiffRow[]; reps: DiffRow[]; zips?: DiffRow[] };
  zips?: { asked: number; right: number; same_as_county: number; missing: number; wrong: number };
  file: string; places: number; right: number; reps: number; reps_right: number; notes: string[]; sample: string[];
  details: { code: string; agency: string; field: string; line: number; sheet: string; site: string; places: number }[];
  wrong: { line: number; place: string; sheet: string; site: string }[];
}

export const api = {
  answer: (site: string, question_key: string, question: string, answer: string) =>
    fetch("/api/memory/answer", send("POST", { site, question_key, question, answer })).then((r) => json<{ saved: { answer: string } }>(r)).then((d) => d.saved),
  memory: (site: string) => fetch(`/api/memory/${site}`).then((r) => json<Knowledge>(r)),
  forget: (kind: keyof Knowledge, id: number) => fetch(`/api/memory/${kind}/${id}`, send("DELETE")).then((r) => json<{ forgotten: boolean }>(r)),
  uploadReps: (file: File) => { const body = new FormData(); body.append("file", file); return fetch("/api/rep-sheet", { method: "POST", body }).then((r) => json<RepSheet>(r)); },
  clarify: (req: Ask) => fetch("/api/clarify", send("POST", req)).then((r) => json<{ questions: Question[] }>(r)).then((d) => d.questions),
  testCases: () => fetch("/api/testcases").then((r) => json<{ runs: TestCaseRun[] }>(r)).then((d) => d.runs),
  interpret: (req: Ask) => fetch("/api/interpret", send("POST", req)).then((r) => json<Interpretation>(r)),
  commits: (site: string) => fetch(`/api/sites/${site}/commits`).then((r) => json<{ days: CommitDay[] }>(r)).then((d) => d.days),
  saveLogin: (site: string, env: string, username: string, password: string) => fetch(`/api/logins/${site}/${env}`, send("PUT", { username, password })).then((r) => json<{ saved: boolean }>(r)),
  removeLogin: (site: string, env: string) => fetch(`/api/logins/${site}/${env}`, send("DELETE")).then((r) => json<{ saved: boolean }>(r)),
  testLogin: (site: string, env: string) => fetch(`/api/logins/${site}/${env}/test`, send("POST")).then((r) => json<{ ok: boolean; reason: string }>(r)),
  meta: () => fetch("/api/meta").then((r) => json<Meta>(r)),
  runs: () => fetch("/api/runs").then((r) => json<{ runs: RunBrief[] }>(r)).then((d) => d.runs),
  run: (id: number) => fetch(`/api/runs/${id}`).then((r) => json<RunDetail>(r)),
  start: (req: RunRequest) =>
    fetch("/api/runs", send("POST", req))
      .then((r) => json<{ runs: RunBrief[] }>(r)).then((d) => d.runs),
  cancel: (id: number) => fetch(`/api/runs/${id}/cancel`, { method: "POST" }).then((r) => json<{ cancelled: boolean }>(r)),
  file: (runId: number, rel: string) => `/files/${runId}/${rel.split("/").map(encodeURIComponent).join("/")}`,
  pdfUrl: (id: number, view: Mode) => `/api/runs/${id}/export?view=${view}`,
  decide: (id: number, issue: string, status: IssueStatus | null, comment: string) =>
    fetch(`/api/runs/${id}/issues/${issue}`, send("PUT", { status, comment })).then((r) => json<RunDetail>(r)),
  rerun: (id: number) => fetch(`/api/runs/${id}/rerun`, send("POST")).then((r) => json<{ run: RunBrief }>(r)).then((d) => d.run),
  rerunIssue: (runId: number, issueId: string) => fetch(`/api/runs/${runId}/issues/${encodeURIComponent(issueId)}/rerun`, { method: "POST" }).then((r) => json<{ run: RunBrief }>(r)).then((d) => d.run),
};

export const verdictStyle = (v: string) =>
  v === "PASS" ? "bg-emerald-100 text-emerald-800" : v === "FAIL" ? "bg-red-100 text-red-800" : v ? "bg-amber-100 text-amber-800" : "bg-slate-100 text-slate-600";
export const statusStyle = (s: string) =>
  s === "passed" || s === "done" ? "bg-emerald-100 text-emerald-800" : s === "failed" || s === "error" ? "bg-red-100 text-red-800"
    : s === "running" ? "bg-indigo-100 text-indigo-800" : s === "warning" ? "bg-amber-100 text-amber-800" : s === "inconclusive" ? "bg-red-100 text-red-800" : "bg-slate-200 text-slate-700";
export const statusWord = (s: string) =>
  ({ recovered: "Solved in another way", passed: "Passed", failed: "Failed", error: "Error", warning: "Warning", inconclusive: "Failed", skipped: "Not tested", blocked: "Not tested",
    not_tested: "Not tested", running: "Testing", queued: "Waiting", done: "Done", cancelled: "Stopped" } as Record<string, string>)[s] ?? s;

/** "Mon, 28 Dec 2026" and "11:02 AM", always in the tester's own time zone. */
export const dateText = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric" }) : "");
export const timeText = (iso: string | null) => (iso ? new Date(iso).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }) : "");
export const duration = (seconds: number | null) => {
  if (seconds == null) return "";
  const s = Math.round(seconds);
  return s < 60 ? `${s} sec` : s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} sec` : `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
};
export const between = (a: string | null, b: string | null) => (a && b ? (Date.parse(b) - Date.parse(a)) / 1000 : null);
export const envText = (env: string) => (env === "both" ? "Dev and Live" : env === "dev" ? "Dev" : "Live");
export const resultText = (verdict: string) =>
  ({ FAIL: "Needs fixing", "PASS WITH WARNINGS": "Works, with points to check", PASS: "Everything works", "NOT TESTED": "Not tested" } as Record<string, string>)[verdict] ?? verdict;
