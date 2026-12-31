"use client";

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ExternalLink, Loader2, Search } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { UrlSourceBadge } from "@/components/projects/UrlSourceBadge";
import { useCompanyTable } from "@/hooks/useCompanyTable";
import { api, type Company, type CompanyFilter, type CompanyProduct, type CompanyStatus } from "@/lib/api";
import { cn } from "@/lib/utils";

const STATUS: Record<CompanyStatus, { label: string; dot: string }> = {
  pending: { label: "Waiting", dot: "bg-muted-foreground/40" },
  done: { label: "Done", dot: "bg-emerald-500" },
  needs_source: { label: "Needs source", dot: "bg-amber-500" },
  failed: { label: "Failed", dot: "bg-red-500" },
};

interface Props {
  projectId: string;
  token: string | null;
  counts: Record<CompanyStatus, number>;
  isDescription: boolean; // Description Finder project: description column, no products
}

export function CompanyTable({ projectId, token, counts, isDescription }: Props) {
  const [filter, setFilter] = useState<CompanyFilter | undefined>();
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<Company | null>(null);

  // Search when the user stops typing.
  useEffect(() => {
    const timer = setTimeout(() => setSearch(typed.trim()), 400);
    return () => clearTimeout(timer);
  }, [typed]);

  const { parentRef, rows, total, virtualizer, virtualItems, isLoading, error } = useCompanyTable(
    projectId, token, filter, search
  );

  const filters: { key: CompanyFilter | undefined; label: string; count?: number }[] = [
    { key: undefined, label: "All", count: counts.pending + counts.done + counts.needs_source + counts.failed },
    { key: "done", label: "Done", count: counts.done },
    ...(isDescription ? [] : [{ key: "no_products" as const, label: "Done, no products" }]),
    { key: "needs_source", label: "Needs source", count: counts.needs_source },
    { key: "failed", label: "Failed", count: counts.failed },
    { key: "pending", label: "Waiting", count: counts.pending },
  ];

  return (
    <section aria-label="Companies" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Show">
          {filters.map((f) => (
            <button
              key={f.label}
              type="button"
              aria-pressed={filter === f.key}
              onClick={() => setFilter(f.key)}
              className={cn(
                "rounded-full border px-3 py-1 text-xs transition-colors",
                filter === f.key ? "border-primary bg-primary text-primary-foreground" : "text-muted-foreground hover:bg-muted"
              )}
            >
              {f.label}
              {f.count !== undefined && <span className="ml-1 tabular-nums">({f.count.toLocaleString()})</span>}
            </button>
          ))}
        </div>
        <div className="relative w-full sm:w-64">
          <Search className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="search"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="Company name or Lead ID"
            aria-label="Search companies"
            className="h-8 pl-8 text-sm"
          />
        </div>
      </div>

      <div className="overflow-hidden rounded-lg border">
        {isLoading ? (
          <div className="flex items-center justify-center py-16 text-muted-foreground">
            <Loader2 className="size-5 animate-spin" />
          </div>
        ) : error ? (
          <p role="alert" className="py-16 text-center text-sm text-red-600 dark:text-red-500">
            The companies could not be loaded: {error.message}
          </p>
        ) : rows.length === 0 ? (
          <p className="py-16 text-center text-sm text-muted-foreground">
            {search ? `Nothing found for "${search}".` : filter ? "No companies here." : "No companies yet. Upload a CSV file to start."}
          </p>
        ) : (
          // One scroll area for header and rows, so the columns also stay in
          // line when a narrow screen scrolls sideways.
          <div ref={parentRef} className="h-[560px] overflow-auto">
            <div className="min-w-[860px]">
              <div className="sticky top-0 z-10 flex items-center border-b bg-muted px-3 py-2 text-xs font-medium text-muted-foreground">
                <div className="w-28 shrink-0">Lead ID</div>
                <div className="w-56 shrink-0">Company</div>
                <div className="w-32 shrink-0">Status</div>
                <div className="w-32 shrink-0">Source</div>
                <div className="flex-1">{isDescription ? "Description" : filter === "failed" ? "Why it failed" : "Entity: roles"}</div>
                {!isDescription && <div className="w-20 shrink-0 text-right">Products</div>}
              </div>
              <div style={{ height: virtualizer.getTotalSize(), position: "relative" }}>
                {virtualItems.map((item) => {
                  const company = rows[item.index];
                  const position = { position: "absolute", top: 0, left: 0, width: "100%", height: item.size, transform: `translateY(${item.start}px)` } as const;
                  if (!company) {
                    return (
                      <div key={item.key} style={position} className="flex items-center justify-center text-xs text-muted-foreground">
                        Loading more...
                      </div>
                    );
                  }
                  return (
                    <CompanyRow key={item.key} style={position} company={company} isDescription={isDescription} onOpen={() => setSelected(company)} />
                  );
                })}
              </div>
            </div>
          </div>
        )}
        <div className="border-t px-3 py-2 text-xs text-muted-foreground">
          {total.toLocaleString()} {total === 1 ? "company" : "companies"}
        </div>
      </div>

      <CompanyDetailSheet company={selected} token={token} isDescription={isDescription} onClose={() => setSelected(null)} />
    </section>
  );
}

