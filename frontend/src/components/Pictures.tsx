import { useEffect, useState } from "react";
import Lightbox, { type Slide } from "yet-another-react-lightbox";
import Captions from "yet-another-react-lightbox/plugins/captions";
import "yet-another-react-lightbox/styles.css";
import "yet-another-react-lightbox/plugins/captions.css";

type Shown = { slides: Slide[]; index: number };

/** One popup for the whole dashboard. A click on a button with `data-picture` opens it, together with the other
 *  pictures inside the same `data-pictures` box (for example Dev and Live). */
export default function Pictures() {
  const [shown, setShown] = useState<Shown | null>(null);
  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      const at = (e.target as Element).closest?.<HTMLElement>("[data-picture]");
      if (!at) return;
      const group = [...(at.closest("[data-pictures]") ?? at.parentElement!).querySelectorAll<HTMLElement>("[data-picture]")];
      setShown({ index: Math.max(0, group.indexOf(at)), slides: group.map((x) => ({ src: x.dataset.picture!, alt: x.dataset.title, title: x.dataset.title })) });
    };
    document.addEventListener("click", onClick);
    return () => document.removeEventListener("click", onClick);
  }, []);
  const one = (shown?.slides.length ?? 0) < 2;
  return (
    <Lightbox open={shown !== null} close={() => setShown(null)} slides={shown?.slides ?? []} index={shown?.index ?? 0} plugins={[Captions]}
      styles={{ button: { background: "rgba(15, 23, 42, 0.85)", borderRadius: 8, filter: "none", margin: 4 } }}
      carousel={{ finite: true, padding: "8px" }} controller={{ closeOnBackdropClick: true }}
      render={{
        ...(one ? { buttonPrev: () => null, buttonNext: () => null } : {}),
        // a picture of a whole page is very long: show it in readable width and let the reader scroll
        slide: ({ slide }) => <LongPage slide={slide} />,
      }} />
  );
}

function LongPage({ slide }: { slide: Slide }) {
  const [size, setSize] = useState<{ w: number; h: number } | null>(null);
  const [wide, setWide] = useState(false);
  const src = "src" in slide ? slide.src : "";
  const stop = (e: React.SyntheticEvent) => e.stopPropagation();
  return (
    <div className="h-full w-full overflow-auto pt-12" style={{ touchAction: "pan-x pan-y" }} onWheel={stop} onPointerDown={stop} onPointerMove={stop}>
      <img src={src} alt={("alt" in slide && slide.alt) || "Screenshot"} onLoad={(e) => setSize({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })}
        onClick={() => setWide(!wide)} title={wide ? "Click to make it smaller" : "Click to make it larger"}
        className={`mx-auto block ${wide ? "max-w-none cursor-zoom-out" : "max-w-full cursor-zoom-in"}`} style={wide && size ? { width: size.w * 1.5 } : undefined} />
    </div>
  );
}
