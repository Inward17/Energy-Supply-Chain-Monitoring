"use client"

import { useEffect, useState } from "react"
import { fetchChokepointMatrix, fetchLiveMetrics, fetchRiskEvents, type ChokepointRisk, type LiveMetrics } from "@/lib/api"
import { components, healthSummary } from "../m/data"
import { CHOKEPOINT_COORDS } from "../m/geo"
import { Brand } from "../m/logo"
import { ThemeToggle } from "../m/theme"
import { BANDS, bandFor, riskColor, riskText, utcTime } from "../m/ui"

const REPO = "https://github.com/Inward17/Energy-Supply-Chain-Monitoring"

// public/land.svg is an equirectangular crop: 100°W–130°E, 54°N–42°S.
const LON0 = -100, LON_SPAN = 230, LAT0 = 54, LAT_SPAN = 96
const left = (lon: number) => `${((lon - LON0) / LON_SPAN) * 100}%`
const top = (lat: number) => `${((LAT0 - lat) / LAT_SPAN) * 100}%`
const MERIDIANS = [-90, -60, -30, 0, 30, 60, 90, 120]

// Which side of its marker each label sits on, so neighbours never collide.
const LABEL_SIDE: Record<string, string> = {
  "Suez Canal": "right-full mr-2",
  "Strait of Gibraltar": "right-full mr-2",
  "Strait of Hormuz": "bottom-full left-1/2 mb-1.5 -translate-x-1/2",
  "Strait of Malacca": "bottom-full left-1/2 mb-1.5 -translate-x-1/2",
}

type Load = { state: "loading" | "ready" | "failed"; live: LiveMetrics | null; points: ChokepointRisk[]; degraded: boolean }

function useLive(): Load {
  const [d, set] = useState<Load>({ state: "loading", live: null, points: [], degraded: false })
  useEffect(() => {
    let on = true
    void Promise.allSettled([fetchLiveMetrics(), fetchChokepointMatrix(), fetchRiskEvents(1)]).then(([l, c, e]) => {
      if (!on) return
      set({
        state: l.status === "fulfilled" ? "ready" : "failed",
        live: l.status === "fulfilled" ? l.value : null,
        points: c.status === "fulfilled" ? c.value : [],
        degraded: l.status === "fulfilled" && healthSummary(l.value, false, e.status === "fulfilled" ? e.value : []).level !== "ok",
      })
    })
    return () => { on = false }
  }, [])
  return d
}

const Arrow = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true" className="shrink-0"><path d="M5 12h14M13 6l6 6-6 6" /></svg>
)

const primary = "inline-flex min-h-12 items-center justify-center gap-2 rounded-[10px] bg-accent px-5 text-[15px] font-bold text-[var(--x-06121f)] hover:bg-accent-hi"

/** The chokepoints at their true positions, over meridian lines. */
function ChokepointMap({ points }: { points: ChokepointRisk[] }) {
  const risk = new Map(points.map((p) => [p.name, p.risk_score]))
  const names = Object.keys(CHOKEPOINT_COORDS)
  const label = points.length
    ? `World map of oil chokepoints with current risk from 0 to 1: ${[...points].sort((a, b) => b.risk_score - a.risk_score).map((p) => `${p.name} ${p.risk_score.toFixed(2)}`).join(", ")}.`
    : `World map of oil chokepoints: ${names.join(", ")}.`
  const mask = (f: string) => ({ maskImage: `url(${f})`, WebkitMaskImage: `url(${f})`, maskSize: "100% 100%", WebkitMaskSize: "100% 100%" })
  return (
    <div role="img" aria-label={label} className="overflow-hidden">
      {/* Phones show the Suez-to-Malacca stretch; wider screens show it all. */}
      <div className="relative -ml-[91%] w-[200%] sm:ml-0 sm:w-full" style={{ aspectRatio: `${LON_SPAN} / ${LAT_SPAN}` }}>
        <div className="absolute inset-0 bg-[var(--x-1c2530)]" style={mask("/land.svg")} />
        <div className="absolute inset-0 bg-[var(--x-2b4a6b)]" style={mask("/land-india.svg")} />
        {MERIDIANS.map((m) => (
          <span key={m} className={`absolute inset-y-0 border-l ${m === 0 ? "border-edge" : "border-hair"}`} style={{ left: left(m) }}>
            <span className="absolute bottom-0 left-1.5 font-mono text-xs text-dim">{Math.abs(m)}°{m < 0 ? "W" : m > 0 ? "E" : ""}</span>
          </span>
        ))}
        <span className="absolute -translate-x-1/2 text-xs font-semibold text-accent-hi" style={{ left: left(79), top: top(23) }}>India</span>
        {names.map((n) => {
          const [lat, lon] = CHOKEPOINT_COORDS[n]
          const r = risk.get(n)
          const color = r == null ? "var(--x-7a8697)" : riskColor(r)
          const size = r == null ? 10 : 10 + r * 20
          return (
            <span key={n} className="absolute" style={{ left: left(lon), top: top(lat), width: size, height: size, transform: "translate(-50%,-50%)" }}>
              <span className="absolute inset-0 rounded-full border-2" style={{ borderColor: color, background: `color-mix(in srgb, ${color} 28%, var(--x-07090c))` }} />
              <span className={`absolute whitespace-nowrap text-xs font-medium text-head ${LABEL_SIDE[n] ?? "left-full ml-2"} ${LABEL_SIDE[n]?.startsWith("bottom") ? "" : "top-1/2 -translate-y-1/2"}`}>
                {n.replace("Strait of ", "").replace(" Canal", "").replace("Cape of Good Hope", "Cape")}
                {r != null && <span className="ml-1.5 font-mono" style={{ color: riskText(r) }}>{r.toFixed(2)}</span>}
              </span>
            </span>
          )
        })}
      </div>
    </div>
  )
}

