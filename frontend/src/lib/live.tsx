"use client";

import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import type { IncidentSummary, TraceStep } from "./api";

export interface LivePosition {
  mmsi: string;
  name: string;
  lat: number;
  lon: number;
  sog_kn: number;
  cog_deg: number;
  nav_status: string;
  destination: string | null;
  source: string;
}

export interface LiveScore {
  shipment_id: string;
  mmsi: string;
  p_breach: number;
  risk_level: "normal" | "elevated" | "critical";
  expected_delay_h: number;
  value_at_risk: number;
}

export interface FeedItem {
  id: string;
  at: number;
  kind: "event" | "incident" | "dead_letter" | "critical";
  title: string;
  detail?: string;
  href?: string;
  tone: "info" | "warn" | "crit" | "ok";
}

type Listener = (event: string, data: unknown) => void;

interface LiveValue {
  connected: boolean;
  scores: { as_of?: string; model_version?: string; items: LiveScore[] };
  feed: FeedItem[];
  subscribe: (fn: Listener) => () => void;
}

const LiveContext = createContext<LiveValue | null>(null);

export function LiveProvider({ children }: { children: ReactNode }) {
  const [connected, setConnected] = useState(false);
  const [scores, setScores] = useState<LiveValue["scores"]>({ items: [] });
  const [feed, setFeed] = useState<FeedItem[]>([]);
  const listeners = useRef(new Set<Listener>());
  const critical = useRef(new Set<string>());

  useEffect(() => {
    let es: EventSource | null = null;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const push = (item: FeedItem) => setFeed((f) => [item, ...f].slice(0, 40));
    const fanout = (event: string, data: unknown) => listeners.current.forEach((fn) => fn(event, data));

    const connect = () => {
      es = new EventSource("/api/stream");
      es.addEventListener("hello", () => setConnected(true));
      es.addEventListener("positions", (e) => {
        const { items } = JSON.parse((e as MessageEvent).data) as { items: LivePosition[] };
        fanout("positions", items);
      });
      es.addEventListener("scores", (e) => {
        const data = JSON.parse((e as MessageEvent).data) as LiveValue["scores"];
        setScores(data);
        const now = new Set(data.items.filter((i) => i.risk_level === "critical").map((i) => i.shipment_id));
        for (const i of data.items) {
          if (i.risk_level === "critical" && !critical.current.has(i.shipment_id) && critical.current.size + now.size > 0) {
            push({
              id: `crit-${i.shipment_id}-${data.as_of}`,
              at: Date.now(),
              kind: "critical",
              tone: "crit",
              title: `${i.shipment_id} passe en risque critique`,
              detail: `Probabilité de rupture SLA ${Math.round(i.p_breach * 100)} %`,
              href: `/expeditions?id=${i.shipment_id}`,
            });
          }
        }
        critical.current = now;
        fanout("scores", data);
      });
      es.addEventListener("event", (e) => {
        const ev = JSON.parse((e as MessageEvent).data) as { event_id: string; title: string; severity: number; source: string };
        push({
          id: ev.event_id,
          at: Date.now(),
          kind: "event",
          tone: ev.severity >= 3 ? "crit" : "warn",
          title: ev.title,
          detail: ev.source === "gdelt" ? "Actualité GDELT" : "Scénario simulé",
        });
        fanout("event", ev);
      });
      es.addEventListener("incident", (e) => {
        const inc = JSON.parse((e as MessageEvent).data) as IncidentSummary;
        const label =
          inc.status === "investigating"
            ? "Équipe d'agents mobilisée"
            : inc.status === "awaiting_approval"
              ? "Plan prêt, validation requise"
              : inc.status === "executed"
                ? "Ordre de transfert envoyé à l'ERP"
                : null;
        if (label)
          push({
            id: `${inc.id}-${inc.status}`,
            at: Date.now(),
            kind: "incident",
            tone: inc.status === "awaiting_approval" ? "warn" : inc.status === "executed" ? "ok" : "info",
            title: `${label} pour ${inc.shipment_id}`,
            href: `/incidents/${inc.id}`,
          });
        fanout("incident", inc);
      });
      es.addEventListener("incident_step", (e) => {
        fanout("incident_step", JSON.parse((e as MessageEvent).data) as { incident_id: string; step: TraceStep });
      });
      es.addEventListener("dead_letter", (e) => {
        const d = JSON.parse((e as MessageEvent).data) as { topic: string; error: string };
        push({ id: `dlq-${Date.now()}`, at: Date.now(), kind: "dead_letter", tone: "info", title: `Message rejeté sur ${d.topic}`, detail: d.error });
        fanout("dead_letter", d);
      });
      es.onerror = () => {
        setConnected(false);
        es?.close();
        retry = setTimeout(connect, 3000);
      };
    };
    connect();
    return () => {
      es?.close();
      if (retry) clearTimeout(retry);
    };
  }, []);

  const value: LiveValue = {
    connected,
    scores,
    feed,
    subscribe: (fn) => {
      listeners.current.add(fn);
      return () => listeners.current.delete(fn);
    },
  };
  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}

export function useLive(): LiveValue {
  const v = useContext(LiveContext);
  if (!v) throw new Error("useLive outside LiveProvider");
  return v;
}
