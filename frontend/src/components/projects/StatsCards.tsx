import { CheckCircle2, CircleHelp, Package, Tags } from "lucide-react";

import type { ProjectStats } from "@/lib/api";

function percent(part: number, whole: number): string {
  return whole ? `${Math.round((part / whole) * 100)}% of processed companies` : "";
}

/** What was really found in the whole project, over all its runs. */
export function StatsCards({ stats }: { stats: ProjectStats | undefined }) {
  const n = (value: number | undefined) => (value === undefined ? "…" : value.toLocaleString());
  const processed = stats?.total_companies ?? 0;
  const cards = [
    {
      label: "Products & services",
      value: n(stats?.total_products),
      hint: stats && [
        `${n(stats.quoted_products)} with a saved proof`,
        stats.total_products > stats.quoted_products && `${n(stats.total_products - stats.quoted_products)} from older runs, not checked`,
        stats.hidden_products > 0 && `${n(stats.hidden_products)} guessed ones hidden`,
      ].filter(Boolean).join(" · "),
      icon: Package,
      color: "text-blue-500",
    },
    {
      label: "Companies with products",
      value: n(stats?.with_products),
      hint: percent(stats?.with_products ?? 0, processed),
      icon: CheckCircle2,
      color: "text-emerald-500",
    },
    {
      label: "Needs source",
      value: n(stats?.needs_source),
      hint: "no website or search result to trust",
      icon: CircleHelp,
      color: "text-amber-500",
    },
    {
      label: "No role from your list",
      value: n(stats?.no_listed_role),
      hint: "left blank instead of a wrong role",
      icon: Tags,
      color: "text-muted-foreground",
    },
  ];

  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
      {cards.map((c) => (
        <div key={c.label} className="rounded-lg border bg-card p-4">
          <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <c.icon className={`size-3.5 shrink-0 ${c.color}`} />
            {c.label}
          </div>
          <p className="mt-1.5 text-xl font-semibold tabular-nums">{c.value}</p>
          <p className="mt-0.5 text-xs text-muted-foreground">{c.hint}</p>
        </div>
      ))}
    </div>
  );
}
