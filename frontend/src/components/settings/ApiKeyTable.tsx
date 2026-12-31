"use client";

import { useState } from "react";
import { formatDistanceToNow } from "date-fns";
import { CheckCircle2, Trash2, XCircle } from "lucide-react";
import { toast } from "sonner";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { api, type ApiKey, type KeyUsage } from "@/lib/api";

function formatNumber(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return n.toLocaleString();
}

function UsageCell({ usage }: { usage: KeyUsage | undefined }) {
  if (!usage || usage.models.length === 0) {
    return <span className="text-xs text-muted-foreground">Not used yet</span>;
  }

  return (
    <Tooltip>
      <TooltipTrigger className="cursor-default text-left">
        <p className="text-sm font-medium tabular-nums">
          {formatNumber(usage.requests_today)} req &middot; {formatNumber(usage.tokens_today)} tok
        </p>
        <p className="text-xs text-muted-foreground">today, across {usage.models.length} models</p>
      </TooltipTrigger>
      <TooltipContent side="left" className="max-w-none">
        <div className="space-y-1">
          {usage.models.map((m) => (
            <div key={m.tag} className="flex items-center justify-between gap-4 text-xs">
              <span className="font-mono">{m.tag}</span>
              <span className="tabular-nums">
                {m.requests_today}
                {m.limit_requests_per_day ? `/${m.limit_requests_per_day}` : ""} req &middot;{" "}
                {formatNumber(m.tokens_today)}
                {m.limit_tokens_per_day ? `/${formatNumber(m.limit_tokens_per_day)}` : ""} tok
              </span>
            </div>
          ))}
        </div>
      </TooltipContent>
    </Tooltip>
  );
}

function RemainingCell({ usage }: { usage: KeyUsage | undefined }) {
  if (!usage) return <span className="text-xs text-muted-foreground">&mdash;</span>;

  const tracked = usage.models.filter((m) => m.limit_requests_per_day != null || m.limit_tokens_per_day != null);
  if (tracked.length === 0) {
    return <span className="text-xs text-muted-foreground">Not told by provider</span>;
  }

  // Whichever model is closest to being exhausted is the most useful single
  // number to surface at a glance - the full per-model breakdown is one
  // hover away via UsageCell's tooltip.
  const tightest = tracked.reduce((worst, m) => {
    const worstFrac = worst.limit_requests_per_day ? (worst.remaining_requests_today ?? 0) / worst.limit_requests_per_day : 1;
    const currentFrac = m.limit_requests_per_day ? (m.remaining_requests_today ?? 0) / m.limit_requests_per_day : 1;
    return currentFrac < worstFrac ? m : worst;
  });

  const pct = tightest.limit_requests_per_day
    ? Math.round(((tightest.remaining_requests_today ?? 0) / tightest.limit_requests_per_day) * 100)
    : null;

  return (
    <div className="text-xs">
      <p className={pct !== null && pct < 20 ? "font-medium text-destructive" : "font-medium"}>
        {tightest.remaining_requests_today ?? "—"}/{tightest.limit_requests_per_day ?? "—"} req left
      </p>
      <p className="text-muted-foreground font-mono">{tightest.tag}</p>
    </div>
  );
}

/** What the provider said when the key was last tried. */
function WorksCell({ apiKey }: { apiKey: ApiKey }) {
  if (apiKey.problem) {
    return (
      <p className="flex max-w-60 items-start gap-1.5 text-xs whitespace-normal text-red-600 dark:text-red-500">
        <XCircle className="mt-0.5 size-3.5 shrink-0" /> {apiKey.problem}
      </p>
    );
  }
  if (!apiKey.checked_at) return <span className="text-xs text-muted-foreground">Not checked</span>;
  return (
    <span className="flex items-center gap-1.5 text-xs text-emerald-600 dark:text-emerald-500">
      <CheckCircle2 className="size-3.5" /> Works
    </span>
  );
}

export function ApiKeyTable({
  keys,
  usage,
  token,
  onChanged,
}: {
  keys: ApiKey[];
  usage?: KeyUsage[];
  token: string | null;
  onChanged: () => void;
}) {
  const [toDelete, setToDelete] = useState<ApiKey | null>(null);

  async function run(action: (token: string) => Promise<unknown>, done?: string) {
    if (!token) return;
    try {
      await action(token);
      if (done) toast.success(done);
    } catch (err) {
      toast.error((err as Error).message || "That did not work. Please try again.");
    }
    onChanged();
  }

  if (keys.length === 0) {
    return (
      <p className="rounded-lg border border-dashed py-10 text-center text-sm text-muted-foreground">
        No API keys yet. Add one to start.
      </p>
    );
  }

  const usageByRef = new Map((usage ?? []).map((u) => [u.key_ref, u]));

  return (
    <>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Provider</TableHead>
            <TableHead>Name</TableHead>
            <TableHead>Works?</TableHead>
            <TableHead>Used today</TableHead>
            <TableHead>Left today</TableHead>
            <TableHead>Added</TableHead>
            <TableHead>In use</TableHead>
            <TableHead className="text-right">Delete</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {keys.map((key) => {
            const keyUsage = usageByRef.get(`user-${key.id}`);
            return (
              <TableRow key={key.id}>
                <TableCell>
                  <Badge variant="outline" className="font-normal capitalize">{key.provider}</Badge>
                </TableCell>
                <TableCell>
                  <p className="font-medium">{key.label}</p>
                  <p className="font-mono text-xs text-muted-foreground">{key.masked_key}</p>
                </TableCell>
                <TableCell><WorksCell apiKey={key} /></TableCell>
                <TableCell><UsageCell usage={keyUsage} /></TableCell>
                <TableCell><RemainingCell usage={keyUsage} /></TableCell>
                <TableCell className="text-xs text-muted-foreground">
                  {formatDistanceToNow(new Date(key.created_at), { addSuffix: true })}
                </TableCell>
                <TableCell>
                  <Switch
                    checked={key.is_active}
                    aria-label={`Use ${key.label}`}
                    onCheckedChange={() => run((t) => api.toggleApiKey(t, key.id))}
                  />
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="icon"
                    className="size-8 text-muted-foreground hover:text-destructive"
                    aria-label={`Delete ${key.label}`}
                    onClick={() => setToDelete(key)}
                  >
                    <Trash2 className="size-4" />
                  </Button>
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>

      <AlertDialog open={!!toDelete} onOpenChange={(open) => !open && setToDelete(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete the key &quot;{toDelete?.label}&quot;?</AlertDialogTitle>
            <AlertDialogDescription>
              It is removed from this app and can&apos;t be brought back. You would have to paste it again. To only pause it,
              use the &quot;In use&quot; switch.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-white hover:bg-destructive/90"
              onClick={() => {
                const key = toDelete!;
                setToDelete(null);
                run((t) => api.deleteApiKey(t, key.id), "Key deleted");
              }}
            >
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
