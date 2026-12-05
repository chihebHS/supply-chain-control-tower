"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { CloudLightning, Construction, Waves } from "lucide-react";
import { FleetMap } from "@/components/FleetMap";
import { RiskBadge } from "@/components/ui";
import { apiPost, usePoll, type Overview, type Shipment } from "@/lib/api";
import { dateTime, hours, money, num } from "@/lib/format";
import { useLive } from "@/lib/live";

const STORM_ZONES = [
  { id: "biscay", label: "Golfe de Gascogne", lat: 45.5, lon: -8.5 },
  { id: "north-sea", label: "Mer du Nord", lat: 53.5, lon: 4.0 },
  { id: "arabian", label: "Mer d'Arabie", lat: 12.5, lon: 60.0 },
  { id: "scs", label: "Mer de Chine méridionale", lat: 14.0, lon: 112.0 },
];
const STRIKE_PORTS = [
  { id: "NLRTM", label: "Rotterdam" },
  { id: "DEHAM", label: "Hambourg" },
  { id: "FRLEH", label: "Le Havre" },
  { id: "BEANR", label: "Anvers" },
  { id: "ITGOA", label: "Gênes" },
];

function Readout() {
  const { data } = usePoll<Overview>("/api/overview", 5000);
  const k = data?.kpis;
  const items = [
    { label: "Cargaisons en mer", value: num(k?.in_transit) },
    { label: "Valeur transportée", value: money(k?.cargo_value, true) },
    { label: "Critiques", value: num(k?.critical), tone: (k?.critical ?? 0) > 0 ? "text-crit-ink" : "" },
    { label: "Sous surveillance", value: num(k?.elevated), tone: (k?.elevated ?? 0) > 0 ? "text-warn-ink" : "" },
    { label: "Valeur à risque", value: money(k?.value_at_risk, true) },
    { label: "À valider", value: num(data?.incidents.awaiting_approval), tone: (data?.incidents.awaiting_approval ?? 0) > 0 ? "text-sounding-ink" : "" },
  ];
  return (
    <div className="pointer-events-auto rounded-[10px] border border-rule bg-surface/95 shadow-[0_8px_30px_rgb(16_36_58/0.10)] backdrop-blur">
      <dl className="grid grid-cols-3 divide-rule xl:flex xl:divide-x">
        {items.map((it) => (
          <div key={it.label} className="px-4 py-3">
            <dt className="text-[11.5px] whitespace-nowrap text-ink-3">{it.label}</dt>
            <dd className={`readout mt-1 text-[21px] leading-none font-semibold ${it.tone || "text-ink"}`}>{it.value}</dd>
          </div>
        ))}
      </dl>
      <div className="border-t border-rule px-4 py-1.5 text-[11.5px] text-ink-3">
        Situation au {dateTime(k?.as_of)}, horloge simulée ×60. Modèle {k?.model_version ?? "–"}, agents{" "}
        {data?.agents_mode === "llm" ? "LLM" : "en mode déterministe"}
      </div>
    </div>
  );
}

