import { useState } from "react";

/** Dev vs Live screenshot viewer: drag-slider, side-by-side, or pixel-difference overlay. */
export default function CompareSlider({ dev, live, diff }: { dev: string; live: string; diff?: string }) {
  const both = Boolean(dev && live);
  const [view, setView] = useState<"slider" | "side" | "diff">(both ? "slider" : "side");
  const [pos, setPos] = useState(50);

  const tabs = [
    ...(both ? [{ key: "slider" as const, label: "Slider" }] : []),
    { key: "side" as const, label: both ? "Side by side" : "Screenshot" },
    ...(diff ? [{ key: "diff" as const, label: "Differences" }] : []),
  ];

  return (
    <div>
      <div className="mb-2 flex gap-1 text-xs">
        {tabs.map((t) => (
          <button key={t.key} onClick={() => setView(t.key)} aria-pressed={view === t.key}
            className={`rounded-md px-2.5 py-1 font-medium ${view === t.key ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200"}`}>{t.label}</button>
        ))}
      </div>
      <div className="max-h-[70vh] overflow-auto rounded-lg border border-slate-200 bg-slate-100">
        {view === "slider" && both && (
          <div className="relative select-none">
            <img src={live} alt="Live screenshot" className="block w-full" loading="lazy" />
            <div className="absolute inset-0 overflow-hidden" style={{ clipPath: `inset(0 ${100 - pos}% 0 0)` }}>
              <img src={dev} alt="Dev screenshot" className="block w-full" loading="lazy" />
            </div>
            <div className="pointer-events-none absolute inset-y-0 w-0.5 bg-indigo-600" style={{ left: `${pos}%` }} />
            <span className="absolute left-2 top-2 rounded bg-indigo-600 px-1.5 py-0.5 text-[11px] font-semibold text-white">DEV</span>
            <span className="absolute right-2 top-2 rounded bg-slate-800 px-1.5 py-0.5 text-[11px] font-semibold text-white">LIVE</span>
            <input type="range" min={0} max={100} value={pos} onChange={(e) => setPos(Number(e.target.value))}
              aria-label="Drag to compare Dev (left) and Live (right)"
              className="absolute inset-0 z-10 h-full w-full cursor-ew-resize opacity-0" />
          </div>
        )}
        {view === "side" && (
          <div data-pictures className={`grid gap-2 p-2 ${both ? "grid-cols-2" : "grid-cols-1"}`}>
            {dev && <figure><figcaption className="mb-1 text-[11px] font-semibold text-indigo-700">DEV</figcaption><button type="button" data-picture={dev} data-title="Dev" title="Click to see the picture larger" className="block w-full cursor-zoom-in"><img src={dev} alt="Dev screenshot" className="w-full rounded border border-slate-200" loading="lazy" /></button></figure>}
            {live && <figure><figcaption className="mb-1 text-[11px] font-semibold text-slate-700">LIVE</figcaption><button type="button" data-picture={live} data-title="Live" title="Click to see the picture larger" className="block w-full cursor-zoom-in"><img src={live} alt="Live screenshot" className="w-full rounded border border-slate-200" loading="lazy" /></button></figure>}
          </div>
        )}
        {view === "diff" && diff && <button type="button" data-picture={diff} data-title="Differences in red" title="Click to see the picture larger" className="block w-full cursor-zoom-in"><img src={diff} alt="Pixel differences highlighted in red" className="block w-full" loading="lazy" /></button>}
      </div>
      {view === "slider" && <p className="mt-1 text-[11px] text-slate-500">Drag across the image: left of the line is Dev, right is Live. To see a picture larger, choose “Side by side” and click it.</p>}
    </div>
  );
}
