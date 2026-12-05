"use client";

import Link from "next/link";
import { use, useEffect, useRef, useState } from "react";
import gsap from "gsap";
import { useGSAP } from "@gsap/react";
import { Check, FileText, Landmark, Route, ScanSearch, UserCheck } from "lucide-react";
import { Button, Empty, Panel, RiskBadge, Stat, StatusPill } from "@/components/ui";
import { apiPost, usePoll, type Incident, type TraceStep } from "@/lib/api";
import { dateTime, hours, money, num, timeOnly } from "@/lib/format";
import { useLive } from "@/lib/live";

gsap.registerPlugin(useGSAP);

const AGENTS: { id: TraceStep["agent"] | "human"; name: string; role: string; Icon: typeof Check }[] = [
  { id: "investigator", name: "Enquêteur", role: "Cause du retard : météo, actualités GDELT, historique du port", Icon: ScanSearch },
  { id: "impact", name: "Impact stock et finance", role: "Couverture usine, arrêt de ligne, pénalités client", Icon: Landmark },
  { id: "strategist", name: "Stratège logistique", role: "Transfert camion, fret aérien, ou ne rien faire", Icon: Route },
  { id: "executive", name: "Direction et conformité", role: "Rapport, ordre de transfert ERP, notification", Icon: FileText },
  { id: "human", name: "Validation humaine", role: "Un responsable approuve ou rejette le plan", Icon: UserCheck },
];

type LaneState = "idle" | "active" | "done" | "waiting" | "skipped";

function laneStates(inc: Incident): LaneState[] {
  const byAgent = (a: string) => inc.trace.filter((t) => t.agent === a);
  const states: LaneState[] = AGENTS.slice(0, 4).map(({ id }) => {
    const steps = byAgent(id);
    if (!steps.length) return "idle";
    if (steps.some((s) => s.status === "waiting")) return "done";
    return steps.some((s) => s.status === "done") ? "done" : "active";
  });
  // No human step when the plan needs no approval: nothing sent, or within the spending limit.
  const closedWithout = !inc.decision && ["monitoring", "executed"].includes(inc.status);
  const human: LaneState = inc.decision ? "done" : inc.status === "awaiting_approval" ? "waiting" : closedWithout ? "skipped" : "idle";
  return [...states, human];
}

