const nf0 = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 1 });

const nfCache = new Map<number, Intl.NumberFormat>([
  [0, nf0],
  [1, nf1],
]);
export function num(v: number | null | undefined, digits = 0): string {
  if (v == null || Number.isNaN(v)) return "–";
  let f = nfCache.get(digits);
  if (!f) nfCache.set(digits, (f = new Intl.NumberFormat("fr-FR", { minimumFractionDigits: digits, maximumFractionDigits: digits })));
  return f.format(v);
}

export function money(v: number | null | undefined, compact = false): string {
  if (v == null || Number.isNaN(v)) return "–";
  if (compact && Math.abs(v) >= 1_000_000) return `${nf1.format(v / 1_000_000)} M€`;
  if (compact && Math.abs(v) >= 10_000) return `${nf0.format(v / 1_000)} k€`;
  return `${nf0.format(v)} €`;
}

export const pct = (v: number | null | undefined, digits = 0) =>
  v == null ? "–" : `${new Intl.NumberFormat("fr-FR", { maximumFractionDigits: digits }).format(v * 100)} %`;

export function hours(h: number | null | undefined): string {
  if (h == null || Number.isNaN(h)) return "–";
  const a = Math.abs(h);
  const sign = h < 0 ? "−" : "";
  if (a >= 48) return `${sign}${nf1.format(a / 24)} j`;
  return `${sign}${nf0.format(a)} h`;
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleString("fr-FR", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function timeOnly(iso: string | null | undefined): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export const RISK_LABEL = { normal: "Normal", elevated: "Sous surveillance", critical: "Critique" } as const;

export const STATUS_LABEL: Record<string, string> = {
  investigating: "Enquête en cours",
  awaiting_approval: "À valider",
  executed: "Action exécutée",
  rejected: "Rejeté",
  monitoring: "Surveillance",
  failed: "Échec",
};
