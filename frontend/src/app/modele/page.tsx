"use client";

import { useState } from "react";
import { AlertTriangle, CheckCircle2 } from "lucide-react";
import { CalibrationChart, ImportanceBars } from "@/components/charts";
import { Button, Empty, PageHeader, Panel, Stat } from "@/components/ui";
import { apiPost, usePoll } from "@/lib/api";
import { dateTime, hours, num, pct } from "@/lib/format";

interface ModelInfo {
  version: string;
  metrics: Record<string, number>;
  importance: { feature: string; label: string; gain: number }[];
  calibration: { bin: number; predicted: number; observed: number; n: number }[];
  threshold: number;
  mlflow_url: string | null;
  outcomes: {
    shipment_id: string;
    destination: string;
    delay_h: number;
    breached: boolean;
    last_p_breach: number | null;
    arrived_at: string;
  }[];
}

interface Drift {
  status: "ok" | "none" | "skipped";
  reason?: string;
  generated_at?: string;
  window_hours?: number;
  rows_current?: number;
  rows_reference?: number;
  drift_share?: number;
  dataset_drift?: boolean;
  drifted_features?: string[];
  feature_scores?: Record<string, number>;
  live_performance?: { n: number; observed_breach_rate?: number; mean_predicted?: number; delay_mae_h?: number; roc_auc?: number; brier?: number };
  recommendation?: string;
}

