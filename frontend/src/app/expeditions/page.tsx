"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useMemo, useState } from "react";
import { Search, X } from "lucide-react";
import { FleetMap } from "@/components/FleetMap";
import { DriverBars, RiskTrajectory } from "@/components/charts";
import { Button, Empty, PageHeader, Panel, RiskBadge, Stat } from "@/components/ui";
import { apiPost, usePoll, type IncidentSummary, type RiskLevel, type Shipment, type ShipmentDetail } from "@/lib/api";
import { dateTime, hours, money, num } from "@/lib/format";

const FILTERS: { id: "all" | RiskLevel; label: string }[] = [
  { id: "all", label: "Toutes" },
  { id: "critical", label: "Critiques" },
  { id: "elevated", label: "Sous surveillance" },
  { id: "normal", label: "Normales" },
];
const MINI_PADDING = { top: 24, bottom: 24, left: 24, right: 24 };

function Detail({ id, threshold, onClose }: { id: string; threshold: number; onClose: () => void }) {
  const { data: s, error } = usePoll<ShipmentDetail>(`/api/shipments/${id}`, 8000);
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const focus = useMemo(() => (s ? { route: s.route } : null), [s?.shipment_id]); // eslint-disable-line react-hooks/exhaustive-deps

  const mobilise = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const inc = await apiPost<IncidentSummary>("/api/incidents/trigger", { shipment_id: id });
      router.push(`/incidents/${inc.id}`);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  return (
    <aside
      className="fixed inset-y-0 right-0 z-30 flex w-full max-w-[560px] flex-col border-l border-rule bg-paper shadow-[-12px_0_40px_rgb(16_36_58/0.10)]"
      aria-label={`Détail de la cargaison ${id}`}
    >
      <div className="flex items-start justify-between gap-3 border-b border-rule bg-surface px-5 py-4">
        <div className="min-w-0">
          <div className="text-[12px] text-ink-3">{id}</div>
          <h2 className="truncate text-[18px] font-semibold">
            {s ? `${s.sku_name} pour ${s.plant_name}` : error ? "Cargaison introuvable" : "Chargement"}
          </h2>
          {s && (
            <p className="text-[12.5px] text-ink-2">
              {s.vessel_name}, {s.carrier}. De {s.origin_name} à {s.destination_name}.
            </p>
          )}
        </div>
        <button onClick={onClose} className="rounded-md p-1.5 text-ink-2 hover:bg-surface-2" aria-label="Fermer le détail">
          <X className="size-5" />
        </button>
      </div>

      {error && !s && (
        <Empty title="Cette cargaison n'est plus en mer">Elle a probablement été livrée. Les résultats réels alimentent l&apos;évaluation du modèle.</Empty>
      )}

      {s && (
        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4">
          <div className="relative h-[200px] overflow-hidden rounded-[10px] border border-rule">
            <FleetMap focus={focus} focusPadding={MINI_PADDING} />
          </div>

          <Panel>
            <div className="flex items-center justify-between">
              <RiskBadge level={s.risk_level} />
              <span className="text-[12px] text-ink-3">Modèle {s.model_version}, {dateTime(s.as_of)}</span>
            </div>
            <div className="mt-3 grid grid-cols-3 gap-4">
              <Stat label="Rupture SLA" value={`${Math.round(s.p_breach * 100)} %`} tone={s.risk_level === "critical" ? "crit" : s.risk_level === "elevated" ? "warn" : undefined} />
              <Stat label="Retard attendu" value={hours(s.expected_delay_h)} />
              <Stat label="Valeur à risque" value={money(s.value_at_risk, true)} />
            </div>
            <div className="mt-4 grid grid-cols-3 gap-4 border-t border-rule pt-3">
              <Stat label="Arrivée promise" value={<span className="text-[15px]">{dateTime(s.promised_arrival)}</span>} />
              <Stat label="Distance restante" value={<span className="text-[15px]">{num(s.remaining_nm)} nq</span>} sub={`${num(s.sog_kn, 1)} nœuds`} />
              <Stat
                label="Stock usine"
                value={<span className="text-[15px]">{hours(s.plant_coverage_h)}</span>}
                sub={stockSub(s)}
              />
            </div>
          </Panel>

          <Panel title="Trajectoire du risque">
            <RiskTrajectory history={s.history} threshold={threshold} />
          </Panel>

          <Panel title="Ce qui pousse la prédiction" aside="Rouge augmente le risque, vert le réduit">
            <DriverBars drivers={s.drivers} />
          </Panel>

          <Panel title="Équipe d'agents">
            {s.incident ? (
              <p className="text-[13px] text-ink-2">
                Un incident est déjà ouvert pour cette cargaison.{" "}
                <Link className="font-medium text-sounding-ink hover:underline" href={`/incidents/${s.incident}`}>
                  Voir l&apos;enquête
                </Link>
              </p>
            ) : (
              <div className="flex flex-wrap items-center justify-between gap-3">
                <p className="max-w-[320px] text-[13px] text-ink-2">
                  Les agents se mobilisent seuls au-delà de {Math.round(threshold * 100)} %. Vous pouvez aussi lancer l&apos;enquête maintenant.
                </p>
                <Button onClick={mobilise} disabled={busy}>
                  {busy ? "Mobilisation" : "Mobiliser les agents"}
                </Button>
              </div>
            )}
            {msg && (
              <p className="mt-2 text-[12.5px] text-crit-ink" role="alert">
                Impossible de lancer l&apos;enquête : {msg}
              </p>
            )}
          </Panel>
        </div>
      )}
    </aside>
  );
}

