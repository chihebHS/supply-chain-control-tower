import type { ReactNode } from "react";
import { AlertOctagon, AlertTriangle, CheckCircle2 } from "lucide-react";
import { RISK_LABEL, STATUS_LABEL } from "@/lib/format";
import type { IncidentSummary, RiskLevel } from "@/lib/api";

export function PageHeader({ title, lead, actions }: { title: string; lead?: string; actions?: ReactNode }) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-4 border-b border-rule bg-surface px-4 pt-6 pb-5 md:px-8">
      <div className="max-w-2xl">
        <h1 className="text-[26px] leading-tight font-semibold tracking-[-0.015em] text-ink" style={{ fontStretch: "108%" }}>
          {title}
        </h1>
        {lead && <p className="mt-1.5 text-[14px] leading-relaxed text-ink-2">{lead}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

export function Panel({
  title,
  aside,
  children,
  className = "",
  pad = true,
}: {
  title?: string;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
  pad?: boolean;
}) {
  return (
    <section className={`rounded-[10px] border border-rule bg-surface ${className}`}>
      {title && (
        <div className="flex items-center justify-between gap-3 border-b border-rule px-4 py-3">
          <h2 className="text-[14px] font-semibold text-ink">{title}</h2>
          {aside && <div className="text-[12px] text-ink-3">{aside}</div>}
        </div>
      )}
      <div className={pad ? "p-4" : ""}>{children}</div>
    </section>
  );
}

const RISK_STYLE: Record<RiskLevel, { cls: string; Icon: typeof CheckCircle2 }> = {
  normal: { cls: "bg-ok-wash text-ok", Icon: CheckCircle2 },
  elevated: { cls: "bg-warn-wash text-warn-ink", Icon: AlertTriangle },
  critical: { cls: "bg-crit-wash text-crit-ink", Icon: AlertOctagon },
};

export function RiskBadge({ level, p }: { level: RiskLevel; p?: number }) {
  const { cls, Icon } = RISK_STYLE[level];
  return (
    <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[12px] font-medium whitespace-nowrap ${cls}`}>
      <Icon className="size-3.5" aria-hidden />
      {p != null ? `${Math.round(p * 100)} %` : RISK_LABEL[level]}
      {p != null && <span className="sr-only">{RISK_LABEL[level]}</span>}
    </span>
  );
}

export const riskColor = (level: RiskLevel | null | undefined) =>
  level === "critical" ? "var(--crit)" : level === "elevated" ? "var(--warn)" : "var(--ok)";

export function Button({
  children,
  onClick,
  variant = "primary",
  disabled,
  type = "button",
}: {
  children: ReactNode;
  onClick?: () => void;
  variant?: "primary" | "secondary" | "danger" | "ghost";
  disabled?: boolean;
  type?: "button" | "submit";
}) {
  const styles = {
    primary: "bg-sounding text-white hover:bg-sounding-ink",
    secondary: "border border-rule-strong bg-surface text-ink hover:bg-surface-2",
    danger: "border border-crit/30 bg-surface text-crit-ink hover:bg-crit-wash",
    ghost: "text-sounding-ink hover:bg-sounding-wash",
  }[variant];
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled}
      className={`inline-flex items-center justify-center gap-1.5 rounded-lg px-3.5 py-2 text-[13px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${styles}`}
    >
      {children}
    </button>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="px-6 py-10 text-center">
      <p className="text-[14px] font-medium text-ink">{title}</p>
      {children && <div className="mx-auto mt-1 max-w-md text-[13px] text-ink-2">{children}</div>}
    </div>
  );
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "crit" | "warn" | "ok" }) {
  const color = tone === "crit" ? "text-crit-ink" : tone === "warn" ? "text-warn-ink" : tone === "ok" ? "text-ok" : "text-ink";
  return (
    <div className="min-w-0">
      <div className="text-[12px] text-ink-3">{label}</div>
      <div className={`readout mt-0.5 text-[22px] leading-none font-semibold ${color}`}>{value}</div>
      {sub && <div className="mt-1 text-[12px] text-ink-3">{sub}</div>}
    </div>
  );
}

const STATUS_TONE: Record<IncidentSummary["status"], string> = {
  investigating: "bg-sounding-wash text-sounding-ink",
  awaiting_approval: "bg-warn-wash text-warn-ink",
  executed: "bg-ok-wash text-ok",
  rejected: "bg-surface-2 text-ink-2",
  monitoring: "bg-surface-2 text-ink-2",
  failed: "bg-crit-wash text-crit-ink",
};

export function StatusPill({ status }: { status: IncidentSummary["status"] }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[12px] font-medium whitespace-nowrap ${STATUS_TONE[status]}`}>
      {status === "investigating" && <span className="live-dot size-1.5 rounded-full bg-sounding" aria-hidden />}
      {STATUS_LABEL[status] ?? status}
    </span>
  );
}