function Reading({ d }: { d: Load }) {
  const { live, state } = d
  const band = live ? BANDS.find((b) => b.band === live.sdi_band) ?? bandFor(live.sdi_score) : null
  return (
    <a href="/dashboard/#overview" aria-live="polite" className="panel flex min-h-[208px] w-full flex-col gap-3 rounded-[18px] p-5 hover:border-edge lg:p-6">
      <span className="text-[13px] font-medium text-muted">Supply Disruption Index, now</span>
      {live && band ? (
        <>
          <span className="flex items-baseline gap-3">
            <span className="text-[64px] font-light leading-none tracking-[-0.04em] text-head">{live.sdi_score.toFixed(1)}</span>
            <span className="text-[15px] font-bold" style={{ color: band.text }}>{band.band[0] + band.band.slice(1).toLowerCase()}</span>
          </span>
          <span className="relative mt-1 flex h-2 gap-0.5" aria-hidden="true">
            {BANDS.map((b) => <span key={b.band} className="rounded-sm" style={{ flex: b.to - b.from, background: b.band === band.band ? b.on : b.dim }} />)}
            <span className="absolute -top-1 h-4 w-1 -translate-x-1/2 rounded-full bg-head" style={{ left: `${live.sdi_score}%` }} />
          </span>
          <span className="text-[13px] text-dim">0 is calm, 100 is critical. Calculated {utcTime(live.computed_at)}.</span>
          {d.degraded && <span className="text-[13px] font-medium text-warn">Some inputs are out of date, so this score may be off.</span>}
        </>
      ) : (
        <span className="text-[15px] leading-relaxed text-muted">
          {state === "loading" ? "Reading the latest score. The server may take up to a minute to wake." : "The live score is not available right now. Open the dashboard to retry."}
        </span>
      )}
    </a>
  )
}

const QUESTIONS = [
  ["How bad is it right now?", "One score from 0 to 100, with the event that is driving it.", "overview", "Overview"],
  ["Which passage is at risk, and why?", "Eight chokepoints ranked, each traced back to the reporting behind its score.", "risk", "Risk Intelligence"],
  ["Where else can the crude come from?", "Alternative grades and ports with landed cost and arrival time, and a flag when a route could not be verified.", "reroute", "Reroute Matrix"],
  ["How long would the reserve hold?", "Day-by-day drawdown of India’s strategic reserve, with and without demand cuts.", "spr", "SPR Optimizer"],
  ["What do I tell the people deciding?", "A scenario brief that joins the reroute and reserve numbers on one page.", "war", "War Room"],
] as const

