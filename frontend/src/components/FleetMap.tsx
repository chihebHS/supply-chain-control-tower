"use client";

import { useEffect, useRef } from "react";
import { Map as MaplibreMap, NavigationControl, Popup, setWorkerUrl, type GeoJSONSource } from "maplibre-gl";

type MlMap = MaplibreMap;
import { apiGet, type PortStatus, type Site, type Vessel } from "@/lib/api";
import { useLive } from "@/lib/live";

const STYLE = "https://tiles.openfreemap.org/styles/positron";
const COLORS = { ok: "#1e8a5a", warn: "#e3a21a", crit: "#d2372b", ink: "#10243a", sounding: "#1f5fa8", muted: "#8a9aab" };

type FC = GeoJSON.FeatureCollection;

function chevron(size = 40): ImageData {
  const c = document.createElement("canvas");
  c.width = c.height = size;
  const g = c.getContext("2d")!;
  g.fillStyle = "#000";
  g.beginPath();
  // Pointing north; rotated by course over ground.
  g.moveTo(size / 2, 3);
  g.lineTo(size - 9, size - 6);
  g.lineTo(size / 2, size - 13);
  g.lineTo(9, size - 6);
  g.closePath();
  g.fill();
  return g.getImageData(0, 0, size, size);
}

function vesselFeatures(vessels: Vessel[]): FC {
  return {
    type: "FeatureCollection",
    features: vessels.map((v) => ({
      type: "Feature",
      geometry: { type: "Point", coordinates: [v.lon, v.lat] },
      properties: {
        mmsi: v.mmsi,
        name: v.name,
        cog: v.cog_deg,
        sog: v.sog_kn,
        tenant: v.tenant,
        risk: v.risk_level ?? "none",
        p: v.p_breach ?? 0,
        shipment: v.shipment_id ?? "",
        status: v.nav_status,
      },
    })),
  };
}

const DEFAULT_PADDING = { top: 60, bottom: 60, left: 60, right: 440 };

