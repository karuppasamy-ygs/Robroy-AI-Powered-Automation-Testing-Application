/** Round brand icons, made from the sites' own favicons (public/logos/<site key>.png). */
export default function SiteLogo({ site, small = false }: { site: string; small?: boolean }) {
  return <img src={`/logos/${site}.png`} alt="" onError={(e) => { e.currentTarget.style.visibility = "hidden"; }}
    className={`shrink-0 rounded-full border border-slate-200 bg-white object-cover ${small ? "h-8 w-8" : "h-11 w-11"}`} />;
}
