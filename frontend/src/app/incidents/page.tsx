"use client";

import Link from "next/link";
import { useEffect } from "react";
import { Empty, PageHeader, Stat, StatusPill } from "@/components/ui";
import { usePoll, type IncidentSummary } from "@/lib/api";
import { dateTime, pct } from "@/lib/format";
import { useLive } from "@/lib/live";

export default function Incidents() {
  const { data, error, reload } = usePoll<IncidentSummary[]>("/api/incidents", 8000);
  const { subscribe } = useLive();
  useEffect(() => subscribe((ev) => ev === "incident" && void reload()), [subscribe, reload]);

  const items = data ?? [];
  const waiting = items.filter((i) => i.status === "awaiting_approval");
  const rest = items.filter((i) => i.status !== "awaiting_approval");

  return (
    <div className="min-h-dvh">
      <PageHeader
        title="Incidents"
        lead="Quand le modèle dépasse le seuil d'alerte, quatre agents enquêtent, chiffrent l'impact, proposent un plan et rédigent l'ordre ERP. Rien ne part sans votre validation au-delà du seuil de dépense."
      />
      <div className="space-y-6 px-4 py-5 md:px-8">
        <div className="grid max-w-3xl grid-cols-2 gap-6 sm:grid-cols-4">
          <Stat label="À valider" value={waiting.length} tone={waiting.length ? "warn" : undefined} />
          <Stat label="En cours" value={items.filter((i) => i.status === "investigating").length} />
          <Stat label="Ordres exécutés" value={items.filter((i) => i.status === "executed").length} tone="ok" />
          <Stat label="Total" value={items.length} />
        </div>

        {waiting.length > 0 && (
          <section aria-labelledby="waiting">
            <h2 id="waiting" className="mb-2 text-[14px] font-semibold">
              En attente de votre décision
            </h2>
            <ul className="grid grid-cols-1 gap-2 lg:grid-cols-2">
              {waiting.map((i) => (
                <li key={i.id} className="min-w-0">
                  <Link
                    href={`/incidents/${i.id}`}
                    className="block rounded-[10px] border border-warn/50 bg-surface px-4 py-3 shadow-[0_0_0_3px_var(--warn-wash)] hover:border-warn"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <div className="truncate text-[14px] font-medium">{i.title ?? `Incident ${i.shipment_id}`}</div>
                        <div className="text-[12px] text-ink-3">
                          {i.shipment_id}, ouvert le {dateTime(i.created_at)}
                        </div>
                      </div>
                      <StatusPill status={i.status} />
                    </div>
                  </Link>
                </li>
              ))}
            </ul>
          </section>
        )}

        <section className="overflow-x-auto rounded-[10px] border border-rule bg-surface">
          <table className="w-full min-w-[760px] text-left text-[13px]">
            <thead className="border-b border-rule text-[12px] text-ink-3">
              <tr>
                <th className="px-4 py-2.5 font-medium">Incident</th>
                <th className="px-3 py-2.5 font-medium">Cargaison</th>
                <th className="px-3 py-2.5 font-medium">Criticité</th>
                <th className="px-3 py-2.5 text-right font-medium">Risque au déclenchement</th>
                <th className="px-3 py-2.5 font-medium">Ouvert le</th>
                <th className="px-4 py-2.5 font-medium">Statut</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-rule">
              {rest.map((i) => (
                <tr key={i.id} className="hover:bg-surface-2">
                  <td className="px-4 py-2.5">
                    <Link href={`/incidents/${i.id}`} className="font-medium text-ink hover:text-sounding-ink hover:underline">
                      {i.title ?? (i.status === "failed" ? "Enquête interrompue" : "Enquête en cours")}
                    </Link>
                    <div className="text-[12px] text-ink-3">Agents {i.mode === "llm" ? "LLM" : "déterministes"}</div>
                  </td>
                  <td className="px-3 py-2.5">
                    <Link href={`/expeditions?id=${i.shipment_id}`} className="hover:underline">
                      {i.shipment_id}
                    </Link>
                  </td>
                  <td className="px-3 py-2.5 text-ink-2">{i.criticality ?? "–"}</td>
                  <td className="readout px-3 py-2.5 text-right">{pct(i.p_breach)}</td>
                  <td className="readout px-3 py-2.5 text-ink-2">{dateTime(i.created_at)}</td>
                  <td className="px-4 py-2.5">
                    <StatusPill status={i.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {data && !items.length && (
            <Empty title="Aucun incident pour l'instant">
              Les agents se mobilisent dès qu&apos;une cargaison passe le seuil d&apos;alerte. Injectez une grève ou une tempête depuis la carte, ou lancez
              l&apos;enquête depuis le détail d&apos;une cargaison.
            </Empty>
          )}
          {!data && error && <Empty title="L'API ne répond pas">Détail : {error}</Empty>}
        </section>
      </div>
    </div>
  );
}