export function FleetMap({
  onSelectShipment,
  focus,
  focusPadding = DEFAULT_PADDING,
}: {
  onSelectShipment?: (shipmentId: string) => void;
  focus?: { route?: [number, number][]; point?: [number, number] } | null;
  focusPadding?: { top: number; bottom: number; left: number; right: number };
}) {
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<MlMap | null>(null);
  const vessels = useRef(new Map<string, Vessel>());
  const ready = useRef(false);
  const { subscribe } = useLive();
  const selectRef = useRef(onSelectShipment);
  useEffect(() => {
    selectRef.current = onSelectShipment;
  }, [onSelectShipment]);

  useEffect(() => {
    if (!container.current) return;
    setWorkerUrl("/maplibre/maplibre-gl-worker.mjs");
    const m = new MaplibreMap({
      container: container.current,
      style: STYLE,
      bounds: [
        [-60, -28],
        [132, 58],
      ],
      fitBoundsOptions: { padding: 24 },
      attributionControl: { compact: true },
      dragRotate: false,
      pitchWithRotate: false,
    });
    map.current = m;
    if (process.env.NODE_ENV !== "production") (window as unknown as { __towerMap?: MlMap }).__towerMap = m;
    m.on("error", (e) => console.warn("map error", e.error?.message ?? e));
    m.addControl(new NavigationControl({ showCompass: false }), "bottom-right");
    m.touchZoomRotate.disableRotation();

    m.on("load", async () => {
      m.addImage("chevron", chevron(), { sdf: true, pixelRatio: 2 });
      const empty: FC = { type: "FeatureCollection", features: [] };
      for (const id of ["weather", "lanes", "ports", "sites", "vessels", "focus"]) m.addSource(id, { type: "geojson", data: empty });

      // Weather: one H3 cell per observation, sequential blue by wave height; storms outlined.
      m.addLayer({
        id: "weather-fill",
        type: "fill",
        source: "weather",
        paint: {
          "fill-color": ["interpolate", ["linear"], ["get", "wave_height_m"], 0, "#eaf2f9", 2, "#b9d3ea", 4, "#6d9fcf", 7, "#2c5f99"],
          "fill-opacity": ["interpolate", ["linear"], ["zoom"], 1, 0.45, 5, 0.3],
        },
      });
      m.addLayer({
        id: "weather-storm",
        type: "line",
        source: "weather",
        filter: ["==", ["get", "storm"], true],
        paint: { "line-color": COLORS.crit, "line-width": 1.2, "line-opacity": 0.8 },
      });
      m.addLayer({
        id: "lanes",
        type: "line",
        source: "lanes",
        paint: { "line-color": COLORS.sounding, "line-width": 1, "line-opacity": 0.45, "line-dasharray": [2, 2] },
      });
      m.addLayer({
        id: "focus-route",
        type: "line",
        source: "focus",
        paint: { "line-color": COLORS.sounding, "line-width": 2.5, "line-opacity": 0.9 },
      });
      m.addLayer({
        id: "sites",
        type: "circle",
        source: "sites",
        paint: {
          "circle-radius": ["case", ["==", ["get", "kind"], "plant"], 5, 3.5],
          "circle-color": "#ffffff",
          "circle-stroke-color": COLORS.ink,
          "circle-stroke-width": ["case", ["==", ["get", "kind"], "plant"], 2.5, 1.5],
        },
      });
      m.addLayer({
        id: "ports",
        type: "circle",
        source: "ports",
        paint: {
          "circle-radius": ["interpolate", ["linear"], ["get", "congestion"], 0, 4, 16, 11],
          "circle-color": ["match", ["get", "severity"], 3, COLORS.crit, 2, COLORS.warn, 1, COLORS.warn, COLORS.sounding],
          "circle-opacity": 0.18,
          "circle-stroke-color": ["match", ["get", "severity"], 3, COLORS.crit, 2, COLORS.warn, 1, COLORS.warn, COLORS.sounding],
          "circle-stroke-width": 1.5,
        },
      });
      m.addLayer({
        id: "port-labels",
        type: "symbol",
        source: "ports",
        layout: {
          "text-field": ["get", "name"],
          "text-size": 11,
          "text-offset": [0, 1.2],
          "text-anchor": "top",
          "text-font": ["Noto Sans Regular"],
        },
        paint: { "text-color": COLORS.ink, "text-halo-color": "#ffffff", "text-halo-width": 1.4 },
        minzoom: 2.2,
      });
      m.addLayer({
        id: "traffic",
        type: "circle",
        source: "vessels",
        filter: ["==", ["get", "tenant"], false],
        paint: { "circle-radius": 2.2, "circle-color": COLORS.muted, "circle-opacity": 0.7 },
      });
      m.addLayer({
        id: "pulse",
        type: "circle",
        source: "vessels",
        filter: ["==", ["get", "risk"], "critical"],
        paint: { "circle-radius": 8, "circle-color": COLORS.crit, "circle-opacity": 0.25, "circle-stroke-width": 0 },
      });
      m.addLayer({
        id: "fleet",
        type: "symbol",
        source: "vessels",
        filter: ["==", ["get", "tenant"], true],
        layout: {
          "icon-image": "chevron",
          "icon-size": ["interpolate", ["linear"], ["zoom"], 1, 0.55, 6, 0.9],
          "icon-rotate": ["get", "cog"],
          "icon-rotation-alignment": "map",
          "icon-allow-overlap": true,
          "icon-ignore-placement": true,
          "symbol-sort-key": ["get", "p"],
        },
        paint: {
          "icon-color": ["match", ["get", "risk"], "critical", COLORS.crit, "elevated", COLORS.warn, COLORS.ok],
          "icon-halo-color": "#ffffff",
          "icon-halo-width": 1.5,
        },
      });

      const load = async () => {
        const [weather, lanes, ports, sites, fleet] = await Promise.all([
          apiGet<FC>("/api/map/weather").catch(() => empty),
          apiGet<FC>("/api/map/lanes").catch(() => empty),
          apiGet<PortStatus[]>("/api/map/ports").catch(() => []),
          apiGet<Site[]>("/api/map/sites").catch(() => []),
          apiGet<Vessel[]>("/api/vessels").catch(() => []),
        ]);
        if (!map.current) return;
        (m.getSource("weather") as GeoJSONSource).setData(weather);
        (m.getSource("lanes") as GeoJSONSource).setData(lanes);
        (m.getSource("ports") as GeoJSONSource).setData({
          type: "FeatureCollection",
          features: ports.map((p) => ({
            type: "Feature",
            geometry: { type: "Point", coordinates: [p.lon, p.lat] },
            properties: { name: p.name, port: p.port, congestion: p.congestion, severity: p.severity, events: JSON.stringify(p.events) },
          })),
        });
        (m.getSource("sites") as GeoJSONSource).setData({
          type: "FeatureCollection",
          features: sites.map((s) => ({
            type: "Feature",
            geometry: { type: "Point", coordinates: [s.lon, s.lat] },
            properties: { name: s.name, kind: s.kind, coverage: s.min_coverage_h ?? -1 },
          })),
        });
        for (const v of fleet) vessels.current.set(v.mmsi, v);
        (m.getSource("vessels") as GeoJSONSource).setData(vesselFeatures([...vessels.current.values()]));
      };
      await load();
      ready.current = true;
      const refresh = setInterval(load, 20000);
      m.once("remove", () => clearInterval(refresh));

      // Sonar pulse on critical vessels.
      const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (!reduce) {
        let raf = 0;
        const tick = (t: number) => {
          const phase = (t % 1800) / 1800;
          if (m.getLayer("pulse")) {
            m.setPaintProperty("pulse", "circle-radius", 6 + phase * 16);
            m.setPaintProperty("pulse", "circle-opacity", 0.35 * (1 - phase));
          }
          raf = requestAnimationFrame(tick);
        };
        raf = requestAnimationFrame(tick);
        m.once("remove", () => cancelAnimationFrame(raf));
      }

      const popup = new Popup({ closeButton: false, offset: 12, maxWidth: "260px" });
      m.on("mouseenter", "fleet", () => (m.getCanvas().style.cursor = "pointer"));
      m.on("mouseleave", "fleet", () => (m.getCanvas().style.cursor = ""));
      m.on("click", "fleet", (e) => {
        const f = e.features?.[0];
        if (!f) return;
        const p = f.properties as Record<string, string | number>;
        if (p.shipment && selectRef.current) selectRef.current(String(p.shipment));
      });
      m.on("mousemove", "fleet", (e) => {
        const f = e.features?.[0];
        if (!f) return;
        const p = f.properties as Record<string, string | number>;
        const risk = Math.round(Number(p.p) * 100);
        popup
          .setLngLat((f.geometry as GeoJSON.Point).coordinates as [number, number])
          .setHTML(
            `<div style="font-size:13px;font-weight:600">${p.name}</div>` +
              `<div style="font-size:12px;color:#44566a;margin-top:2px">${p.shipment}, ${Number(p.sog).toFixed(1)} nœuds</div>` +
              `<div style="font-size:12px;margin-top:4px">Risque de rupture SLA <b>${risk} %</b></div>`,
          )
          .addTo(m);
      });
      m.on("mouseleave", "fleet", () => popup.remove());
      m.on("mousemove", "ports", (e) => {
        const f = e.features?.[0];
        if (!f) return;
        const p = f.properties as Record<string, string | number>;
        const evs = JSON.parse(String(p.events)) as { title: string }[];
        popup
          .setLngLat((f.geometry as GeoJSON.Point).coordinates as [number, number])
          .setHTML(
            `<div style="font-size:13px;font-weight:600">${p.name}</div>` +
              `<div style="font-size:12px;color:#44566a;margin-top:2px">${p.congestion} navires en attente</div>` +
              evs.map((ev) => `<div style="font-size:12px;margin-top:4px">${ev.title}</div>`).join(""),
          )
          .addTo(m);
      });
      m.on("mouseleave", "ports", () => popup.remove());
    });

    return () => {
      ready.current = false;
      m.remove();
      map.current = null;
    };
  }, []);

  // Live positions and scores from the SSE stream.
  useEffect(() => {
    return subscribe((event, data) => {
      const m = map.current;
      if (!m || !ready.current) return;
      if (event === "positions") {
        for (const p of data as Vessel[]) {
          const prev = vessels.current.get(p.mmsi);
          vessels.current.set(p.mmsi, {
            ...(prev ?? { tenant: p.source === "carrier-feed", p_breach: null, risk_level: null, shipment_id: null }),
            ...p,
          } as Vessel);
        }
      } else if (event === "scores") {
        const items = (data as { items: { mmsi: string; p_breach: number; risk_level: Vessel["risk_level"]; shipment_id: string }[] }).items;
        const best = new Map<string, (typeof items)[number]>();
        for (const i of items) if (!best.has(i.mmsi) || best.get(i.mmsi)!.p_breach < i.p_breach) best.set(i.mmsi, i);
        for (const [mmsi, i] of best) {
          const v = vessels.current.get(mmsi);
          if (v) vessels.current.set(mmsi, { ...v, tenant: true, p_breach: i.p_breach, risk_level: i.risk_level, shipment_id: i.shipment_id });
        }
      } else return;
      (m.getSource("vessels") as GeoJSONSource | undefined)?.setData(vesselFeatures([...vessels.current.values()]));
    });
  }, [subscribe]);

  // Focus a shipment's route.
  useEffect(() => {
    const m = map.current;
    if (!m) return;
    const apply = () => {
      const src = m.getSource("focus") as GeoJSONSource | undefined;
      if (!src) return;
      if (focus?.route?.length) {
        src.setData({ type: "Feature", geometry: { type: "LineString", coordinates: focus.route }, properties: {} });
        const lons = focus.route.map((c) => c[0]);
        const lats = focus.route.map((c) => c[1]);
        m.fitBounds(
          [
            [Math.min(...lons), Math.min(...lats)],
            [Math.max(...lons), Math.max(...lats)],
          ],
          { padding: focusPadding, duration: 900 },
        );
      } else {
        src.setData({ type: "FeatureCollection", features: [] });
      }
    };
    if (m.isStyleLoaded() && ready.current) apply();
    else m.once("idle", apply);
  }, [focus, focusPadding]);

  return (
    <div className="absolute inset-0" role="region" aria-label="Carte de la flotte en temps réel">
      <div ref={container} className="h-full w-full" />
    </div>
  );
}
