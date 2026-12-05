"use client";

import { BatchColumns } from "@/components/charts";
import { Empty, PageHeader, Panel, Stat } from "@/components/ui";
import { usePoll, type PipelineRun } from "@/lib/api";
import { dateTime, num, timeOnly } from "@/lib/format";

interface PipelineInfo {
  runs: PipelineRun[];
  tables: { layer: "bronze" | "silver" | "gold"; table: string; version: number | null; operation: string | null; updated_at: string | null }[];
  dead_letters: { topic: string; error: string; payload: string; received_at: string }[];
  dead_letter_total: number;
  bus_messages_per_s: number;
  contracts: string[];
}

const SOURCES = [
  { name: "AISStream", what: "Positions AIS des navires", topic: "ais.positions" },
  { name: "Open-Meteo Marine", what: "Houle et vent par hexagone H3", topic: "weather.observations" },
  { name: "GDELT", what: "Grèves, fermetures, tensions portuaires", topic: "geo.events" },
  { name: "ERP (CDC Debezium)", what: "Commandes, stocks, transferts", topic: "erp.cdc" },
];

const LAYERS = {
  bronze: { name: "Bronze", what: "Messages bruts, partitionnés par jour d'ingestion" },
  silver: { name: "Silver", what: "Nettoyé, dédoublonné, CDC fusionné (MERGE), indexé H3" },
  gold: { name: "Gold", what: "Features, scores, couverture de stock, résultats réels" },
} as const;

