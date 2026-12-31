"use client";

import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Info, Loader2, RefreshCw } from "lucide-react";
import { toast } from "sonner";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { AddKeyDialog } from "@/components/settings/AddKeyDialog";
import { ApiKeyTable } from "@/components/settings/ApiKeyTable";
import { UsageOverview } from "@/components/settings/UsageOverview";
import { useBackendToken } from "@/hooks/useBackendToken";
import { api } from "@/lib/api";

export default function SettingsPage() {
  const { data: token } = useBackendToken();
  const queryClient = useQueryClient();
  const [isChecking, setIsChecking] = useState(false);

  const { data: keys, isLoading } = useQuery({
    queryKey: ["api-keys"],
    queryFn: () => api.listApiKeys(token as string),
    enabled: !!token,
  });

  const { data: usage } = useQuery({
    queryKey: ["api-key-usage"],
    queryFn: () => api.getKeyUsage(token as string),
    enabled: !!token,
    refetchInterval: 30_000, // informational, not job-critical - a light poll is enough
  });

  const { data: usageSummary, isLoading: isSummaryLoading } = useQuery({
    queryKey: ["api-key-usage-summary"],
    queryFn: () => api.getUsageSummary(token as string),
    enabled: !!token,
    refetchInterval: 30_000,
  });

  function refetchKeys() {
    queryClient.invalidateQueries({ queryKey: ["api-keys"] });
    queryClient.invalidateQueries({ queryKey: ["api-key-usage"] });
    queryClient.invalidateQueries({ queryKey: ["api-key-usage-summary"] });
  }

  async function checkKeys() {
    setIsChecking(true);
    try {
      const checked = await api.checkApiKeys(token as string);
      const tried = checked.filter((k) => k.is_active && k.checked_at);
      const refused = tried.filter((k) => k.problem).length;
      if (refused) toast.warning(`${refused} of ${tried.length} keys don't work. The reason is in the table.`);
      else toast.success(`All ${tried.length} checked keys work.`);
    } catch (err) {
      toast.error((err as Error).message || "The keys could not be checked.");
    } finally {
      setIsChecking(false);
      refetchKeys();
    }
  }

  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Settings</h1>
        <p className="text-sm text-muted-foreground mt-1">
          The AI keys this app works with.
        </p>
      </div>

      <Alert>
        <Info className="size-4" />
        <AlertTitle>Which keys do I need?</AlertTitle>
        <AlertDescription>
          One working Groq or Mistral key is enough to run jobs. Groq is also needed for the web search (companies
          without a website). Mistral&apos;s free plan no longer includes API use, so its keys need a paid plan. A
          Jina key is optional and helps with websites that are hard to open.
        </AlertDescription>
      </Alert>

      <UsageOverview summary={usageSummary} isLoading={isSummaryLoading} />

      <Card>
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3 space-y-0">
          <div>
            <CardTitle>API keys</CardTitle>
            <CardDescription>Stored encrypted on this PC. They are tried again before every run.</CardDescription>
          </div>
          <div className="flex flex-wrap justify-end gap-2">
            <Button size="sm" variant="outline" onClick={checkKeys} disabled={!token || isChecking || !keys?.length}>
              {isChecking ? <Loader2 className="mr-1.5 size-4 animate-spin" /> : <RefreshCw className="mr-1.5 size-4" />}
              Check keys
            </Button>
            <AddKeyDialog token={token ?? null} onAdded={refetchKeys} />
          </div>
        </CardHeader>
        <CardContent>
          {isLoading ? (
            <p className="text-sm text-muted-foreground">Loading...</p>
          ) : (
            <ApiKeyTable keys={keys ?? []} usage={usage} token={token ?? null} onChanged={refetchKeys} />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
