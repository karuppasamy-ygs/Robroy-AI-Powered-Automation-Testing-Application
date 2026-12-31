// Tells the tester that a test run has finished: a sound, a message of the computer and a box on the page.
import { useEffect, useRef, useState } from "react";
import { resultText, type RunBrief, type SiteInfo } from "../api";

const canNotify = "Notification" in window;
let audio: AudioContext | null = null;

/** Browsers only allow sound after a click or key press on the page, so the first one switches it on. */
function wakeAudio() {
  audio ??= new AudioContext();
  if (audio.state === "suspended") void audio.resume().catch(() => undefined);
}

/** Three rising notes for a finished run, two falling ones for a run that stopped with an error. */
function chime(ok: boolean) {
  wakeAudio();
  const ctx = audio!;
  (ok ? [659, 784, 1047] : [440, 294]).forEach((pitch, i) => {
    const at = ctx.currentTime + 0.05 + i * 0.2;
    const tone = ctx.createOscillator(), volume = ctx.createGain();
    tone.frequency.value = pitch;
    volume.gain.setValueAtTime(0.0001, at);
    volume.gain.exponentialRampToValueAtTime(0.4, at + 0.02);
    volume.gain.exponentialRampToValueAtTime(0.0001, at + 0.6);
    tone.connect(volume).connect(ctx.destination);
    tone.start(at);
    tone.stop(at + 0.65);
  });
}

const finished = (r: RunBrief) => r.status === "done" || r.status === "error";

export default function RunAlerts({ runs, sites }: { runs: RunBrief[] | null; sites: SiteInfo[] }) {
  const [on, setOn] = useState(() => localStorage.getItem("run-alerts") !== "off");
  const [allowed, setAllowed] = useState(canNotify ? Notification.permission : "denied");
  const [boxes, setBoxes] = useState<RunBrief[]>([]);
  const seen = useRef<Set<number> | null>(null);
  const name = (r: RunBrief) => sites.find((s) => s.key === r.site)?.name ?? r.site;
  const title = (r: RunBrief) => (r.status === "done" ? `Testing finished: ${name(r)}` : `Testing stopped with an error: ${name(r)}`);

  useEffect(() => {
    window.addEventListener("pointerdown", wakeAudio);
    window.addEventListener("keydown", wakeAudio);
    return () => { window.removeEventListener("pointerdown", wakeAudio); window.removeEventListener("keydown", wakeAudio); };
  }, []);

  useEffect(() => {
    if (!runs) return;
    const done = runs.filter(finished);
    const fresh = seen.current ? done.filter((r) => !seen.current!.has(r.id)) : [];   // old runs are not announced
    seen.current = new Set([...(seen.current ?? []), ...done.map((r) => r.id)]);
    if (!fresh.length || !on) return;
    setBoxes((old) => [...fresh, ...old].slice(0, 4));
    chime(fresh.every((r) => r.status === "done"));
    if (canNotify && Notification.permission === "granted") {
      for (const r of fresh) {
        const note = new Notification(title(r), { body: `Run ${r.id}: ${resultText(r.verdict) || r.summary}`.slice(0, 200), tag: `run-${r.id}`, requireInteraction: true });
        note.onclick = () => { window.focus(); window.location.hash = `#/runs/${r.id}`; note.close(); };
      }
    }
  }, [runs]);

  const ask = async () => { if (canNotify && Notification.permission === "default") setAllowed(await Notification.requestPermission()); };
  const toggle = () => {
    localStorage.setItem("run-alerts", on ? "off" : "on");
    setOn(!on);
    if (!on) { chime(true); void ask(); }
  };

  return (
    <>
      <div className="flex w-full flex-col items-start gap-1 text-xs font-medium text-indigo-50 sm:mt-auto sm:px-3">
        <button type="button" role="switch" aria-checked={on} onClick={toggle} className="flex items-center gap-2 rounded py-1 hover:underline"
          title="Plays a sound and shows a message when a test run has finished. Keep this page open.">
          <span className={`h-2 w-2 rounded-full ${on ? "bg-emerald-400" : "bg-slate-300"}`} />{on ? "Finish sound: on" : "Finish sound: off"}
        </button>
        {on && <button type="button" onClick={() => { chime(true); void ask(); }} className="rounded py-1 pl-4 underline">
          {allowed === "default" ? "Allow pop-up messages" : "Play test sound"}</button>}
        {on && canNotify && allowed === "denied" && <span className="pl-4 font-normal">Pop-up messages are blocked in the browser</span>}
      </div>
      <div role="status" className="fixed right-4 top-4 z-50 flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2">
        {boxes.map((r) => (
          <div key={r.id} className={`card border-l-4 p-4 text-sm text-slate-800 shadow-lg ${r.status === "done" ? "border-l-emerald-500" : "border-l-red-500"}`}>
            <p className="font-semibold text-slate-900">{title(r)}</p>
            <p className="mt-0.5 text-slate-600">Run {r.id}{r.verdict && ` · ${resultText(r.verdict)}`}</p>
            <div className="mt-3 flex gap-2">
              <a href={`#/runs/${r.id}`} onClick={() => setBoxes((b) => b.filter((x) => x.id !== r.id))} className="btn btn-primary">Open report</a>
              <button type="button" onClick={() => setBoxes((b) => b.filter((x) => x.id !== r.id))} className="btn btn-ghost">Close</button>
            </div>
          </div>
        ))}
      </div>
    </>
  );
}