function CompanyRow({
  company,
  style,
  isDescription,
  onOpen,
}: {
  company: Company;
  style: React.CSSProperties;
  isDescription: boolean;
  onOpen: () => void;
}) {
  const text = company.status === "failed" ? company.error_message : isDescription ? company.description : company.display_label;
  return (
    <button type="button" style={style} onClick={onOpen} className="flex items-center border-b px-3 text-left hover:bg-muted/40 focus-visible:bg-muted">
      <span className="w-28 shrink-0 truncate pr-2 font-mono text-xs text-muted-foreground">{company.native_id || "—"}</span>
      <span className="w-56 shrink-0 pr-2">
        <span className="block truncate text-sm font-medium">{company.company_name}</span>
        <span className="block truncate text-xs text-muted-foreground">{company.location}</span>
      </span>
      <span className="flex w-32 shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
        <span className={cn("size-2 shrink-0 rounded-full", STATUS[company.status].dot)} />
        {STATUS[company.status].label}
      </span>
      <span className="w-32 shrink-0">
        <UrlSourceBadge source={company.status === "pending" ? null : company.url_read_source} />
      </span>
      <span className={cn("min-w-0 flex-1 truncate pr-2 text-xs", company.status === "failed" && "text-red-600 dark:text-red-500")} title={text ?? undefined}>
        {text || <span className="text-muted-foreground">{company.status === "done" ? "no role from your list" : "—"}</span>}
      </span>
      {!isDescription && <span className="w-20 shrink-0 text-right text-xs tabular-nums text-muted-foreground">{company.products_count}</span>}
    </button>
  );
}