function Shipments() {
  const params = useSearchParams();
  const router = useRouter();
  const selected = params.get("id");
  const { data, error } = usePoll<Shipment[]>("/api/shipments", 6000);
  const { data: tenant } = usePoll<{ risk: { alert_threshold: number } }>("/api/tenant", 0);
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["id"]>("all");
  const [q, setQ] = useState("");
  const threshold = tenant?.risk.alert_threshold ?? 0.7;

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (data ?? []).filter(
      (s) =>
        (filter === "all" || s.risk_level === filter) &&
        (!needle ||
          [s.shipment_id, s.vessel_name, s.sku_name, s.plant_name, s.destination_name, s.carrier].some((v) => v.toLowerCase().includes(needle))),
    );
  }, [data, filter, q]);
  const counts = useMemo(() => {
    const c = { all: data?.length ?? 0, critical: 0, elevated: 0, normal: 0 };
    for (const s of data ?? []) c[s.risk_level]++;
    return c;
  }, [data]);

  const open = (id: string | null) => router.replace(id ? `/expeditions?id=${id}` : "/expeditions", { scroll: false });

  return (
    <div className="min-h-dvh">
      <PageHeader
        title="Cargaisons en mer"
        lead="Chaque cargaison est rescorée à chaque lot du pipeline : probabilité de dépasser le SLA de 24 h, retard attendu et coût pour la production si elle arrive en retard."
      />
      <div className="px-4 py-4 md:px-8">
        <div className="mb-3 flex flex-wrap items-center gap-3">
          <div role="tablist" aria-label="Filtrer par niveau de risque" className="flex rounded-lg border border-rule bg-surface p-0.5">
            {FILTERS.map((f) => (
              <button
                key={f.id}
                role="tab"
                aria-selected={filter === f.id}
                onClick={() => setFilter(f.id)}
                className={`rounded-md px-3 py-1.5 text-[12.5px] font-medium ${filter === f.id ? "bg-sounding-wash text-sounding-ink" : "text-ink-2 hover:text-ink"}`}
              >
                {f.label} <span className="readout text-ink-3">{counts[f.id]}</span>
              </button>
            ))}
          </div>
          <label className="relative ml-auto">
            <span className="sr-only">Rechercher une cargaison</span>
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-ink-3" aria-hidden />
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Navire, article, usine, port"
              className="w-[260px] rounded-lg border border-rule bg-surface py-1.5 pr-3 pl-8 text-[13px] placeholder:text-ink-3"
            />
          </label>
        </div>

        <div className="overflow-x-auto rounded-[10px] border border-rule bg-surface">
          <table className="w-full min-w-[920px] text-left text-[13px]">
            <thead className="border-b border-rule text-[12px] text-ink-3">
              <tr>
                <th className="px-4 py-2.5 font-medium">Cargaison</th>
                <th className="px-3 py-2.5 font-medium">Navire</th>
                <th className="px-3 py-2.5 font-medium">Port d&apos;arrivée</th>
                <th className="px-3 py-2.5 font-medium">Arrivée promise</th>
                <th className="px-3 py-2.5 text-right font-medium">Retard attendu</th>
                <th className="px-3 py-2.5 text-right font-medium">Valeur à risque</th>
                <th className="px-4 py-2.5 font-medium">Risque</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-rule">
              {rows.map((s) => (
                <tr
                  key={s.shipment_id}
                  onClick={() => open(s.shipment_id)}
                  className={`cursor-pointer hover:bg-surface-2 ${selected === s.shipment_id ? "bg-sounding-wash" : ""}`}
                >
                  <td className="px-4 py-2.5">
                    <button className="text-left" onClick={() => open(s.shipment_id)}>
                      <div className="font-medium text-ink">{s.sku_name}</div>
                      <div className="text-[12px] text-ink-3">
                        {s.shipment_id}, pour {s.plant_name}
                      </div>
                    </button>
                  </td>
                  <td className="px-3 py-2.5">
                    <div>{s.vessel_name}</div>
                    <div className="text-[12px] text-ink-3">{s.carrier}</div>
                  </td>
                  <td className="px-3 py-2.5">
                    <div>{s.destination_name}</div>
                    <div className="text-[12px] text-ink-3">{Math.round(s.progress * 100)} % du trajet</div>
                  </td>
                  <td className="readout px-3 py-2.5 text-ink-2">{dateTime(s.promised_arrival)}</td>
                  <td className={`readout px-3 py-2.5 text-right ${s.expected_delay_h > 24 ? "font-medium text-crit-ink" : ""}`}>{hours(s.expected_delay_h)}</td>
                  <td className="readout px-3 py-2.5 text-right">{money(s.value_at_risk, true)}</td>
                  <td className="px-4 py-2.5">
                    <RiskBadge level={s.risk_level} p={s.p_breach} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {data && !rows.length && <Empty title="Aucune cargaison ne correspond">Changez de filtre ou effacez la recherche.</Empty>}
          {!data && error && <Empty title="L'API ne répond pas">Lancez « tower api » puis rechargez la page. Détail : {error}</Empty>}
          {!data && !error && <Empty title="Chargement des cargaisons" />}
        </div>
      </div>
      {selected && (
        <>
          <div className="fixed inset-0 z-20 bg-ink/10" onClick={() => open(null)} aria-hidden />
          <Detail id={selected} threshold={threshold} onClose={() => open(null)} />
        </>
      )}
    </div>
  );
}

export default function Page() {
  return (
    <Suspense>
      <Shipments />
    </Suspense>
  );
}

function stockSub(s: Shipment): string {
  const structural = s.structural_stockout_h ?? 0;
  const ifLate = s.delay_stockout_if_late_h ?? s.stockout_h;
  if (structural > 0) return `Rupture même à l'heure : ${hours(structural)}`;
  if (ifLate > 0) return `${hours(ifLate)} d'arrêt si retard`;
  return "Pas de rupture prévue";
}