export default function DataPage() {
  const { data, error } = usePoll<PipelineInfo>("/api/pipeline", 5000);
  const runs = data?.runs ?? [];
  const last = runs[runs.length - 1];
  const avgMs = runs.length ? runs.reduce((a, r) => a + r.duration_ms, 0) / runs.length : null;

  return (
    <div className="min-h-dvh">
      <PageHeader
        title="Plateforme de données"
        lead="Quatre sources publient sur le bus Kafka. Chaque message est validé par un contrat Pydantic ; ce qui échoue part dans la file des rejets au lieu de polluer le lac. Un micro-lot toutes les 10 secondes fait monter les données de Bronze à Gold en Delta Lake."
      />
      {!data && error && (
        <div className="p-8">
          <Empty title="L'API ne répond pas">{error}</Empty>
        </div>
      )}
      {data && (
        <div className="space-y-4 px-4 py-5 md:px-8">
          <div className="grid grid-cols-2 gap-6 sm:grid-cols-4">
            <Stat label="Débit du bus" value={`${num(data.bus_messages_per_s, 1)} msg/s`} />
            <Stat label="Dernier lot" value={last ? `${num(last.duration_ms)} ms` : "–"} sub={last ? `${num(last.records)} messages à ${timeOnly(last.started_at)}` : undefined} />
            <Stat label="Durée moyenne d'un lot" value={avgMs != null ? `${num(avgMs)} ms` : "–"} sub={`sur ${runs.length} lots`} />
            <Stat label="Messages rejetés" value={num(data.dead_letter_total)} tone={data.dead_letter_total ? "warn" : undefined} sub="contrats non respectés" />
          </div>

          <Panel title="Chemin d'une donnée">
            <div className="grid gap-4 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,0.9fr)_minmax(0,2fr)]">
              <div>
                <h3 className="mb-2 text-[12.5px] font-medium text-ink-3">Sources</h3>
                <ul className="grid gap-2">
                  {SOURCES.map((s) => (
                    <li key={s.topic} className="rounded-lg border border-rule px-3 py-2">
                      <div className="text-[13px] font-medium">{s.name}</div>
                      <div className="text-[12px] text-ink-3">{s.what}</div>
                    </li>
                  ))}
                </ul>
              </div>
              <div>
                <h3 className="mb-2 text-[12.5px] font-medium text-ink-3">Bus et contrats</h3>
                <ul className="grid gap-2">
                  {SOURCES.map((s) => (
                    <li key={s.topic} className="flex h-[52px] items-center rounded-lg bg-sounding-wash px-3">
                      <code className="text-[12.5px] text-sounding-ink">{s.topic}</code>
                    </li>
                  ))}
                </ul>
                <p className="mt-2 text-[12px] text-ink-3">
                  Rejets sur <code>dlq</code> : {num(data.dead_letter_total)}
                </p>
              </div>
              <div className="grid gap-3 sm:grid-cols-3">
                {(Object.keys(LAYERS) as (keyof typeof LAYERS)[]).map((layer) => {
                  const tables = data.tables.filter((t) => t.layer === layer);
                  return (
                    <div key={layer} className="flex flex-col rounded-lg border border-rule">
                      <div className="border-b border-rule px-3 py-2">
                        <div className="text-[13px] font-semibold">{LAYERS[layer].name}</div>
                        <div className="text-[12px] text-ink-3">{LAYERS[layer].what}</div>
                      </div>
                      <ul className="divide-y divide-rule">
                        {tables.map((t) => (
                          <li key={t.table} className="px-3 py-1.5">
                            <div className="truncate text-[12.5px] font-medium" title={t.table}>
                              {t.table}
                            </div>
                            <div className="text-[11.5px] text-ink-3">
                              version {num(t.version)}, {t.operation?.toLowerCase() ?? "–"}
                            </div>
                          </li>
                        ))}
                        {!tables.length && <li className="px-3 py-2 text-[12px] text-ink-3">Pas encore de table.</li>}
                      </ul>
                    </div>
                  );
                })}
              </div>
            </div>
          </Panel>

          <div className="grid gap-4 lg:grid-cols-2">
            <Panel title="Messages par lot" aside="60 derniers lots, ambre si des rejets">
              {runs.length ? <BatchColumns runs={runs} /> : <Empty title="Aucun lot pour l'instant">Lancez « tower pipeline ».</Empty>}
            </Panel>
            <Panel title="Dernier lot en détail">
              {last ? (
                <dl className="grid grid-cols-3 gap-4">
                  <Stat label="Positions" value={num(last.positions)} />
                  <Stat label="Météo" value={num(last.weather)} />
                  <Stat label="Événements" value={num(last.events)} />
                  <Stat label="Changements ERP" value={num(last.cdc)} />
                  <Stat label="Cargaisons scorées" value={num(last.scored)} />
                  <Stat label="Critiques" value={num(last.critical)} tone={last.critical ? "crit" : undefined} />
                </dl>
              ) : (
                <Empty title="Aucun lot" />
              )}
            </Panel>
          </div>

          <Panel title="Messages rejetés par les contrats" pad={false} aside={`${num(data.dead_letter_total)} au total`}>
            {data.dead_letters.length ? (
              <div className="overflow-x-auto">
              <table className="w-full min-w-[520px] text-left text-[13px]">
                <thead className="border-b border-rule text-[12px] text-ink-3">
                  <tr>
                    <th className="px-4 py-2 font-medium">Reçu le</th>
                    <th className="px-3 py-2 font-medium">Topic</th>
                    <th className="px-4 py-2 font-medium">Raison</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-rule">
                  {data.dead_letters.map((d, i) => (
                    <tr key={`${d.received_at}-${i}`}>
                      <td className="readout px-4 py-2 whitespace-nowrap text-ink-2">{dateTime(d.received_at)}</td>
                      <td className="px-3 py-2">
                        <code className="text-[12.5px]">{d.topic}</code>
                      </td>
                      <td className="max-w-[560px] truncate px-4 py-2 text-ink-2" title={d.payload}>
                        {d.error}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            ) : (
              <Empty title="Aucun message rejeté">Tout ce qui est arrivé sur le bus respectait son contrat.</Empty>
            )}
          </Panel>
        </div>
      )}
    </div>
  );
}
