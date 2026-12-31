import { CircleHelp, Globe, Search } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

const WEBSITE = {
  label: "Website",
  icon: Globe,
  className: "bg-emerald-500/15 text-emerald-600 dark:text-emerald-500 border-emerald-500/30",
};
const NONE = {
  label: "No source",
  icon: CircleHelp,
  className: "bg-amber-500/15 text-amber-600 dark:text-amber-500 border-amber-500/30",
};
const SOURCES: Record<string, typeof WEBSITE> = {
  direct_fetch: WEBSITE,
  jina_reader: WEBSITE,
  compound_beta: WEBSITE,
  web_search: {
    label: "Web search",
    icon: Search,
    className: "bg-blue-500/15 text-blue-600 dark:text-blue-500 border-blue-500/30",
  },
  name_location: NONE,
  none: NONE,
};

/** Where the facts about a company came from. Nothing until it is processed. */
export function UrlSourceBadge({ source }: { source: string | null }) {
  if (!source) return <span className="text-xs text-muted-foreground">—</span>;
  const config = SOURCES[source] ?? NONE;
  return (
    <Badge variant="outline" className={cn("gap-1 font-normal", config.className)}>
      <config.icon className="size-3" />
      {config.label}
    </Badge>
  );
}