function Watchlist() {
  const { data } = usePoll<Shipment[]>("/api/shipments", 6000);
  const rows = (data ?? []).filter((s) => s.risk_level !== "normal").slice(0, 6);
  const top = rows.length ? rows : (data ?? []).slice(0, 3);
  return (
    <section className="rounded-[10px] border border-rule bg-surface">
      <div className="flex items-baseline justify-between border-b border-rule px-4 py-3">
        <h2 className="text-[14px] font-semibold">À traiter</h2>
        <Link href="/expeditions" className="text-[12px] text-sounding-ink hover:underline">
          Toutes les cargaisons
        </Link>
      </div>
      {!rows.length && data && <p className="px-4 pt-3 text-[12.5px] text-ink-2">Aucune cargaison à risque. Les plus exposées :</p>}
      <ul className="divide-y divide-rule">
        {top.map((s) => (
          <li key={s.shipment_id}>
            <Link href={`/expeditions?id=${s.shipment_id}`} className="flex items-center gap-3 px-4 py-2.5 hover:bg-surface-2">
              <div className="min-w-0 flex-1">
                <div className="truncate text-[13px] font-medium">
                  {s.sku_name} vers {s.plant_name.replace("Usine de ", "")}
                </div>
                <div className="truncate text-[12px] text-ink-3">
                  {s.vessel_name}, arrivée à {s.destination_name}, retard attendu {hours(s.expected_delay_h)}
                </div>
              </div>
              <RiskBadge level={s.risk_level} p={s.p_breach} />
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Feed() {
  const { feed } = useLive();
  const tone = { crit: "bg-crit", warn: "bg-warn", ok: "bg-ok", info: "bg-sounding" } as const;
  return (
    <section className="flex min-h-0 flex-1 flex-col rounded-[10px] border border-rule bg-surface">
      <h2 className="border-b border-rule px-4 py-3 text-[14px] font-semibold">Journal en direct</h2>
      {feed.length === 0 ? (
        <p className="px-4 py-4 text-[12.5px] text-ink-2">
          Les alertes, actualités GDELT, décisions des agents et messages rejetés par les contrats de données apparaîtront ici.
        </p>
      ) : (
        <ol className="min-h-0 flex-1 overflow-y-auto" aria-live="polite">
          {feed.map((f) => {
            const body = (
              <div className="flex gap-3 px-4 py-2.5">
                <span className={`mt-1.5 size-2 shrink-0 rounded-full ${tone[f.tone]}`} aria-hidden />
                <div className="min-w-0">
                  <div className="text-[12.5px] leading-snug font-medium">{f.title}</div>
                  {f.detail && <div className="truncate text-[12px] text-ink-3">{f.detail}</div>}
                </div>
                <time className="ml-auto shrink-0 text-[11px] text-ink-3">
                  {new Date(f.at).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}
                </time>
              </div>
            );
            return (
              <li key={f.id} className="border-b border-rule last:border-0">
                {f.href ? (
                  <Link href={f.href} className="block hover:bg-surface-2">
                    {body}
                  </Link>
                ) : (
                  body
                )}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

function ScenarioPanel() {
  const [zone, setZone] = useState(STORM_ZONES[1].id);
  const [port, setPort] = useState(STRIKE_PORTS[0].id);
  const [sent, setSent] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const send = async (body: Record<string, unknown>, label: string) => {
    setBusy(true);
    try {
      await apiPost("/api/scenarios", body);
      setSent(`${label} injecté. Effet visible au prochain lot du pipeline (≈ 10 s).`);
    } catch (e) {
      setSent(`Échec de l'envoi : ${e instanceof Error ? e.message : e}`);
    } finally {
      setBusy(false);
    }
  };
  const z = STORM_ZONES.find((s) => s.id === zone)!;
  const btn =
    "inline-flex items-center gap-1.5 rounded-lg border border-rule-strong bg-surface px-2.5 py-1.5 text-[12.5px] font-medium hover:bg-surface-2 disabled:opacity-50";
  const sel = "rounded-md border border-rule bg-surface-2 px-2 py-1.5 text-[12.5px]";
  return (
    <section className="pointer-events-auto rounded-[10px] border border-rule bg-surface/95 p-3 shadow-[0_8px_30px_rgb(16_36_58/0.10)] backdrop-blur">
      <h2 className="text-[13px] font-semibold">Simuler une perturbation</h2>
      <div className="mt-2 grid gap-2">
        <div className="flex items-center gap-2">
          <select aria-label="Port en grève" className={sel} value={port} onChange={(e) => setPort(e.target.value)}>
            {STRIKE_PORTS.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>
          <button className={btn} disabled={busy} onClick={() => send({ kind: "strike", port, severity: 3, duration_h: 96 }, "Grève")}>
            <Construction className="size-4 text-crit" aria-hidden /> Grève des dockers
          </button>
        </div>
        <div className="flex items-center gap-2">
          <select aria-label="Zone de tempête" className={sel} value={zone} onChange={(e) => setZone(e.target.value)}>
            {STORM_ZONES.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </select>
          <button
            className={btn}
            disabled={busy}
            onClick={() => send({ kind: "storm", lat: z.lat, lon: z.lon, severity: 3, radius_cells: 2, duration_h: 72 }, "Tempête")}
          >
            <CloudLightning className="size-4 text-sounding" aria-hidden /> Tempête
          </button>
        </div>
        <button
          className={btn}
          disabled={busy}
          onClick={() => send({ kind: "canal_closure", severity: 3, duration_h: 120 }, "Fermeture du canal de Suez")}
        >
          <Waves className="size-4 text-warn-ink" aria-hidden /> Fermer le canal de Suez
        </button>
      </div>
      {sent && (
        <p className="mt-2 max-w-[300px] text-[12px] text-ink-2" role="status">
          {sent}
        </p>
      )}
    </section>
  );
}

function Legend() {
  return (
    <div className="pointer-events-auto flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg border border-rule bg-surface/95 px-3 py-2 text-[11.5px] text-ink-2 backdrop-blur">
      {[
        ["var(--ok)", "Normal"],
        ["var(--warn)", "Sous surveillance"],
        ["var(--crit)", "Critique"],
      ].map(([c, l]) => (
        <span key={l} className="inline-flex items-center gap-1.5">
          <svg viewBox="0 0 10 10" className="size-3" aria-hidden>
            <path d="M5 0 L9 9 L5 7 L1 9 Z" fill={c} />
          </svg>
          {l}
        </span>
      ))}
      <span className="inline-flex items-center gap-1.5">
        <span className="h-2.5 w-14 rounded-sm" style={{ background: "linear-gradient(90deg,#eaf2f9,#b9d3ea,#6d9fcf,#2c5f99)" }} aria-hidden />
        Houle 0 → 7 m
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="size-2.5 rounded-full border border-ink bg-white" aria-hidden /> Usine / entrepôt
      </span>
    </div>
  );
}

export default function ControlTower() {
  const router = useRouter();
  return (
    <div className="flex flex-col md:h-dvh md:flex-row">
      <div className="relative h-[62vh] min-h-[420px] flex-1 md:h-auto">
        <FleetMap onSelectShipment={(id) => router.push(`/expeditions?id=${id}`)} />
        <div className="pointer-events-none absolute inset-x-3 top-3 flex md:inset-x-4 md:top-4">
          <Readout />
        </div>
        <div className="pointer-events-none absolute bottom-3 left-3 hidden flex-col items-start gap-2 md:flex md:bottom-4 md:left-4">
          <ScenarioPanel />
          <Legend />
        </div>
      </div>
      <aside className="flex w-full shrink-0 flex-col gap-3 border-l border-rule bg-paper p-3 md:h-dvh md:w-[380px]">
        <Watchlist />
        <Feed />
        <div className="md:hidden">
          <ScenarioPanel />
        </div>
      </aside>
    </div>
  );
}
