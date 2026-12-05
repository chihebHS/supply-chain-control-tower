"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export type RiskLevel = "normal" | "elevated" | "critical";

export interface Overview {
  kpis: {
    as_of?: string;
    in_transit: number;
    cargo_value?: number;
    critical?: number;
    elevated?: number;
    value_at_risk?: number;
    avg_p_breach?: number;
    on_time_share?: number;
    model_version?: string;
  };
  incidents: { open: number; awaiting_approval: number; executed: number; total: number };
  pipeline: { last_batch: PipelineRun | null; bus_messages_per_s: number };
  agents_mode: "llm" | "deterministic";
  currency: string;
}

export interface Shipment {
  shipment_id: string;
  mmsi: string;
  vessel_name: string;
  carrier: string;
  lane: string;
  origin: string;
  origin_name: string;
  destination: string;
  destination_name: string;
  plant_id: string;
  plant_name: string;
  sku: string;
  sku_name: string;
  quantity: number;
  value: number;
  promised_arrival: string;
  lat: number;
  lon: number;
  sog_kn: number;
  progress: number;
  remaining_nm: number;
  eta_h: number;
  slack_h: number;
  p_breach: number;
  expected_delay_h: number;
  value_at_risk: number;
  /** Cost caused by the delay alone if the shipment breaches the SLA. */
  exposure_if_late: number;
  /** Total hours without the part at the expected arrival (structural + delay). */
  stockout_h: number;
  /** Extra stoppage hours caused by an SLA-breaching delay. */
  delay_stockout_if_late_h?: number;
  /** Hours without the part even if the ship arrived on time (a planning shortfall). */
  structural_stockout_h?: number;
  structural_exposure?: number;
  plant_coverage_h: number | null;
  risk_level: RiskLevel;
  model_version: string;
  as_of: string;
}

export interface Driver {
  feature: string;
  label: string;
  contribution: number;
  value: number;
}

export interface ShipmentDetail extends Shipment {
  drivers: Driver[];
  features: { feature: string; label: string; value: number }[];
  history: { as_of: string; p_breach: number; expected_delay_h: number }[];
  route: [number, number][];
  incident: string | null;
}

export interface Vessel {
  mmsi: string;
  name: string;
  lat: number;
  lon: number;
  sog_kn: number;
  cog_deg: number;
  nav_status: string;
  destination: string | null;
  source: string;
  tenant: boolean;
  p_breach: number | null;
  risk_level: RiskLevel | null;
  shipment_id: string | null;
}

export interface PortStatus {
  port: string;
  name: string;
  lat: number;
  lon: number;
  congestion: number;
  severity: number;
  events: { kind: string; title: string; source: string; severity: number }[];
}

export interface Site {
  id: string;
  name: string;
  lat: number;
  lon: number;
  kind: "plant" | "warehouse";
  min_coverage_h: number | null;
}

export interface GeoEvent {
  event_id: string;
  kind: string;
  port: string | null;
  cell: string | null;
  severity: number;
  title: string;
  url: string | null;
  observed_at: string;
  expires_at: string;
  source: string;
}

export interface TraceStep {
  agent: "investigator" | "impact" | "strategist" | "executive";
  status: "started" | "tool" | "done" | "fallback" | "waiting" | "error";
  message: string;
  tool?: string;
  at: string;
}

export interface IncidentSummary {
  id: string;
  shipment_id: string;
  status: "investigating" | "awaiting_approval" | "executed" | "rejected" | "monitoring" | "failed";
  mode: string;
  created_at: string;
  updated_at?: string;
  title?: string | null;
  criticality?: string | null;
  p_breach?: number | null;
}

export interface MitigationOption {
  id: string;
  label: string;
  mode: "truck" | "air" | "none";
  quantity: number;
  source_site: string | null;
  cost: number;
  lead_time_h: number;
  residual_stockout_h: number;
  avoided_exposure: number;
  net_benefit: number;
  /** Latest time to launch the option and still beat the stock-out. */
  decide_by?: string | null;
  /** Set on the deferral option: which option to launch later if the risk holds. */
  deferred_option?: string;
}

export interface Incident extends IncidentSummary {
  trigger: string;
  alert: { p_breach: number; expected_delay_h: number; value_at_risk: number };
  trace: TraceStep[];
  risk?: { vessel: string; destination_name: string; lane: string; expected_delay_h: number; p_breach: number; drivers: Driver[] };
  investigation?: {
    summary: string;
    causes: { factor: string; evidence: string; weight: string }[];
    confidence: number;
    ungrounded?: string[];
  };
  impact?: {
    criticality: string;
    narrative: string;
    sku_name: string;
    plant: string;
    quantity: number;
    cargo_value: number;
    line_stop_cost_per_hour: number;
    customer: string | null;
    expected: {
      coverage_h: number | null;
      stockout_h: number;
      exposure: number;
      stockout_at: string | null;
      delay_stockout_h?: number;
      delay_exposure?: number;
      structural_stockout_h?: number;
      structural_exposure?: number;
    };
  };
  plan?: { options: MitigationOption[]; recommended: string; rationale: string };
  report?: {
    title: string;
    executive_summary: string;
    next_steps: string[];
    needs_approval: boolean;
    approval_threshold: number;
    recommended_option: MitigationOption;
    transfer_order: {
      order_id: string;
      sku: string;
      quantity: number;
      from_site: string;
      to_site: string;
      mode: string;
      cost: number;
      eta: string;
    } | null;
  };
  decision?: { decision: string; approver: string; comment?: string; at: string };
  error?: string;
}

export interface PipelineRun {
  batch_id: string;
  started_at: string;
  duration_ms: number;
  records: number;
  positions: number;
  weather: number;
  events: number;
  cdc: number;
  dead_letters: number;
  scored: number;
  critical: number;
  outcomes: number;
  model_version: string;
}

export async function apiGet<T>(path: string): Promise<T> {
  const res = await fetch(path, { cache: "no-store" });
  if (!res.ok) throw new Error(`${res.status} ${await res.text().catch(() => "")}`.trim());
  return (await res.json()) as T;
}

export async function apiPost<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch {
      /* keep status text */
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

/** Fetch on mount and every `intervalMs`; keeps the last good value on transient errors. */
export function usePoll<T>(path: string | null, intervalMs = 5000) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);

  const load = useCallback(async () => {
    if (!path) return;
    try {
      const d = await apiGet<T>(path);
      if (alive.current) {
        setData(d);
        setError(null);
      }
    } catch (e) {
      if (alive.current) setError(e instanceof Error ? e.message : String(e));
    }
  }, [path]);

  useEffect(() => {
    alive.current = true;
    const first = setTimeout(load, 0);
    const t = intervalMs ? setInterval(load, intervalMs) : undefined;
    return () => {
      alive.current = false;
      clearTimeout(first);
      if (t) clearInterval(t);
    };
  }, [load, intervalMs]);

  return { data, error, reload: load };
}
