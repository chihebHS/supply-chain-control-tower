"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import type { Driver } from "@/lib/api";
import { dateTime, hours, num, pct } from "@/lib/format";

/** Width of a container, tracked with ResizeObserver so SVG text never gets stretched. */
function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [w, setW] = useState(0);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setW(Math.floor(e.contentRect.width)));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w] as const;
}

function Tip({ x, y, w, children }: { x: number; y: number; w: number; children: ReactNode }) {
  const left = Math.min(Math.max(x + 12, 0), Math.max(0, w - 190));
  return (
    <div
      className="pointer-events-none absolute z-10 w-[180px] rounded-md border border-rule bg-surface px-2.5 py-1.5 text-[12px] shadow-[0_6px_20px_rgb(16_36_58/0.12)]"
      style={{ left, top: Math.max(0, y - 10) }}
    >
      {children}
    </div>
  );
}

const AXIS = "var(--ink-3)";
const GRID = "var(--rule)";

/** Breach probability over time with the alert threshold as a reference line. */
export function RiskTrajectory({
  history,
  threshold,
  height = 180,
}: {
  history: { as_of: string; p_breach: number; expected_delay_h: number }[];
  threshold: number;
  height?: number;
}) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const m = { l: 36, r: 10, t: 10, b: 22 };
  const iw = Math.max(0, w - m.l - m.r);
  const ih = height - m.t - m.b;
  const pts = history.map((h) => ({ t: new Date(h.as_of).getTime(), ...h }));
  if (pts.length < 2)
    return (
      <div ref={ref} className="grid h-[120px] place-items-center text-[12.5px] text-ink-3">
        Historique en cours de constitution.
      </div>
    );
  const t0 = pts[0].t;
  const t1 = pts[pts.length - 1].t;
  const x = (t: number) => m.l + ((t - t0) / Math.max(1, t1 - t0)) * iw;
  const y = (p: number) => m.t + (1 - p) * ih;
  const line = pts.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.p_breach).toFixed(1)}`).join("");
  const area = `${line}L${x(t1)},${y(0)}L${x(t0)},${y(0)}Z`;
  const h = hover != null ? pts[hover] : null;
  const onMove = (e: React.PointerEvent<SVGRectElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const t = t0 + ((e.clientX - r.left) / r.width) * (t1 - t0);
    let best = 0;
    for (let i = 1; i < pts.length; i++) if (Math.abs(pts[i].t - t) < Math.abs(pts[best].t - t)) best = i;
    setHover(best);
  };
  return (
    <div ref={ref} className="relative">
      {w > 0 && (
        <svg width={w} height={height} role="img" aria-label="Évolution de la probabilité de rupture SLA">
          {[0, 0.25, 0.5, 0.75, 1].map((v) => (
            <g key={v}>
              <line x1={m.l} x2={w - m.r} y1={y(v)} y2={y(v)} stroke={GRID} />
              <text x={m.l - 6} y={y(v) + 4} fontSize={11} textAnchor="end" fill={AXIS}>
                {v * 100}
              </text>
            </g>
          ))}
          <line x1={m.l} x2={w - m.r} y1={y(threshold)} y2={y(threshold)} stroke="var(--crit)" strokeDasharray="4 4" />
          <text x={w - m.r} y={y(threshold) - 5} fontSize={11} textAnchor="end" fill="var(--crit-ink)">
            Seuil d&apos;alerte {Math.round(threshold * 100)} %
          </text>
          <path d={area} fill="var(--sounding)" opacity={0.08} />
          <path d={line} fill="none" stroke="var(--sounding)" strokeWidth={2} strokeLinejoin="round" />
          <text x={m.l} y={height - 6} fontSize={11} fill={AXIS}>
            {dateTime(pts[0].as_of)}
          </text>
          <text x={w - m.r} y={height - 6} fontSize={11} fill={AXIS} textAnchor="end">
            {dateTime(pts[pts.length - 1].as_of)}
          </text>
          {h && (
            <g>
              <line x1={x(h.t)} x2={x(h.t)} y1={m.t} y2={m.t + ih} stroke="var(--ink-3)" strokeDasharray="2 3" />
              <circle cx={x(h.t)} cy={y(h.p_breach)} r={4.5} fill="var(--sounding)" stroke="var(--surface)" strokeWidth={2} />
            </g>
          )}
          <rect
            x={m.l}
            y={m.t}
            width={iw}
            height={ih}
            fill="transparent"
            onPointerMove={onMove}
            onPointerLeave={() => setHover(null)}
          />
        </svg>
      )}
      {h && (
        <Tip x={x(h.t)} y={y(h.p_breach)} w={w}>
          <div className="text-ink-3">{dateTime(h.as_of)}</div>
          <div className="font-medium text-ink">Rupture SLA {pct(h.p_breach)}</div>
          <div className="text-ink-2">Retard attendu {hours(h.expected_delay_h)}</div>
        </Tip>
      )}
    </div>
  );
}

/** Signed per-feature contributions (log-odds) for one prediction. */
export function DriverBars({ drivers }: { drivers: Driver[] }) {
  const max = Math.max(0.01, ...drivers.map((d) => Math.abs(d.contribution)));
  return (
    <ul className="grid gap-2">
      {drivers.map((d) => {
        const share = Math.abs(d.contribution) / max;
        const up = d.contribution > 0;
        return (
          <li key={d.feature} className="grid grid-cols-[minmax(0,1fr)_120px] items-center gap-3 text-[12.5px]">
            <div className="min-w-0">
              <div className="truncate text-ink">{d.label}</div>
              <div className="text-[11.5px] text-ink-3">valeur {num(d.value, 1)}</div>
            </div>
            <div className="relative h-3 rounded-sm bg-surface-2" title={`${up ? "+" : "−"}${num(Math.abs(d.contribution), 1)} (log-odds)`}>
              <span className="absolute inset-y-0 left-1/2 w-px bg-rule-strong" aria-hidden />
              <span
                className="absolute inset-y-0 rounded-sm"
                style={{
                  background: up ? "var(--crit)" : "var(--ok)",
                  width: `${share * 50}%`,
                  left: up ? "50%" : `${50 - share * 50}%`,
                }}
              />
              <span className="sr-only">{up ? "augmente" : "réduit"} le risque</span>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** Horizontal bars, one series: share of model gain per feature. */
export function ImportanceBars({ items }: { items: { feature: string; label: string; gain: number }[] }) {
  const max = Math.max(0.0001, ...items.map((i) => i.gain));
  return (
    <ul className="grid gap-1.5">
      {items.map((i) => (
        <li key={i.feature} className="group grid grid-cols-[minmax(0,1fr)_minmax(80px,40%)_44px] items-center gap-3 text-[12.5px]">
          <span className="truncate text-ink-2 group-hover:text-ink">{i.label}</span>
          <span className="h-2.5 rounded-r-[4px] bg-sounding" style={{ width: `${(i.gain / max) * 100}%` }} />
          <span className="readout text-right text-ink">{pct(i.gain, 1)}</span>
        </li>
      ))}
    </ul>
  );
}

/** Reliability diagram: predicted vs observed breach rate per probability bin. */
export function CalibrationChart({ bins, size = 260 }: { bins: { bin: number; predicted: number; observed: number; n: number }[]; size?: number }) {
  const [hover, setHover] = useState<number | null>(null);
  const m = 34;
  const s = size - m - 10;
  const x = (v: number) => m + v * s;
  const y = (v: number) => 10 + (1 - v) * s;
  const path = bins.map((b, i) => `${i ? "L" : "M"}${x(b.predicted)},${y(b.observed)}`).join("");
  const h = hover != null ? bins[hover] : null;
  return (
    <div className="relative" style={{ width: size }}>
      <svg width={size} height={size} role="img" aria-label="Diagramme de calibration du classifieur">
        {[0, 0.5, 1].map((v) => (
          <g key={v}>
            <line x1={x(0)} x2={x(1)} y1={y(v)} y2={y(v)} stroke={GRID} />
            <line x1={x(v)} x2={x(v)} y1={y(0)} y2={y(1)} stroke={GRID} />
            <text x={m - 6} y={y(v) + 4} fontSize={11} textAnchor="end" fill={AXIS}>
              {v * 100}
            </text>
            <text x={x(v)} y={size - 2} fontSize={11} textAnchor="middle" fill={AXIS}>
              {v * 100}
            </text>
          </g>
        ))}
        <line x1={x(0)} y1={y(0)} x2={x(1)} y2={y(1)} stroke="var(--ink-3)" strokeDasharray="4 4" />
        <path d={path} fill="none" stroke="var(--sounding)" strokeWidth={2} />
        {bins.map((b, i) => (
          <g key={b.bin} onPointerEnter={() => setHover(i)} onPointerLeave={() => setHover(null)}>
            <circle cx={x(b.predicted)} cy={y(b.observed)} r={12} fill="transparent" />
            <circle cx={x(b.predicted)} cy={y(b.observed)} r={hover === i ? 5.5 : 4} fill="var(--sounding)" stroke="var(--surface)" strokeWidth={2} />
          </g>
        ))}
      </svg>
      {h && (
        <Tip x={x(h.predicted)} y={y(h.observed)} w={size}>
          <div className="font-medium text-ink">Prédit {pct(h.predicted)}</div>
          <div className="text-ink-2">Observé {pct(h.observed)}</div>
          <div className="text-ink-3">{num(h.n)} cargaisons de test</div>
        </Tip>
      )}
    </div>
  );
}

/** Column chart of records per micro-batch, latest on the right. */
export function BatchColumns({
  runs,
  height = 120,
}: {
  runs: { batch_id: string; started_at: string; records: number; duration_ms: number; dead_letters: number }[];
  height?: number;
}) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const max = Math.max(1, ...runs.map((r) => r.records));
  const n = Math.max(1, runs.length);
  const gap = 2;
  const bw = Math.max(2, (w - gap * (n - 1)) / n);
  const h = hover != null ? runs[hover] : null;
  return (
    <div ref={ref} className="relative">
      {w > 0 && (
        <svg width={w} height={height} role="img" aria-label="Messages traités par lot">
          <line x1={0} x2={w} y1={height - 0.5} y2={height - 0.5} stroke="var(--rule-strong)" />
          {runs.map((r, i) => {
            const bh = Math.max(2, (r.records / max) * (height - 8));
            return (
              <g key={r.batch_id} onPointerEnter={() => setHover(i)} onPointerLeave={() => setHover(null)}>
                <rect x={i * (bw + gap)} y={0} width={bw} height={height} fill="transparent" />
                <rect
                  x={i * (bw + gap)}
                  y={height - bh}
                  width={bw}
                  height={bh}
                  rx={Math.min(4, bw / 2)}
                  fill={r.dead_letters ? "var(--warn)" : "var(--sounding)"}
                  opacity={hover == null || hover === i ? 1 : 0.55}
                />
              </g>
            );
          })}
        </svg>
      )}
      {h && hover != null && (
        <Tip x={hover * (bw + gap)} y={20} w={w}>
          <div className="text-ink-3">{dateTime(h.started_at)}</div>
          <div className="font-medium text-ink">{num(h.records)} messages</div>
          <div className="text-ink-2">
            {num(h.duration_ms)} ms, {num(h.dead_letters)} rejetés
          </div>
        </Tip>
      )}
    </div>
  );
}
