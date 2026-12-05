"use client";

import { Empty, PageHeader, Panel, Stat } from "@/components/ui";
import { usePoll } from "@/lib/api";
import { hours, money, num, pct } from "@/lib/format";

interface Tenant {
  tenant_id: string;
  name: string;
  industry: string;
  currency: string;
  timezone: string;
  risk: { sla_breach_hours: number; alert_threshold: number; approval_required_above: number };
  plants: { id: string; name: string; line_stop_cost_per_hour: number }[];
  warehouses: { id: string; name: string }[];
  skus: { sku: string; name: string; unit_cost: number; criticality: string }[];
  carriers: { id: string; name: string; reliability: number }[];
  customers: { id: string; name: string; plant: string; penalty_per_day: number; service_level: number }[];
}

interface InventoryRow {
  site_id: string;
  site_name: string;
  sku: string;
  sku_name: string;
  on_hand: number;
  daily_consumption: number;
  inbound_qty: number;
  coverage_h: number | null;
  is_plant: boolean;
}

const COVER_MAX_H = 240;

function Coverage({ h }: { h: number | null }) {
  if (h == null) return <span className="text-[12px] text-ink-3">Stock tampon</span>;
  const tone = h < 24 ? "var(--crit)" : h < 72 ? "var(--warn)" : "var(--ok)";
  const label = h < 24 ? "Moins d'un jour" : h < 72 ? "Moins de trois jours" : "Confortable";
  return (
    <div className="flex items-center gap-3">
      <span className="relative h-2 w-[120px] rounded-full bg-surface-2" aria-hidden>
        <span className="absolute inset-y-0 left-0 rounded-full" style={{ width: `${Math.min(1, h / COVER_MAX_H) * 100}%`, background: tone }} />
      </span>
      <span className="readout w-[52px] text-right">{hours(h)}</span>
      <span className={`text-[12px] ${h < 72 ? "font-medium text-ink" : "text-ink-3"}`}>{label}</span>
    </div>
  );
}