const INPUTS = [
  { key: "geo", name: "News risk", weight: 50, what: "Energy news, scored by an AI model for severity and place", source: "GDELT and news APIs · checked hourly" },
  { key: "vessel", name: "Tanker transits", weight: 25, what: "Tankers passing each chokepoint, against their 2025 average", source: "IMF PortWatch · about 3 days behind" },
  { key: "brent", name: "Brent price", weight: 10, what: "How far crude sits from its 30-day average", source: "Daily market close" },
  { key: "freight", name: "Tanker freight", weight: 15, what: "Stress in tanker shipping, from a freight-linked fund", source: "Daily market close" },
]

const LIMITS = [
  ["Severity is an AI reading of the news.", "High scores are capped until enough independent sources report the event."],
  ["Reserve figures assume full storage.", "Real fill levels are usually lower, so treat survival days as an upper bound."],
  ["Sanctioned suppliers are labelled, not screened.", "A country list is no substitute for compliance checks."],
]

export function Landing() {
  const d = useLive()
  const comp = d.live ? components(d.live) : []
  return (
    <div className="min-h-screen bg-ground text-fg">
      <a href="#main" className="skip">Skip to content</a>
      <header className="sticky top-0 z-50 border-b border-hair bg-ground">
        <div className="mx-auto flex h-[72px] max-w-[1240px] items-center justify-between gap-3 px-4 lg:px-8">
          <a href="/" aria-label="MERIDIAN home" className="rounded-lg"><Brand /></a>
          <nav aria-label="Site" className="flex items-center gap-1.5">
            <a href="#score" className="hidden min-h-11 items-center px-3 text-sm text-muted hover:text-head md:flex">How it scores</a>
            <a href="#limits" className="hidden min-h-11 items-center px-3 text-sm text-muted hover:text-head md:flex">Limits</a>
            <a href={REPO} className="hidden min-h-11 items-center px-3 text-sm text-muted hover:text-head md:flex">GitHub</a>
            <ThemeToggle className="h-11 w-11" />
            <a href="/dashboard/" className="hidden min-h-11 items-center rounded-[10px] bg-accent px-4 text-sm font-bold text-[var(--x-06121f)] hover:bg-accent-hi sm:flex">Open dashboard</a>
          </nav>
        </div>
      </header>

      <main id="main" tabIndex={-1} className="outline-none">
        <section className="mx-auto grid max-w-[1240px] items-end gap-8 px-4 pb-8 pt-10 lg:grid-cols-[minmax(0,1fr)_360px] lg:gap-12 lg:px-8 lg:pb-10 lg:pt-16">
          <div className="flex flex-col gap-5">
            <h1 className="text-[38px] font-bold leading-[1.04] tracking-[-0.025em] text-head [font-stretch:112%] sm:text-[44px] xl:text-[50px]">
              <span className="sm:block">Seven days of oil in reserve.</span>{" "}
              <span className="sm:block">Eight chokepoints to watch.</span>
            </h1>
            <p className="max-w-[60ch] text-base leading-relaxed text-muted lg:text-lg">
              Even when full, India’s strategic reserve covers about a week of demand. MERIDIAN watches the sea passages that crude depends on, scores the risk of disruption, and works out what could replace a blocked supply.
            </p>
            <div className="flex flex-wrap gap-3">
              <a href="/dashboard/" className={primary}>Open dashboard <Arrow /></a>
              <a href="#score" className="inline-flex min-h-12 items-center rounded-[10px] border border-edge px-5 text-[15px] font-semibold text-head hover:bg-panel">See how it scores</a>
            </div>
          </div>
          <Reading d={d} />
        </section>

        <div className="border-y border-hair bg-well">
          <div className="mx-auto max-w-[1440px]"><ChokepointMap points={d.points} /></div>
        </div>

        <section aria-labelledby="ask-h" className="mx-auto grid max-w-[1240px] gap-8 px-4 py-16 lg:grid-cols-[300px_minmax(0,1fr)] lg:gap-16 lg:px-8 lg:py-24">
          <h2 id="ask-h" className="text-balance text-[28px] font-bold leading-tight tracking-[-0.015em] text-head [font-stretch:108%] lg:text-[34px]">Five questions it answers</h2>
          <ul className="flex flex-col border-t border-line">
            {QUESTIONS.map(([q, a, hash, page]) => (
              <li key={hash} className="border-b border-line">
                <a href={`/dashboard/#${hash}`} className="group grid gap-x-8 gap-y-1.5 py-5 sm:grid-cols-[minmax(0,1fr)_170px] sm:items-center">
                  <span className="flex flex-col gap-1.5">
                    <span className="text-lg font-semibold text-head">{q}</span>
                    <span className="max-w-[62ch] text-[15px] leading-relaxed text-muted">{a}</span>
                  </span>
                  <span className="flex items-center gap-2 text-sm font-semibold text-accent-hi group-hover:underline sm:justify-end">{page} <Arrow /></span>
                </a>
              </li>
            ))}
          </ul>
        </section>

        <section id="score" aria-labelledby="score-h" className="scroll-mt-[72px] border-y border-hair bg-panel">
          <div className="mx-auto flex max-w-[1240px] flex-col gap-8 px-4 py-16 lg:px-8 lg:py-24">
            <div className="flex flex-col gap-3">
              <h2 id="score-h" className="text-[28px] font-bold leading-tight tracking-[-0.015em] text-head [font-stretch:108%] lg:text-[34px]">Four signals, one score</h2>
              <p className="max-w-[62ch] text-base leading-relaxed text-muted">
                Each signal can add only so many points.{comp.length > 0 && " The filled part shows what it is adding right now."} A signal with no current data is shown as missing, never as zero risk.
              </p>
            </div>
            {/* Column width is the signal's weight, so the row reads as the score itself. */}
            <ul className="grid gap-6 lg:grid-cols-[50fr_25fr_10fr_15fr] lg:gap-2">
              {INPUTS.map((s) => {
                const c = comp.find((x) => x.key === s.key)
                return (
                  <li key={s.key} className="flex min-w-0 flex-col gap-3">
                    <span className={`block h-10 overflow-hidden rounded-md ${c?.missing ? "hatch" : "bg-track"}`} style={{ maxWidth: "100%" }} aria-hidden="true">
                      {c && !c.missing && <span className="block h-full bg-accent" style={{ width: `${Math.min(1, c.frac) * 100}%` }} />}
                    </span>
                    <span className="flex flex-col gap-1">
                      <span className="text-[15px] font-semibold text-head">{s.name}</span>
                      <span className="text-[13px] text-muted">
                        {c?.missing ? "no current data" : c ? <><span className="font-mono text-head">{c.pts.toFixed(1)}</span> of {Math.round(c.max)}</> : `up to ${s.weight} points`}
                      </span>
                    </span>
                  </li>
                )
              })}
            </ul>
            <dl className="grid gap-x-10 gap-y-5 border-t border-line pt-8 sm:grid-cols-2">
              {INPUTS.map((s) => (
                <div key={s.key} className="flex flex-col gap-1">
                  <dt className="text-[15px] font-semibold text-head">{s.name}</dt>
                  <dd className="text-[15px] leading-relaxed text-muted">{s.what}.</dd>
                  <dd className="text-[13px] text-dim">{s.source}</dd>
                </div>
              ))}
            </dl>
          </div>
        </section>

        <section id="limits" aria-labelledby="limits-h" className="mx-auto grid max-w-[1240px] scroll-mt-[72px] gap-8 px-4 py-16 lg:grid-cols-[300px_minmax(0,1fr)] lg:gap-16 lg:px-8 lg:py-24">
          <h2 id="limits-h" className="text-balance text-[28px] font-bold leading-tight tracking-[-0.015em] text-head [font-stretch:108%] lg:text-[34px]">What it can’t tell you</h2>
          <div className="flex flex-col gap-8">
            <ul className="flex flex-col gap-5">
              {LIMITS.map(([t, x]) => (
                <li key={t} className="max-w-[62ch] text-base leading-relaxed text-muted"><strong className="font-semibold text-head">{t}</strong> {x}</li>
              ))}
            </ul>
            <a href="/dashboard/" className={`${primary} self-start`}>Open dashboard <Arrow /></a>
          </div>
        </section>
      </main>

      <footer className="border-t border-hair">
        <div className="mx-auto flex max-w-[1240px] flex-wrap items-center justify-between gap-x-8 gap-y-2 px-4 py-6 text-[13px] text-dim lg:px-8">
          <span>Data: GDELT, IMF PortWatch, Yahoo Finance. MIT licence.</span>
          <span className="flex gap-6">
            <a href={REPO} className="inline-flex min-h-11 items-center hover:text-head">Source code</a>
            <a href={`${REPO}/blob/main/docs/algorithms.md`} className="inline-flex min-h-11 items-center hover:text-head">Method in full</a>
          </span>
        </div>
      </footer>
    </div>
  )
}
