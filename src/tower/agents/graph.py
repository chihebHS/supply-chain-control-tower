"""The agent team as a LangGraph state machine.

    investigator -> impact -> strategist -> executive -> [human approval] -> execute

* Each agent uses its own tools (``tower.agents.tools``) and returns a Pydantic-validated
  structured output. With an LLM key the agents decide which tools to call and write the
  analysis; without one (or if the LLM fails) the same tools run in a fixed order and the
  text is templated: the incident still completes, flagged ``deterministic``.
* Figures are always taken from tool results; LLM narratives are checked for numbers that
  appear in no tool output.
* The graph pauses on ``interrupt()`` until a human approves or rejects the plan; the state
  is checkpointed (SQLite), so a restart of the API does not lose a pending approval.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from tower.agents import tools as T
from tower.agents.llm import chat_model, run_agent
from tower.agents.schemas import (
    ExecutiveBrief,
    ImpactAssessment,
    IncidentState,
    Investigation,
    MitigationChoice,
    TraceStep,
)
from tower.config import Settings
from tower.features import FEATURE_LABELS_FR
from tower.geo import ports

log = logging.getLogger(__name__)

# incident_id -> callback publishing a live trace step (set by the incident service).
EMITTERS: dict[str, Callable[[TraceStep], None]] = {}

AGENTS = {
    "investigator": "Enquêteur",
    "impact": "Financier & Stock",
    "strategist": "Stratège logistique",
    "executive": "Exécutif & Conformité",
}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _delay_phrase(h: float) -> str:
    if h >= 1:
        return f"retard attendu d'environ {h:.0f} h"
    if h <= -1:
        return f"avance attendue d'environ {-h:.0f} h"
    return "arrivée attendue à l'heure"


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def _step(state: IncidentState, agent: str, status: str, message: str, tool: str | None = None) -> TraceStep:
    step: TraceStep = {"agent": agent, "status": status, "message": message, "at": _now()}
    if tool:
        step["tool"] = tool
    emit = EMITTERS.get(state.get("incident_id", ""))
    if emit:
        emit(step)
    return step


def _date(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return f"{d.day} {_MONTHS[d.month - 1]} à {d:%H:%M} UTC"


_MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def _money(v: float) -> str:
    return f"{v:,.0f} €".replace(",", " ")


def ungrounded_numbers(text: str, sources: list[Any]) -> list[str]:
    """Numbers of 3+ digits in ``text`` that appear in none of the tool outputs."""
    haystack = json.dumps(sources, default=str).replace(" ", "")
    found = []
    for raw in re.findall(r"\d[\d  .,]{2,}\d|\d{3,}", text):
        digits = re.sub(r"[^\d]", "", raw)
        if len(digits) >= 3 and digits not in re.sub(r"[^\d]", "", haystack):
            found.append(raw.strip())
    return found


class AgentTeam:
    def __init__(self, ctx: T.ToolContext, settings: Settings) -> None:
        self.ctx = ctx
        self.s = settings
        self.llm_enabled = settings.llm.enabled

    # --- helpers ------------------------------------------------------------------------------

    def _tool(self, fn: Callable[..., Any], name: str) -> StructuredTool:
        ctx = self.ctx

        def bound(**kwargs: Any) -> Any:
            return fn(ctx, **kwargs)

        bound.__doc__ = fn.__doc__
        import inspect

        params = list(inspect.signature(fn).parameters.values())[1:]
        bound.__signature__ = inspect.Signature(params)  # type: ignore[attr-defined]
        bound.__annotations__ = {p.name: p.annotation for p in params}
        return StructuredTool.from_function(bound, name=name, description=(fn.__doc__ or name).strip())

    def _llm(
        self,
        state: IncidentState,
        agent: str,
        system: str,
        context: dict[str, Any],
        tools: list[StructuredTool],
        output: type,
        fast: bool = False,
    ):  # type: ignore[no-untyped-def]
        def on_tool(name: str, args: dict[str, Any]) -> None:
            _step(
                state, agent, "tool", f"{name}({', '.join(f'{k}={v}' for k, v in args.items())})", tool=name
            )

        return run_agent(chat_model(self.s.llm, fast=fast), system, context, tools, output, on_tool)

    # --- 1. Root-cause analyst ------------------------------------------------------------------

    def investigator(self, state: IncidentState) -> dict[str, Any]:
        sid = state["shipment_id"]
        trace = [_step(state, "investigator", "started", "Analyse des causes du risque de retard")]
        risk = T.get_shipment_risk(self.ctx, sid)
        dest = risk["destination_port"]
        if self.llm_enabled:
            try:
                system = (
                    "Tu es l'agent Enquêteur d'une tour de contrôle supply chain. Explique POURQUOI le modèle "
                    "prédit un retard pour cette cargaison. Appelle les outils (météo sur la route, actualités du "
                    "port d'arrivée et des routes, historique du port) avant de conclure. N'utilise que des faits "
                    "et des chiffres issus des outils ou du contexte. Réponds en français."
                )
                tools = [
                    self._tool(T.get_route_weather, "get_route_weather"),
                    self._tool(T.search_disruption_news, "search_disruption_news"),
                    self._tool(T.get_port_history, "get_port_history"),
                ]
                answer, results = self._llm(
                    state, "investigator", system, {"risk": risk}, tools, Investigation, fast=True
                )
                inv = answer.model_dump()
                inv["ungrounded"] = ungrounded_numbers(inv["summary"], [risk, results])
                inv["evidence"] = results
                trace.append(_step(state, "investigator", "done", inv["summary"]))
                return {"risk": risk, "investigation": inv, "mode": "llm", "trace": trace}
            except Exception as exc:
                log.warning("investigator LLM failed: %s", exc)
                trace.append(
                    _step(
                        state,
                        "investigator",
                        "fallback",
                        f"LLM indisponible ({type(exc).__name__}) : analyse déterministe",
                    )
                )
        weather = T.get_route_weather(self.ctx, sid)
        trace.append(_step(state, "investigator", "tool", "get_route_weather", tool="get_route_weather"))
        news = T.search_disruption_news(self.ctx, dest)
        trace.append(
            _step(
                state,
                "investigator",
                "tool",
                f"search_disruption_news(port={dest})",
                tool="search_disruption_news",
            )
        )
        history = T.get_port_history(self.ctx, dest)
        trace.append(
            _step(state, "investigator", "tool", f"get_port_history(port={dest})", tool="get_port_history")
        )
        inv = self._deterministic_investigation(risk, weather, news, history)
        inv["evidence"] = [
            {"tool": "get_route_weather", "result": weather},
            {"tool": "search_disruption_news", "result": news},
            {"tool": "get_port_history", "result": history},
        ]
        trace.append(_step(state, "investigator", "done", inv["summary"]))
        return {
            "risk": risk,
            "investigation": inv,
            "mode": state.get("mode") or "deterministic",
            "trace": trace,
        }

    def _deterministic_investigation(
        self, risk: dict[str, Any], weather: dict[str, Any], news: dict[str, Any], history: dict[str, Any]
    ) -> dict[str, Any]:
        causes: list[dict[str, str]] = []
        up = [d["feature"] for d in risk["drivers"] if d["pushes_risk"] == "up"]
        port_name = news["port_name"]
        if news["events_at_port"] or history["vessels_waiting"] >= 3:
            ev = news["events_at_port"][0] if news["events_at_port"] else None
            causes.append(
                {
                    "factor": f"Perturbation au port de {port_name}",
                    "evidence": (
                        f"{ev['title']} (source {ev['source']}, sévérité {ev['severity']}/3). " if ev else ""
                    )
                    + f"{history['vessels_waiting']} navires en attente au mouillage.",
                    "weight": "majeur"
                    if (ev and ev["severity"] >= 2) or history["vessels_waiting"] >= 8
                    else "secondaire",
                }
            )
        if weather["storm_cells_ahead"] or weather["current"]["wave_height_m"] >= 4:
            w = weather["worst_cell"] or {}
            causes.append(
                {
                    "factor": "Tempête sur la route maritime",
                    "evidence": f"{weather['storm_cells_ahead']} cellule(s) H3 en conditions de tempête dans les 48 h ; "
                    f"houle jusqu'à {w.get('wave_height_m', weather['current']['wave_height_m'])} m, vent {w.get('wind_speed_kn', weather['current']['wind_speed_kn'])} nœuds.",
                    "weight": "majeur" if weather["storm_cells_ahead"] >= 2 else "secondaire",
                }
            )
        if news["events_on_lanes"]:
            ev = news["events_on_lanes"][0]
            causes.append(
                {
                    "factor": "Passage maritime perturbé",
                    "evidence": f"{ev['title']} (sévérité {ev['severity']}/3).",
                    "weight": "majeur",
                }
            )
        if "slack_h" in up or "eta_h" in up or "avg_sog_kn" in up or not causes:
            causes.append(
                {
                    "factor": "Retard accumulé et vitesse insuffisante"
                    if risk["expected_delay_h"] >= 1
                    else "Navigation conforme au planning",
                    "evidence": f"Vitesse moyenne {risk['avg_speed_kn']} nœuds sur 24 h, {risk['remaining_nm']:.0f} milles restants ; "
                    f"{_delay_phrase(risk['expected_delay_h'])} par rapport à la date promise.",
                    "weight": "majeur" if not causes else "secondaire",
                }
            )
        main = ", ".join(c["factor"].lower() for c in causes[:2])
        summary = (
            f"{_delay_phrase(risk['expected_delay_h']).capitalize()} à l'arrivée à {port_name} "
            f"(probabilité de rupture SLA {risk['p_breach'] * 100:.0f} %). Causes principales : {main}."
        )
        top = ", ".join(FEATURE_LABELS_FR.get(f, f) for f in up[:3])
        return {
            "summary": summary,
            "causes": causes[:5],
            "confidence": 0.7 if len(causes) > 1 else 0.55,
            "model_drivers": top,
            "ungrounded": [],
        }

    # --- 2. Business impact assessor -------------------------------------------------------------

    def impact(self, state: IncidentState) -> dict[str, Any]:
        sid = state["shipment_id"]
        trace = [_step(state, "impact", "started", "Évaluation de l'impact stock et financier")]
        data = T.assess_business_impact(self.ctx, sid)
        trace.append(
            _step(
                state,
                "impact",
                "tool",
                f"assess_business_impact(shipment_id={sid})",
                tool="assess_business_impact",
            )
        )
        rule = self._criticality(data)
        if self.llm_enabled:
            try:
                system = (
                    "Tu es l'agent Financier & Stock. À partir de l'évaluation d'impact fournie (calculée par les outils), "
                    "qualifie la criticité (CRITIQUE, HAUTE, MOYENNE, FAIBLE) et rédige une synthèse courte pour un directeur "
                    "supply chain : produit, stock usine, moment de la rupture, coût de l'arrêt de ligne, exposition. "
                    "Sépare toujours deux choses : le coût causé par le retard (delay_stockout_h, delay_exposure) et "
                    "la rupture structurelle (structural_stockout_h, structural_exposure), qui aurait lieu même si le "
                    "navire arrivait à l'heure parce que le stock usine est trop bas pour le délai prévu ; "
                    "celle-ci relève de la planification, pas du transporteur. "
                    "Tu peux interroger les tables Gold en SQL (query_gold) pour vérifier les stocks ou les autres arrivages. "
                    "Ne calcule rien toi-même, reprends les chiffres. Réponds en français."
                )
                tools = [self._tool(T.query_gold, "query_gold")]
                answer, results = self._llm(
                    state,
                    "impact",
                    system,
                    {"impact": data, "investigation": state["investigation"]["summary"]},
                    tools,
                    ImpactAssessment,
                )
                out = {**data, **answer.model_dump(), "rule_criticality": rule}
                out["ungrounded"] = ungrounded_numbers(answer.narrative, [data, results])
                trace.append(_step(state, "impact", "done", answer.narrative))
                return {"impact": out, "trace": trace}
            except Exception as exc:
                log.warning("impact LLM failed: %s", exc)
                trace.append(
                    _step(
                        state,
                        "impact",
                        "fallback",
                        f"LLM indisponible ({type(exc).__name__}) : synthèse déterministe",
                    )
                )
        sku = self.ctx.tenant.sku(data["sku"]).sku  # a known SKU code, never free text
        sql = (
            f"SELECT site_id, sku, on_hand, round(coverage_h, 1) AS coverage_h, inbound_qty FROM inventory_coverage "  # noqa: S608
            f"WHERE sku = '{sku}' ORDER BY coverage_h"
        )
        stock_view = T.query_gold(self.ctx, sql)
        trace.append(
            _step(state, "impact", "tool", "query_gold(SELECT … FROM inventory_coverage)", tool="query_gold")
        )
        narrative = self._impact_narrative(data, rule)
        trace.append(_step(state, "impact", "done", narrative))
        return {
            "impact": {
                **data,
                "criticality": rule,
                "rule_criticality": rule,
                "narrative": narrative,
                "stock_view": stock_view,
                "ungrounded": [],
            },
            "trace": trace,
        }

    @staticmethod
    def _impact_narrative(data: dict[str, Any], rule: str) -> str:
        exp, pes = data["expected"], data["pessimistic"]
        plant = _lower_first(data["plant"])
        head = (
            f"Criticité {rule} : la cargaison transporte {data['quantity']:,} × {data['sku_name']}. ".replace(
                ",", " "
            )
        )
        if exp["stockout_h"] <= 0:
            if pes["delay_stockout_h"] > 0:
                return head + (
                    f"Pas de rupture avec le retard attendu, mais le scénario pessimiste provoque "
                    f"{pes['delay_stockout_h']:.0f} h d'arrêt à l'{plant} ({_money(pes['delay_exposure'])})."
                )
            cov = f"{exp['coverage_h']:.0f} h" if exp["coverage_h"] is not None else "un stock suffisant"
            return (
                head
                + f"L'{plant} dispose de {cov} de couverture ; le retard n'entraîne pas d'arrêt de ligne."
            )
        stock = (
            f"Le stock de l'{plant} est déjà épuisé. "
            if exp["coverage_h"] is not None and exp["coverage_h"] < 1
            else f"Le stock de l'{plant} tombe à zéro dans {exp['coverage_h']:.0f} h. "
        )
        rate = f"L'arrêt de ligne coûte {_money(data['line_stop_cost_per_hour'])}/heure. "
        parts = []
        if exp["delay_stockout_h"] > 0:
            parts.append(
                f"Le retard ajoute {exp['delay_stockout_h']:.0f} h d'arrêt, soit {_money(exp['delay_exposure'])} "
                "imputables au retard."
            )
        else:
            parts.append("Le retard n'ajoute pas d'heure d'arrêt.")
        if exp["structural_stockout_h"] > 0:
            parts.append(
                f"Rupture structurelle : même à l'heure, la cargaison arriverait {exp['structural_stockout_h']:.0f} h "
                f"après l'épuisement du stock ({_money(exp['structural_exposure'])}). C'est un problème de "
                "réapprovisionnement, pas de transport."
            )
        return head + stock + rate + " ".join(parts)

    @staticmethod
    def _criticality(data: dict[str, Any]) -> str:
        # Judged on what the delay causes; a structural shortage alone is reported, not escalated.
        exp, pes = data["expected"], data["pessimistic"]
        if exp["delay_stockout_h"] > 0 and (data["criticality"] == "high" or exp["delay_exposure"] > 100000):
            return "CRITIQUE"
        if exp["delay_stockout_h"] > 0:
            return "HAUTE"
        if pes["delay_stockout_h"] > 0 or exp["structural_stockout_h"] > 0:
            return "MOYENNE"
        return "FAIBLE"

    # --- 3. Mitigation planner ---------------------------------------------------------------------

    def strategist(self, state: IncidentState) -> dict[str, Any]:
        sid = state["shipment_id"]
        trace = [_step(state, "strategist", "started", "Recherche des solutions de contournement")]
        options = T.build_options(self.ctx, sid, state["impact"])
        trace.append(
            _step(
                state,
                "strategist",
                "tool",
                f"simulate_mitigations → {len(options)} options chiffrées",
                tool="simulate_mitigations",
            )
        )
        best = T.best_option(options)
        if self.llm_enabled:
            try:
                system = (
                    "Tu es l'agent Stratège logistique. Les options de contournement ont été chiffrées par le simulateur "
                    "(coût, délai, rupture résiduelle, exposition évitée, bénéfice net). Tu peux vérifier les stocks voisins "
                    "(find_stock_alternatives) ou un devis aérien (quote_air_freight). Recommande UNE option par son identifiant "
                    "et justifie-la en français, avec les chiffres des options. Chaque option indique decide_by, l'heure limite "
                    "pour la lancer. Si l'option W (différer) existe, rien n'oblige à dépenser aujourd'hui : préfère-la sauf "
                    "raison chiffrée contraire."
                )
                tools = [
                    self._tool(T.find_stock_alternatives, "find_stock_alternatives"),
                    self._tool(T.quote_air_freight, "quote_air_freight"),
                ]
                context = {
                    "options": options,
                    "impact": state["impact"]["narrative"],
                    "sku": state["impact"]["sku"],
                    "plant_id": state["impact"]["plant_id"],
                }
                answer, _ = self._llm(state, "strategist", system, context, tools, MitigationChoice)
                chosen = next((o for o in options if o["id"] == answer.recommended_option_id), None)
                if chosen is None:
                    trace.append(
                        _step(
                            state,
                            "strategist",
                            "fallback",
                            f"Option {answer.recommended_option_id} inconnue : meilleure option calculée retenue",
                        )
                    )
                    chosen, rationale = best, self._rationale(best, options)
                else:
                    rationale = answer.rationale
                trace.append(
                    _step(
                        state,
                        "strategist",
                        "done",
                        f"Recommandation : option {chosen['id']}, {chosen['label']}",
                    )
                )
                return {
                    "plan": {"options": options, "recommended": chosen["id"], "rationale": rationale},
                    "trace": trace,
                }
            except Exception as exc:
                log.warning("strategist LLM failed: %s", exc)
                trace.append(
                    _step(
                        state,
                        "strategist",
                        "fallback",
                        f"LLM indisponible ({type(exc).__name__}) : choix par bénéfice net",
                    )
                )
        rationale = self._rationale(best, options)
        trace.append(
            _step(state, "strategist", "done", f"Recommandation : option {best['id']}, {best['label']}")
        )
        return {
            "plan": {"options": options, "recommended": best["id"], "rationale": rationale},
            "trace": trace,
        }

    @staticmethod
    def _rationale(best: dict[str, Any], options: list[dict[str, Any]]) -> str:
        if best["id"] == "W":
            plan = next(o for o in options if o["id"] == best["deferred_option"])
            days = best["hours_to_stockout"] / 24
            return (
                f"Rien ne presse : le stock de l'usine tient encore {days:.0f} jours. La meilleure parade, "
                f"l'option {plan['id']} ({plan['label'].lower()}, {_money(plan['cost'])}, délai {plan['lead_time_h']:.0f} h), "
                f"peut être lancée jusqu'au {_date(best['decide_by'])}. D'ici là, le retard peut se résorber et une commande "
                "de réapprovisionnement standard coûte moins cher qu'un envoi d'urgence : aucune dépense maintenant. "
                "Les agents réexamineront la cargaison 24 h avant cette date limite."
            )
        if best["mode"] == "none":
            return "Aucune option ne coûte moins que l'exposition qu'elle évite : surveillance renforcée sans action."
        others = [o for o in options if o["id"] != best["id"] and o["mode"] != "none"]
        alt = (
            f" L'alternative la plus proche ({others[0]['label'].lower()}) coûte {_money(others[0]['cost'])}."
            if others
            else ""
        )
        return (
            f"Option {best['id']} : coût {_money(best['cost'])}, délai {best['lead_time_h']:.0f} h, "
            f"rupture résiduelle {best['residual_stockout_h']:.0f} h, bénéfice net {_money(best['net_benefit'])}.{alt}"
        )

    # --- 4. Action & reporting -----------------------------------------------------------------------

    def executive(self, state: IncidentState) -> dict[str, Any]:
        sid = state["shipment_id"]
        trace = [_step(state, "executive", "started", "Préparation du rapport et de l'ordre ERP")]
        plan = state["plan"]
        chosen = next(o for o in plan["options"] if o["id"] == plan["recommended"])
        order = T.draft_transfer_order(self.ctx, state["incident_id"], sid, chosen)
        if order:
            trace.append(
                _step(
                    state,
                    "executive",
                    "tool",
                    f"draft_transfer_order → {order['order_id']}",
                    tool="draft_transfer_order",
                )
            )
        port = ports()[state["risk"]["destination_port"]].name
        brief: dict[str, Any] | None = None
        if self.llm_enabled:
            try:
                system = (
                    "Tu es l'agent Exécutif & Conformité. Rédige un rapport d'incident court pour un directeur supply chain, "
                    "à partir des analyses des trois autres agents. Titre factuel, synthèse en 3 phrases maximum, prochaines étapes "
                    "concrètes. Ne change aucun chiffre. Réponds en français."
                )
                context = {
                    "investigation": state["investigation"]["summary"],
                    "impact": state["impact"]["narrative"],
                    "plan": plan["rationale"],
                    "recommended": chosen["label"],
                    "order": order,
                }
                answer, _ = self._llm(state, "executive", system, context, [], ExecutiveBrief, fast=True)
                brief = answer.model_dump()
            except Exception as exc:
                log.warning("executive LLM failed: %s", exc)
                trace.append(
                    _step(
                        state,
                        "executive",
                        "fallback",
                        f"LLM indisponible ({type(exc).__name__}) : rapport standard",
                    )
                )
        if brief is None:
            if chosen["id"] == "W":
                steps = [
                    "Passer une commande de réapprovisionnement standard pour couvrir la rupture structurelle"
                    if state["impact"]["expected"].get("structural_stockout_h", 0) > 0
                    else "Maintenir la surveillance de la cargaison",
                    f"Si le risque se confirme, lancer l'option {chosen['deferred_option']} avant le {_date(chosen['decide_by'])}",
                ]
            elif chosen["mode"] != "none":
                steps = [f"Valider l'option {chosen['id']} : {chosen['label']}"]
            else:
                steps = ["Maintenir la surveillance de la cargaison"]
            steps += [
                f"Informer {state['impact'].get('customer') or 'le client'} du risque de retard",
                "Réévaluer au prochain cycle de prédiction",
            ]
            brief = {
                "title": f"{sid} : risque de rupture SLA à {port}",
                "executive_summary": f"{state['investigation']['summary']} {state['impact']['narrative']} {plan['rationale']}",
                "next_steps": steps,
            }
        threshold = self.ctx.tenant.risk.approval_required_above
        needs_approval = bool(order) and chosen["cost"] > threshold
        report = {
            **brief,
            "recommended_option": chosen,
            "transfer_order": order,
            "needs_approval": needs_approval,
            "approval_threshold": threshold,
            "criticality": state["impact"]["criticality"],
            "generated_at": _now(),
        }
        msg = (
            "En attente de validation humaine"
            if needs_approval
            else (
                "Exécution automatique (sous le seuil d'approbation)"
                if order
                else "Aucune action requise : surveillance"
            )
        )
        trace.append(_step(state, "executive", "waiting" if needs_approval else "done", msg))
        return {"report": report, "trace": trace}

    def approval(self, state: IncidentState) -> dict[str, Any]:
        report = state["report"]
        decision = interrupt(
            {"incident_id": state["incident_id"], "order": report["transfer_order"], "title": report["title"]}
        )
        step = _step(
            state,
            "executive",
            "done",
            f"Décision humaine : {'approuvé' if decision.get('decision') == 'approve' else 'rejeté'} par {decision.get('approver', '?')}",
        )
        return {"decision": {**decision, "at": _now()}, "trace": [step]}

    def execute(self, state: IncidentState) -> dict[str, Any]:
        report = state["report"]
        order = report.get("transfer_order")
        decision = state.get("decision") or {"decision": "approve", "approver": "politique automatique"}
        if not order:
            return {
                "execution": {"status": "monitoring"},
                "trace": [_step(state, "executive", "done", "Incident clos en surveillance")],
            }
        if decision.get("decision") != "approve":
            return {
                "execution": {"status": "rejected"},
                "trace": [_step(state, "executive", "done", "Plan rejeté : aucun ordre envoyé à l'ERP")],
            }
        return {
            "execution": {
                "status": "approved",
                "order": {**order, "status": "approved"},
                "approved_by": decision.get("approver"),
            },
            "trace": [
                _step(
                    state,
                    "executive",
                    "tool",
                    f"Ordre {order['order_id']} transmis à l'ERP",
                    tool="erp.create_transfer_order",
                )
            ],
        }


def route_after_executive(state: IncidentState) -> str:
    return "approval" if state["report"]["needs_approval"] else "execute"


def build_graph(team: AgentTeam, checkpointer: Any) -> Any:
    g = StateGraph(IncidentState)
    g.add_node("investigator", team.investigator)
    g.add_node("impact", team.impact)
    g.add_node("strategist", team.strategist)
    g.add_node("executive", team.executive)
    g.add_node("approval", team.approval)
    g.add_node("execute", team.execute)
    g.add_edge(START, "investigator")
    g.add_edge("investigator", "impact")
    g.add_edge("impact", "strategist")
    g.add_edge("strategist", "executive")
    g.add_conditional_edges(
        "executive", route_after_executive, {"approval": "approval", "execute": "execute"}
    )
    g.add_edge("approval", "execute")
    g.add_edge("execute", END)
    return g.compile(checkpointer=checkpointer)