function Timeline({ inc }: { inc: Incident }) {
  const root = useRef<HTMLOListElement>(null);
  const seen = useRef(0);
  const states = laneStates(inc);
  const reached = states.reduce((n, s, i) => (s !== "idle" && s !== "skipped" ? i : n), 0);
  const progress = reached / (AGENTS.length - 1);

  useGSAP(
    () => {
      const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const d = reduce ? 0 : 1;
      const steps = gsap.utils.toArray<HTMLElement>("[data-step]", root.current);
      const fresh = steps.slice(seen.current);
      const first = seen.current === 0;
      seen.current = steps.length;
      const tl = gsap.timeline({ defaults: { ease: "power2.out" } });
      tl.to("[data-rail]", { scaleY: progress, duration: 0.9 * d, ease: "power3.inOut" }, 0);
      if (first) {
        tl.from("[data-node]", { scale: 0.6, autoAlpha: 0, duration: 0.35 * d, stagger: 0.12 * d }, 0);
      }
      if (fresh.length) {
        tl.from(fresh, { autoAlpha: 0, y: 8, duration: 0.4 * d, stagger: (first ? 0.05 : 0.12) * d }, first ? 0.2 : 0);
      }
      tl.to("[data-node-state='active'] [data-ring], [data-node-state='waiting'] [data-ring]", {
        scale: 1.7,
        autoAlpha: 0,
        duration: 1.4,
        repeat: reduce ? 0 : -1,
        ease: "power1.out",
      }, 0);
    },
    { scope: root, dependencies: [inc.trace.length, inc.status, progress] },
  );

  return (
    <ol ref={root} className="relative" aria-label="Déroulé de l'équipe d'agents">
      <span className="absolute top-4 bottom-4 left-[19px] w-0.5 rounded bg-rule" aria-hidden />
      <span data-rail className="absolute top-4 bottom-4 left-[19px] w-0.5 origin-top scale-y-0 rounded bg-sounding" aria-hidden />
      {AGENTS.map(({ id, name, role, Icon }, i) => {
        const st = states[i];
        const steps = id === "human" ? [] : inc.trace.filter((t) => t.agent === id);
        const node =
          st === "done"
            ? "bg-sounding text-white border-sounding"
            : st === "active"
              ? "bg-surface text-sounding-ink border-sounding"
              : st === "waiting"
                ? "bg-warn-wash text-warn-ink border-warn"
                : "bg-surface text-ink-3 border-rule-strong";
        return (
          <li key={id} className="relative grid grid-cols-[40px_minmax(0,1fr)] gap-3 pb-6 last:pb-0">
            <div data-node data-node-state={st} className="relative z-10 grid size-10 place-items-center">
              {(st === "active" || st === "waiting") && (
                <span data-ring className={`absolute inset-0 rounded-full ${st === "waiting" ? "bg-warn/30" : "bg-sounding/25"}`} aria-hidden />
              )}
              <span className={`relative grid size-10 place-items-center rounded-full border-2 ${node}`}>
                {st === "done" ? <Check className="size-[18px]" aria-hidden /> : <Icon className="size-[18px]" aria-hidden />}
              </span>
            </div>
            <div className="min-w-0 pt-1">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <h3 className="text-[14px] font-semibold">{name}</h3>
                <span className="text-[12px] text-ink-3">
                  {st === "active"
                    ? "travaille"
                    : st === "waiting"
                      ? "attend votre décision"
                      : st === "done"
                        ? "terminé"
                        : st === "skipped"
                          ? inc.status === "executed"
                            ? "non requise, coût sous le seuil de validation"
                            : "non requise, aucun ordre à envoyer"
                          : "en attente"}
                </span>
              </div>
              <p className="text-[12.5px] text-ink-3">{role}</p>
              {steps.length > 0 && (
                <ul className="mt-2 space-y-1">
                  {steps.map((s, k) => (
                    <li key={`${s.at}-${k}`} data-step className="flex gap-2 text-[12.5px]">
                      <time className="readout w-[62px] shrink-0 text-ink-3">{timeOnly(s.at)}</time>
                      {s.status === "tool" ? (
                        <code className="min-w-0 truncate rounded bg-surface-2 px-1.5 text-[12px] text-ink-2" title={s.message}>
                          {s.message}
                        </code>
                      ) : (
                        <span className={`min-w-0 ${s.status === "fallback" ? "text-warn-ink" : s.status === "error" ? "text-crit-ink" : "text-ink"}`}>
                          {s.message}
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              )}
              {id === "human" && inc.decision && (
                <p data-step className="mt-2 text-[12.5px] text-ink">
                  {inc.decision.decision === "approve" ? "Approuvé" : "Rejeté"} par {inc.decision.approver} le {dateTime(inc.decision.at)}
                  {inc.decision.comment ? `. « ${inc.decision.comment} »` : ""}
                </p>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function DecisionForm({ inc, onDone }: { inc: Incident; onDone: () => void }) {
  const [approver, setApprover] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState<null | "approve" | "reject">(null);
  const [err, setErr] = useState<string | null>(null);
  const opt = inc.report?.recommended_option;

  const send = async (decision: "approve" | "reject") => {
    if (approver.trim().length < 2) {
      setErr("Indiquez votre nom : il est inscrit dans la piste d'audit.");
      return;
    }
    setBusy(decision);
    setErr(null);
    try {
      await apiPost(`/api/incidents/${inc.id}/decision`, { decision, approver: approver.trim(), comment: comment.trim() || null });
      onDone();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="rounded-[10px] border border-warn/60 bg-surface p-4 shadow-[0_0_0_4px_var(--warn-wash)]" aria-labelledby="decide">
      <h2 id="decide" className="text-[15px] font-semibold">
        Votre décision
      </h2>
      {opt && (
        <p className="mt-1 text-[13px] text-ink-2">
          Option {opt.id} : {opt.label}. Coût {money(opt.cost)}, au-dessus du seuil d&apos;approbation de {money(inc.report?.approval_threshold)}.
        </p>
      )}
      <div className="mt-3 grid gap-2">
        <label className="grid gap-1 text-[12.5px] text-ink-2">
          Votre nom
          <input
            value={approver}
            onChange={(e) => setApprover(e.target.value)}
            autoComplete="name"
            className="rounded-lg border border-rule-strong bg-surface px-3 py-2 text-[13.5px] text-ink"
          />
        </label>
        <label className="grid gap-1 text-[12.5px] text-ink-2">
          Commentaire (facultatif)
          <textarea
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            rows={2}
            className="resize-none rounded-lg border border-rule-strong bg-surface px-3 py-2 text-[13.5px] text-ink"
          />
        </label>
      </div>
      {err && (
        <p className="mt-2 text-[12.5px] text-crit-ink" role="alert">
          {err}
        </p>
      )}
      <div className="mt-3 flex gap-2">
        <Button onClick={() => send("approve")} disabled={!!busy}>
          {busy === "approve" ? "Envoi" : "Approuver et envoyer l'ordre"}
        </Button>
        <Button variant="danger" onClick={() => send("reject")} disabled={!!busy}>
          Rejeter
        </Button>
      </div>
    </section>
  );
}

export default function IncidentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { data: inc, error, reload } = usePoll<Incident>(`/api/incidents/${id}`, 10000);
  const { subscribe } = useLive();
  useEffect(
    () =>
      subscribe((ev, d) => {
        const target = (d as { incident_id?: string; id?: string })?.incident_id ?? (d as { id?: string })?.id;
        if ((ev === "incident_step" || ev === "incident") && target === id) void reload();
      }),
    [subscribe, reload, id],
  );

  if (!inc)
    return (
      <div className="p-8">
        {error ? <Empty title="Incident introuvable">{error}</Empty> : <Empty title="Chargement de l'incident" />}
      </div>
    );

  const r = inc.report;
  const imp = inc.impact;
  const order = r?.transfer_order;

  return (
    <div className="min-h-dvh">
      <header className="border-b border-rule bg-surface px-4 pt-5 pb-5 md:px-8">
        <Link href="/incidents" className="text-[12.5px] text-sounding-ink hover:underline">
          Tous les incidents
        </Link>
        <div className="mt-2 flex flex-wrap items-start justify-between gap-3">
          <div className="max-w-3xl">
            <h1 className="text-[24px] leading-tight font-semibold tracking-[-0.01em]" style={{ fontStretch: "108%" }}>
              {r?.title ?? `Enquête sur la cargaison ${inc.shipment_id}`}
            </h1>
            <p className="mt-1 text-[13px] text-ink-2">
              Déclenché le {dateTime(inc.created_at)} par {TRIGGER_LABEL[inc.trigger] ?? "le modèle"}, risque{" "}
              {Math.round(inc.alert.p_breach * 100)} %. Agents {inc.mode === "llm" ? "LLM (Groq)" : "en mode déterministe"}.{" "}
              <Link href={`/expeditions?id=${inc.shipment_id}`} className="text-sounding-ink hover:underline">
                Voir la cargaison
              </Link>
            </p>
          </div>
          <StatusPill status={inc.status} />
        </div>
      </header>

      <div className="grid grid-cols-1 gap-4 px-4 py-5 md:px-8 xl:grid-cols-[minmax(0,1fr)_400px]">
        <div className="min-w-0 space-y-4">
          {r && (
            <Panel title="Synthèse pour la direction">
              <p className="text-[14px] leading-relaxed text-ink">{r.executive_summary}</p>
              {r.next_steps.length > 0 && (
                <ol className="mt-3 list-decimal space-y-1 pl-5 text-[13px] text-ink-2">
                  {r.next_steps.map((s) => (
                    <li key={s}>{s}</li>
                  ))}
                </ol>
              )}
            </Panel>
          )}

          {inc.investigation && (
            <Panel title="Causes identifiées" aside={`Confiance ${Math.round(inc.investigation.confidence * 100)} %`}>
              <p className="text-[13.5px] text-ink">{inc.investigation.summary}</p>
              <ul className="mt-3 divide-y divide-rule border-t border-rule">
                {inc.investigation.causes.map((c) => (
                  <li key={c.factor} className="grid gap-1 py-2 text-[13px] sm:grid-cols-[180px_minmax(0,1fr)_80px] sm:gap-3">
                    <span className="font-medium">{c.factor}</span>
                    <span className="text-ink-2">{c.evidence}</span>
                    <span className="text-ink-3 sm:text-right">{c.weight}</span>
                  </li>
                ))}
              </ul>
              {!!inc.investigation.ungrounded?.length && (
                <p className="mt-2 text-[12px] text-warn-ink">
                  Chiffres non retrouvés dans les données d&apos;outils : {inc.investigation.ungrounded.join(", ")}. À vérifier.
                </p>
              )}
            </Panel>
          )}

          {imp && (
            <Panel title="Impact stock et financier" aside={imp.criticality}>
              <ImpactSplit imp={imp} />
              <p className="mt-3 text-[13px] text-ink-2">{imp.narrative}</p>
            </Panel>
          )}

          {inc.plan && (
            <Panel title="Options de contournement" pad={false}>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[760px] text-left text-[13px]">
                  <thead className="border-b border-rule text-[12px] text-ink-3">
                    <tr>
                      <th className="px-4 py-2 font-medium">Option</th>
                      <th className="px-3 py-2 text-right font-medium">Quantité</th>
                      <th className="px-3 py-2 text-right font-medium">Coût</th>
                      <th className="px-3 py-2 text-right font-medium">Délai</th>
                      <th className="px-3 py-2 text-right font-medium">Arrêt résiduel</th>
                      <th className="px-3 py-2 text-right font-medium">À lancer avant</th>
                      <th className="px-4 py-2 text-right font-medium">Bénéfice net</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-rule">
                    {inc.plan.options.map((o) => {
                      const rec = o.id === inc.plan!.recommended;
                      return (
                        <tr key={o.id} className={rec ? "bg-sounding-wash" : ""}>
                          <td className="px-4 py-2.5">
                            <div className="font-medium">
                              {o.id}. {o.label}
                            </div>
                            {rec && <div className="text-[12px] text-sounding-ink">Recommandée</div>}
                          </td>
                          <td className="readout px-3 py-2.5 text-right">{num(o.quantity)}</td>
                          <td className="readout px-3 py-2.5 text-right">{money(o.cost)}</td>
                          <td className="readout px-3 py-2.5 text-right">{o.mode === "none" ? "–" : hours(o.lead_time_h)}</td>
                          <td className="readout px-3 py-2.5 text-right">{hours(o.residual_stockout_h)}</td>
                          <td className="px-3 py-2.5 text-right whitespace-nowrap text-ink-2">
                            {o.decide_by ? dateTime(o.decide_by) : "–"}
                          </td>
                          <td className={`readout px-4 py-2.5 text-right font-medium ${o.net_benefit > 0 ? "text-ok" : "text-ink-2"}`}>
                            {money(o.net_benefit, true)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="border-t border-rule px-4 py-3 text-[13px] text-ink-2">{inc.plan.rationale}</p>
            </Panel>
          )}
        </div>

        <div className="min-w-0 space-y-4 xl:sticky xl:top-4 xl:self-start">
          {inc.status === "awaiting_approval" && <DecisionForm inc={inc} onDone={reload} />}
          <Panel title="Équipe d'agents">
            <Timeline inc={inc} />
          </Panel>
          {inc.risk && (
            <Panel title="Signal du modèle">
              <div className="flex items-center justify-between text-[13px]">
                <span>
                  {inc.risk.vessel}, arrivée {inc.risk.destination_name}
                </span>
                <RiskBadge level={inc.risk.p_breach >= 0.7 ? "critical" : inc.risk.p_breach >= 0.4 ? "elevated" : "normal"} p={inc.risk.p_breach} />
              </div>
              <p className="mt-1 text-[12.5px] text-ink-3">Retard attendu {hours(inc.risk.expected_delay_h)}</p>
            </Panel>
          )}
          {order && (
            <Panel title="Ordre de transfert ERP" aside={order.order_id}>
              <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-[13px]">
                <dt className="text-ink-3">Article</dt>
                <dd>{order.sku}</dd>
                <dt className="text-ink-3">Quantité</dt>
                <dd className="readout">{num(order.quantity)}</dd>
                <dt className="text-ink-3">De</dt>
                <dd>{order.from_site}</dd>
                <dt className="text-ink-3">Vers</dt>
                <dd>{order.to_site}</dd>
                <dt className="text-ink-3">Mode</dt>
                <dd>{order.mode === "air" ? "Fret aérien" : "Camion"}</dd>
                <dt className="text-ink-3">Coût</dt>
                <dd className="readout">{money(order.cost)}</dd>
                <dt className="text-ink-3">Arrivée</dt>
                <dd className="readout">{dateTime(order.eta)}</dd>
              </dl>
              <p className="mt-3 text-[12.5px] text-ink-2">
                {inc.status === "executed"
                  ? "Ordre transmis à l'ERP. Le stock de l'usine sera réapprovisionné à l'arrivée."
                  : inc.status === "rejected"
                    ? "Ordre annulé : rien n'a été envoyé à l'ERP."
                    : "Brouillon : il ne part qu'après validation."}
              </p>
            </Panel>
          )}
          {inc.error && (
            <Panel title="Erreur">
              <p className="text-[13px] text-crit-ink">{inc.error}</p>
            </Panel>
          )}
        </div>
      </div>
    </div>
  );
}

type Impact = NonNullable<Incident["impact"]>;

/** Splits the stoppage into what the delay causes and what would happen even on time. */
function ImpactSplit({ imp }: { imp: Impact }) {
  const e = imp.expected;
  // Incidents created before the split only carry the total.
  const delayH = e.delay_stockout_h ?? e.stockout_h;
  const delayCost = e.delay_exposure ?? e.exposure;
  const structH = e.structural_stockout_h ?? 0;
  const structCost = e.structural_exposure ?? 0;
  return (
    <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
      <Stat label="Couverture usine" value={hours(e.coverage_h)} sub={`${money(imp.line_stop_cost_per_hour)} par heure d'arrêt`} />
      <Stat
        label="Arrêt causé par le retard"
        value={hours(delayH)}
        tone={delayH > 0 ? "crit" : "ok"}
        sub={delayH > 0 ? money(delayCost, true) : "Aucun coût dû au retard"}
      />
      <Stat
        label="Rupture structurelle"
        value={hours(structH)}
        tone={structH > 0 ? "warn" : "ok"}
        sub={structH > 0 ? `${money(structCost, true)}, même à l'heure` : "Stock suffisant si à l'heure"}
      />
      <Stat label="Arrêt total prévu" value={hours(e.stockout_h)} sub={money(e.exposure, true)} />
    </div>
  );
}

const TRIGGER_LABEL: Record<string, string> = {
  model: "le modèle",
  manual: "un opérateur",
  manuel: "un opérateur",
  follow_up: "une relance automatique, la date limite d'un plan différé approchant",
};
