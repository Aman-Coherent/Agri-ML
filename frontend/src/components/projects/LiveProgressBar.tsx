"use client";

import { useEffect, useState } from "react";
import { Clock } from "lucide-react";

import { Progress } from "@/components/ui/progress";
import type { Job } from "@/lib/api";
import type { JobProgress } from "@/store/jobStore";

const STATUS_TEXT: Record<string, string> = {
  PENDING: "Waiting to start",
  QUEUED: "Waiting to start",
  RUNNING: "Running",
  PAUSED: "Paused",
  COMPLETED: "Finished",
  FAILED: "Stopped by an error",
  CANCELLED: "Stopped",
};

// Speed is measured over this much recent time.
const WINDOW_MS = 10 * 60_000;

function duration(ms: number): string {
  const minutes = Math.max(1, Math.round(ms / 60_000));
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} hours` : `${Math.round(hours / 24)} days`;
}

/** How long the rest takes, from what was finished in the last minutes of
 * THIS page view - not from companies finished in earlier runs. */
function useTimeLeft(processed: number, remaining: number, isRunning: boolean): string | null {
  const [samples, setSamples] = useState<{ at: number; processed: number }[]>([]);
  useEffect(() => {
    if (!isRunning) return;
    const add = () => {
      const at = Date.now();
      setSamples((old) => [...old.filter((s) => at - s.at < WINDOW_MS && s.processed <= processed), { at, processed }]);
    };
    const first = setTimeout(add, 0);
    const timer = setInterval(add, 10_000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, [processed, isRunning]);

  if (!isRunning || samples.length < 2) return null;
  const first = samples[0];
  const last = samples[samples.length - 1];
  const finished = last.processed - first.processed;
  const elapsed = last.at - first.at;
  if (elapsed < 30_000 || finished < 5 || remaining <= 0) return null;
  return duration((elapsed / finished) * remaining);
}

export function LiveProgressBar({ job, progress }: { job: Job; progress: JobProgress | undefined }) {
  const isRunning = job.status === "RUNNING";
  const { done, failed, total } = progress ?? job;
  const needsSource = (progress ?? job).needs_source ?? 0;
  const processed = done + failed + needsSource;
  const percent = total ? Math.floor((processed / total) * 1000) / 10 : 0;
  const timeLeft = useTimeLeft(processed, total - processed, isRunning);

  return (
    <div className="space-y-3 rounded-lg border p-4">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 text-sm">
        <span className="font-medium">
          {STATUS_TEXT[job.status] ?? job.status}: {processed.toLocaleString()} of {total.toLocaleString()} companies
        </span>
        <span className="text-muted-foreground tabular-nums">
          {percent}%{timeLeft && !job.note ? ` · about ${timeLeft} left at this speed` : ""}
        </span>
      </div>
      <Progress value={percent} className="h-2.5" />
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs tabular-nums">
        <span className="text-emerald-600 dark:text-emerald-500">{done.toLocaleString()} done</span>
        <span className="text-amber-600 dark:text-amber-500">{needsSource.toLocaleString()} need a source</span>
        <span className={failed ? "text-red-600 dark:text-red-500" : "text-muted-foreground"}>
          {failed.toLocaleString()} failed
        </span>
      </div>
      {isRunning && !job.note && timeLeft?.includes("day") && (
        <p className="text-xs text-muted-foreground">
          Free AI keys have a daily limit, so a list this long usually takes longer than this.
        </p>
      )}
      {isRunning && job.note && (
        <p role="status" className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/10 p-3 text-sm">
          <Clock className="mt-0.5 size-4 shrink-0 text-amber-600 dark:text-amber-500" />
          {job.note}
        </p>
      )}
      {job.status === "FAILED" && job.error_message && (
        <p role="alert" className="rounded-md border border-red-500/30 bg-red-500/10 p-3 text-sm break-words">
          {job.error_message}
        </p>
      )}
    </div>
  );
}