export default function CompanyPage() {
  const { data: t, error } = usePoll<Tenant>("/api/tenant", 0);
  const { data: inv } = usePoll<InventoryRow[]>("/api/inventory", 10000);
  // Lowest coverage first: the parts about to run out are what the reader looks for.
  const plants = (inv ?? [])
    .filter((r) => r.is_plant)
    .sort((a, b) => (a.coverage_h ?? Infinity) - (b.coverage_h ?? Infinity));
  const shortRows = plants.filter((r) => r.coverage_h != null && r.coverage_h < 24);
  const short = shortRows.length;

  return (
    <div className="min-h-dvh">
      <PageHeader
        title={t ? t.name : "Entreprise"}
        lead={
          t
            ? `${t.industry}. Tout ce qui est propre à l'entreprise (usines, stocks, transporteurs, clients, coûts et règles de validation) vit dans un seul fichier de configuration : une autre entreprise s'installe en écrivant le sien.`
            : undefined
        }
      />
      {!t && error && (
        <div className="p-8">
          <Empty title="L'API ne répond pas">{error}</Empty>
        </div>
      )}
      {t && (
        <div className="space-y-4 px-4 py-5 md:px-8">
          <Panel title="Règles de décision">
            <div className="grid grid-cols-2 gap-6 sm:grid-cols-4">
              <Stat label="Rupture de SLA au-delà de" value={hours(t.risk.sla_breach_hours)} />
              <Stat label="Agents mobilisés au-delà de" value={pct(t.risk.alert_threshold)} sub="de probabilité de rupture" />
              <Stat label="Validation humaine au-delà de" value={money(t.risk.approval_required_above)} sub="de dépense engagée" />
              <Stat label="Articles sous un jour de stock" value={num(short)} tone={short ? "crit" : "ok"} sub={`sur ${plants.length} articles suivis en usine`} />
            </div>
            {short > 0 && (
              <div className="mt-4 rounded-[8px] border border-crit/40 bg-crit-wash px-3 py-2.5 text-[13px]">
                <p className="font-medium text-crit-ink">Stock de moins d&apos;un jour :</p>
                <ul className="mt-1 space-y-0.5 text-ink">
                  {shortRows.map((r) => (
                    <li key={`${r.site_id}-${r.sku}`}>
                      {r.site_name}, {r.sku_name} : <span className="readout">{hours(r.coverage_h)}</span> de production couverte
                      {r.inbound_qty > 0 ? `, ${num(r.inbound_qty)} unités en mer` : ", rien en mer"}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </Panel>

          <Panel title="Couverture de stock des usines" pad={false} aside="Heures de production couvertes par le stock présent">
            {plants.length ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[720px] text-left text-[13px]">
                  <thead className="border-b border-rule text-[12px] text-ink-3">
                    <tr>
                      <th className="px-4 py-2 font-medium">Usine</th>
                      <th className="px-3 py-2 font-medium">Article</th>
                      <th className="px-3 py-2 text-right font-medium">En stock</th>
                      <th className="px-3 py-2 text-right font-medium">Consommation par jour</th>
                      <th className="px-3 py-2 text-right font-medium">En mer</th>
                      <th className="px-4 py-2 font-medium">Couverture</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-rule">
                    {plants.map((r) => (
                      <tr key={`${r.site_id}-${r.sku}`} className={r.coverage_h != null && r.coverage_h < 24 ? "bg-crit-wash" : undefined}>
                        <td className="px-4 py-2">{r.site_name}</td>
                        <td className="px-3 py-2">{r.sku_name}</td>
                        <td className="readout px-3 py-2 text-right">{num(r.on_hand)}</td>
                        <td className="readout px-3 py-2 text-right">{num(r.daily_consumption)}</td>
                        <td className="readout px-3 py-2 text-right text-ink-2">{num(r.inbound_qty)}</td>
                        <td className="px-4 py-2">
                          <Coverage h={r.coverage_h} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty title="Stocks pas encore reçus">Le simulateur ERP publie un instantané au démarrage, puis chaque changement en CDC.</Empty>
            )}
          </Panel>

          <div className="grid gap-4 lg:grid-cols-2">
            <Panel title="Usines" pad={false}>
              <ul className="divide-y divide-rule">
                {t.plants.map((p) => (
                  <li key={p.id} className="flex items-center justify-between px-4 py-2.5 text-[13px]">
                    <span>{p.name}</span>
                    <span className="text-ink-2">
                      Arrêt de ligne <span className="readout text-ink">{money(p.line_stop_cost_per_hour)}</span> par heure
                    </span>
                  </li>
                ))}
              </ul>
            </Panel>
            <Panel title="Clients" pad={false}>
              <ul className="divide-y divide-rule">
                {t.customers.map((c) => (
                  <li key={c.id} className="flex items-center justify-between px-4 py-2.5 text-[13px]">
                    <span>{c.name}</span>
                    <span className="text-ink-2">
                      Pénalité <span className="readout text-ink">{money(c.penalty_per_day)}</span> par jour, service {pct(c.service_level)}
                    </span>
                  </li>
                ))}
              </ul>
            </Panel>
            <Panel title="Transporteurs maritimes" pad={false}>
              <ul className="divide-y divide-rule">
                {t.carriers.map((c) => (
                  <li key={c.id} className="flex items-center justify-between px-4 py-2.5 text-[13px]">
                    <span>{c.name}</span>
                    <span className="text-ink-2">
                      Fiabilité historique <span className="readout text-ink">{pct(c.reliability)}</span>
                    </span>
                  </li>
                ))}
              </ul>
            </Panel>
            <Panel title="Entrepôts de secours" pad={false}>
              <ul className="divide-y divide-rule">
                {t.warehouses.map((w) => (
                  <li key={w.id} className="px-4 py-2.5 text-[13px]">
                    {w.name}
                  </li>
                ))}
              </ul>
            </Panel>
          </div>

          <Panel title="Articles suivis" pad={false}>
            <table className="w-full text-left text-[13px]">
              <thead className="border-b border-rule text-[12px] text-ink-3">
                <tr>
                  <th className="px-4 py-2 font-medium">Article</th>
                  <th className="px-3 py-2 font-medium">Référence</th>
                  <th className="px-3 py-2 text-right font-medium">Coût unitaire</th>
                  <th className="px-4 py-2 font-medium">Criticité</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-rule">
                {t.skus.map((s) => (
                  <tr key={s.sku}>
                    <td className="px-4 py-2">{s.name}</td>
                    <td className="px-3 py-2 text-ink-2">{s.sku}</td>
                    <td className="readout px-3 py-2 text-right">{money(s.unit_cost)}</td>
                    <td className="px-4 py-2 text-ink-2">{{ high: "Haute", medium: "Moyenne", low: "Faible" }[s.criticality] ?? s.criticality}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Panel>

          <p className="max-w-3xl text-[12.5px] text-ink-3">
            Configuration chargée depuis <code>config/tenants/{t.tenant_id}.yaml</code>, fuseau {t.timezone}, devise {t.currency}. Pour une autre
            entreprise : copier ce fichier, l&apos;adapter, puis définir <code>TOWER_TENANT</code>.
          </p>
        </div>
      )}
    </div>
  );
}