/** Only real web addresses become links (a page can't smuggle in "javascript:"). */
function PageLink({ url, children }: { url: string | null; children?: React.ReactNode }) {
  if (!url || !/^https?:\/\//i.test(url)) return url ? <span className="break-all">{url}</span> : null;
  return (
    <a href={url} target="_blank" rel="noopener noreferrer nofollow" className="inline-flex max-w-full items-center gap-1 underline underline-offset-2 hover:text-foreground">
      <span className="truncate">{children ?? url.replace(/^https?:\/\/(www\.)?/i, "").replace(/\/$/, "")}</span>
      <ExternalLink className="size-3 shrink-0" />
    </a>
  );
}

function CompanyDetailSheet({
  company,
  token,
  isDescription,
  onClose,
}: {
  company: Company | null;
  token: string | null;
  isDescription: boolean;
  onClose: () => void;
}) {
  const wantsProducts = !!company && !isDescription && company.status === "done";
  const { data, isLoading, error } = useQuery({
    queryKey: ["company-products", company?.id],
    queryFn: () => api.getCompanyProducts(token as string, company!.id),
    enabled: wantsProducts && !!token,
  });
  const products = data?.products ?? [];

  return (
    <Sheet open={!!company} onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-xl">
        <SheetHeader>
          <SheetTitle className="pr-6 break-words">{company?.company_name}</SheetTitle>
          <SheetDescription>
            {[company?.native_id && `Lead ID ${company.native_id}`, company?.location].filter(Boolean).join(" · ")}
          </SheetDescription>
        </SheetHeader>

        {company && (
          <div className="space-y-5 px-4 pb-6">
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <UrlSourceBadge source={company.status === "pending" ? null : company.url_read_source} />
              {company.status === "done" && company.confidence_level && (
                <Badge variant="outline" className="font-normal">{company.confidence_level} confidence</Badge>
              )}
              <PageLink url={company.source_url ?? company.url} />
            </div>

            {company.status === "needs_source" && (
              <p className="rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-sm">
                No page was found that is surely about this company, so nothing is claimed about it. Add or correct its
                website in your file, or use &quot;Try again&quot; on another day.
              </p>
            )}
            {company.status === "failed" && company.error_message && (
              <p className="rounded-md border border-red-500/30 bg-red-500/10 p-3 text-sm break-words">{company.error_message}</p>
            )}

            {company.description && (
              <div>
                <h3 className="mb-1 text-xs font-medium text-muted-foreground">Description</h3>
                <p className="text-sm">{company.description}</p>
              </div>
            )}

            {!isDescription && company.status === "done" && (
              <div>
                <h3 className="mb-1 text-xs font-medium text-muted-foreground">Entities and roles</h3>
                <p className="text-sm">{company.display_label || "No role from your list fits this company."}</p>
              </div>
            )}

            {wantsProducts && (
              <div>
                <h3 className="mb-2 text-xs font-medium text-muted-foreground">Products and services ({products.length})</h3>
                {isLoading ? (
                  <Loader2 className="size-4 animate-spin text-muted-foreground" />
                ) : error ? (
                  <p role="alert" className="text-sm text-red-600 dark:text-red-500">They could not be loaded: {error.message}</p>
                ) : products.length === 0 ? (
                  <p className="text-sm text-muted-foreground">The source doesn&apos;t name any product or service.</p>
                ) : (
                  <div className="space-y-3">
                    {groupByRole(products).map((group) => (
                      <ProductGroup key={group.title} {...group} />
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}

function ProductGroup({ title, hint, items }: { title: string; hint: string; items: CompanyProduct[] }) {
  return (
    <div className="rounded-md border">
      <div className="border-b bg-muted/40 px-3 py-2">
        <span className="text-sm font-medium">{title}</span>
        {hint && <span className="ml-2 text-xs text-muted-foreground">{hint}</span>}
      </div>
      <ul className="divide-y">
        {items.map((p) => (
          <li key={p.name} className="px-3 py-2">
            <div className="flex items-start justify-between gap-2">
              <span className="text-sm">{p.name}</span>
              <Badge variant="secondary" className="shrink-0 text-xs font-normal">{p.kind}</Badge>
            </div>
            {p.proof_text && <p className="mt-0.5 line-clamp-2 text-xs text-muted-foreground" title={p.proof_text}>&ldquo;{p.proof_text}&rdquo;</p>}
            {p.proof_url && (
              <p className="mt-0.5 truncate text-xs text-muted-foreground"><PageLink url={p.proof_url} /></p>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function groupByRole(products: CompanyProduct[]) {
  const groups = new Map<string, { title: string; hint: string; items: CompanyProduct[] }>();
  for (const p of products) {
    const key = `${p.entity}|${p.role}`;
    const group = groups.get(key) ?? {
      title: p.role || "Other products and services",
      hint: [p.entity, p.business_types].filter(Boolean).join(" · "),
      items: [],
    };
    group.items.push(p);
    groups.set(key, group);
  }
  return [...groups.values()];
}