export default function ModelPage() {
  const { data: m, error } = usePoll<ModelInfo>("/api/model", 30000);
  const { data: drift, reload } = usePoll<Drift>("/api/model/drift", 30000);
  const [running, setRunning] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const labels = Object.fromEntries((m?.importance ?? []).map((i) => [i.feature, i.label]));

  const runDrift = async () => {
    setRunning(true);
    setMsg(null);
    try {
      const r = await apiPost<Drift>("/api/model/drift/run", {});
      if (r.status === "skipped") setMsg(`Analyse non lancée : ${r.reason}`);
      await reload();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setRunning(false);
    }
  };

  const k = m?.metrics ?? {};
  const scores = Object.entries(drift?.feature_scores ?? {}).sort((a, b) => b[1] - a[1]);
  const maxScore = Math.max(0.01, ...scores.map(([, v]) => v));

  return (
    <div className="min-h-dvh">
      <PageHeader
        title="Modèle de rupture SLA"
        lead="Un classifieur XGBoost estime la probabilité qu'une cargaison dépasse 24 h de retard ; un régresseur estime le retard en heures. Chaque nouvelle version n'est promue dans MLflow que si elle bat la championne en PR-AUC sur le même jeu de test."
        actions={
          <>
            {m?.mlflow_url && (
              <a href={m.mlflow_url} target="_blank" rel="noreferrer" className="text-[13px] font-medium text-sounding-ink hover:underline">
                Ouvrir MLflow
              </a>
            )}
            <Button onClick={runDrift} disabled={running}>
              {running ? "Analyse en cours" : "Analyser la dérive"}
            </Button>
          </>
        }
      />

      {!m && error && (
        <div className="p-8">
          <Empty title="L'API ne répond pas">{error}</Empty>
        </div>
      )}

      {m && (
        <div className="space-y-4 px-4 py-5 md:px-8">
          <Panel title={`Version en production : ${m.version}`} aside="Jeu de test tenu à l'écart">
            <div className="grid grid-cols-2 gap-6 sm:grid-cols-3 lg:grid-cols-6">
              <Stat label="ROC-AUC" value={num(k.roc_auc, 3)} />
              <Stat label="PR-AUC" value={num(k.pr_auc, 3)} sub={k.champion_pr_auc_same_test ? `ancienne ${num(k.champion_pr_auc_same_test, 3)}` : undefined} />
              <Stat label={`Précision à ${Math.round(m.threshold * 100)} %`} value={pct(k.precision_at_threshold)} sub="alertes justifiées" />
              <Stat label={`Rappel à ${Math.round(m.threshold * 100)} %`} value={pct(k.recall_at_threshold)} sub="ruptures détectées" />
              <Stat label="Brier" value={num(k.brier, 3)} sub="plus bas, mieux calibré" />
              <Stat label="Erreur sur le retard" value={hours(k.delay_mae_h)} sub="erreur absolue moyenne" />
            </div>
            <p className="mt-4 max-w-3xl border-t border-rule pt-3 text-[12.5px] text-ink-2">
              Le seuil d&apos;alerte privilégie la précision : chaque alerte mobilise l&apos;équipe d&apos;agents, donc une fausse alerte coûte plus
              qu&apos;une rupture détectée un lot plus tard, quand le risque monte encore.
            </p>
          </Panel>

          <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_340px]">
            <Panel title="Ce que le modèle regarde" aside="Part du gain total">
              <ImportanceBars items={m.importance} />
            </Panel>
            <Panel title="Calibration" aside="Survolez un point">
              {m.calibration.length ? (
                <>
                  <CalibrationChart bins={m.calibration} size={300} />
                  <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[12px] text-ink-2">
                    <span className="inline-flex items-center gap-1.5">
                      <span className="h-0.5 w-4 bg-sounding" aria-hidden /> Taux observé par tranche
                    </span>
                    <span className="inline-flex items-center gap-1.5">
                      <span className="w-4 border-t border-dashed border-ink-3" aria-hidden /> Calibration parfaite
                    </span>
                  </div>
                  <p className="mt-1 text-[12px] text-ink-3">Axe horizontal : probabilité prédite. Axe vertical : taux réel de rupture.</p>
                </>
              ) : (
                <Empty title="Pas encore de calibration">Entraînez un modèle avec « tower train ».</Empty>
              )}
            </Panel>
          </div>

          <Panel
            title="Dérive des données"
            aside={drift?.generated_at ? `Dernière analyse le ${dateTime(drift.generated_at)}, Evidently` : "Evidently"}
          >
            {drift?.status === "ok" ? (
              <div className="grid gap-6 lg:grid-cols-[320px_minmax(0,1fr)]">
                <div>
                  <div className={`flex items-start gap-2 rounded-lg px-3 py-2.5 ${drift.dataset_drift ? "bg-warn-wash" : "bg-ok-wash"}`}>
                    {drift.dataset_drift ? (
                      <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warn-ink" aria-hidden />
                    ) : (
                      <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden />
                    )}
                    <p className={`text-[13px] ${drift.dataset_drift ? "text-warn-ink" : "text-ok"}`}>{drift.recommendation}</p>
                  </div>
                  <div className="mt-4 grid grid-cols-2 gap-4">
                    <Stat label="Variables en dérive" value={pct(drift.drift_share)} sub={`${drift.drifted_features?.length ?? 0} sur ${scores.length}`} />
                    <Stat label="Lignes comparées" value={num(drift.rows_current)} sub={`dernières ${num(drift.window_hours)} h contre l'entraînement`} />
                  </div>
                  <div className="mt-4 border-t border-rule pt-3">
                    <h3 className="text-[13px] font-medium">Performance réelle</h3>
                    {drift.live_performance && drift.live_performance.n > 0 ? (
                      <div className="mt-2 grid grid-cols-2 gap-4">
                        <Stat label="Arrivées évaluées" value={num(drift.live_performance.n)} />
                        <Stat label="ROC-AUC réel" value={drift.live_performance.roc_auc != null ? num(drift.live_performance.roc_auc, 3) : "–"} />
                        <Stat label="Taux de rupture observé" value={pct(drift.live_performance.observed_breach_rate)} />
                        <Stat label="Prédit en moyenne" value={pct(drift.live_performance.mean_predicted)} />
                      </div>
                    ) : (
                      <p className="mt-1 text-[12.5px] text-ink-2">
                        Aucune cargaison arrivée depuis le démarrage. Les résultats réels s&apos;affichent dès les premières arrivées.
                      </p>
                    )}
                  </div>
                  <a href="/api/model/drift/report" target="_blank" rel="noreferrer" className="mt-4 inline-block text-[13px] font-medium text-sounding-ink hover:underline">
                    Ouvrir le rapport Evidently complet
                  </a>
                </div>
                <div>
                  <h3 className="mb-2 text-[13px] font-medium">Distance entre production et entraînement, par variable</h3>
                  <ul className="grid gap-1.5">
                    {scores.map(([f, v]) => {
                      const drifted = drift.drifted_features?.includes(f);
                      return (
                        <li key={f} className="grid grid-cols-[minmax(0,1fr)_minmax(80px,45%)_52px] items-center gap-3 text-[12.5px]">
                          <span className="truncate text-ink-2">
                            {labels[f] ?? f}
                            {drifted && <span className="sr-only"> (en dérive)</span>}
                          </span>
                          <span className="h-2.5 rounded-r-[4px]" style={{ width: `${(v / maxScore) * 100}%`, background: drifted ? "var(--warn)" : "var(--rule-strong)" }} />
                          <span className="readout text-right text-ink">{num(v, 2)}</span>
                        </li>
                      );
                    })}
                  </ul>
                  <p className="mt-2 text-[12px] text-ink-3">Ambre : dérive détectée par le test statistique d&apos;Evidently. Gris : distribution stable.</p>
                </div>
              </div>
            ) : (
              <Empty title="Aucune analyse de dérive pour l'instant">
                {drift?.reason ?? "Lancez une analyse : elle compare les variables vues en production avec celles de l'entraînement."}
              </Empty>
            )}
            {msg && (
              <p className="mt-2 text-[12.5px] text-crit-ink" role="alert">
                {msg}
              </p>
            )}
          </Panel>

          {m.outcomes.length > 0 && (
            <Panel title="Dernières arrivées" pad={false}>
              <table className="w-full text-left text-[13px]">
                <thead className="border-b border-rule text-[12px] text-ink-3">
                  <tr>
                    <th className="px-4 py-2 font-medium">Cargaison</th>
                    <th className="px-3 py-2 font-medium">Arrivée</th>
                    <th className="px-3 py-2 text-right font-medium">Retard réel</th>
                    <th className="px-3 py-2 text-right font-medium">Dernière prédiction</th>
                    <th className="px-4 py-2 font-medium">SLA</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-rule">
                  {m.outcomes
                    .slice()
                    .reverse()
                    .map((o) => (
                      <tr key={o.shipment_id}>
                        <td className="px-4 py-2">{o.shipment_id}</td>
                        <td className="readout px-3 py-2 text-ink-2">{dateTime(o.arrived_at)}</td>
                        <td className="readout px-3 py-2 text-right">{hours(o.delay_h)}</td>
                        <td className="readout px-3 py-2 text-right">{pct(o.last_p_breach)}</td>
                        <td className={`px-4 py-2 ${o.breached ? "text-crit-ink" : "text-ok"}`}>{o.breached ? "Dépassé" : "Tenu"}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </Panel>
          )}
        </div>
      )}
    </div>
  );
}
