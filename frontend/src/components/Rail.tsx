"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Boxes, Building2, Database, Radar, ShieldAlert, Ship } from "lucide-react";
import { useLive } from "@/lib/live";

const NAV = [
  { href: "/", label: "Carte", icon: Radar },
  { href: "/expeditions", label: "Cargaisons", icon: Ship },
  { href: "/incidents", label: "Incidents", icon: ShieldAlert },
  { href: "/modele", label: "Modèle", icon: Boxes },
  { href: "/donnees", label: "Données", icon: Database },
  { href: "/entreprise", label: "Entreprise", icon: Building2 },
];

function Mark() {
  // A compass rose reduced to its north point and a bearing ring.
  return (
    <svg viewBox="0 0 32 32" className="size-8" aria-hidden>
      <circle cx="16" cy="16" r="13" fill="none" stroke="var(--sounding)" strokeWidth="1.5" />
      <circle cx="16" cy="16" r="8.5" fill="none" stroke="var(--rule-strong)" strokeWidth="1" strokeDasharray="1.5 2.2" />
      <path d="M16 4 L19.2 16 L16 14 L12.8 16 Z" fill="var(--ink)" />
      <path d="M16 28 L12.8 16 L16 18 L19.2 16 Z" fill="var(--crit)" />
    </svg>
  );
}

export function Rail() {
  const path = usePathname();
  const { connected } = useLive();
  return (
    <nav
      aria-label="Navigation principale"
      className="sticky top-0 z-30 flex shrink-0 items-center gap-1 border-b border-rule bg-surface px-3 py-2 md:h-dvh md:w-[84px] md:flex-col md:border-r md:border-b-0 md:px-0 md:py-4"
    >
      <Link href="/" className="mr-2 md:mr-0 md:mb-5" aria-label="Accueil, tour de contrôle">
        <Mark />
      </Link>
      <ul className="flex flex-1 gap-0.5 overflow-x-auto md:w-full md:flex-col md:gap-1 md:overflow-visible md:px-2">
        {NAV.map(({ href, label, icon: Icon }) => {
          const active = href === "/" ? path === "/" : path.startsWith(href);
          return (
            <li key={href}>
              <Link
                href={href}
                aria-current={active ? "page" : undefined}
                className={`flex items-center gap-2 rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors md:flex-col md:gap-1 md:px-1 md:py-2.5 md:text-[11px] ${
                  active ? "bg-sounding-wash text-sounding-ink" : "text-ink-2 hover:bg-surface-2 hover:text-ink"
                }`}
              >
                <Icon className="size-[18px]" strokeWidth={active ? 2.2 : 1.8} aria-hidden />
                <span>{label}</span>
              </Link>
            </li>
          );
        })}
      </ul>
      <div
        className="ml-2 flex items-center gap-1.5 text-[11px] text-ink-3 md:mt-auto md:ml-0 md:flex-col"
        role="status"
        aria-live="polite"
      >
        <span className={`size-2 rounded-full ${connected ? "live-dot bg-ok" : "bg-rule-strong"}`} aria-hidden />
        <span>{connected ? "En direct" : "Hors ligne"}</span>
      </div>
    </nav>
  );
}
