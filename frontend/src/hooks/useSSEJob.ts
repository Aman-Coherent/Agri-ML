"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { toast } from "sonner";

import { api } from "@/lib/api";
import { useJobStore, type JobProgress } from "@/store/jobStore";

const RECONNECT_DELAY_MS = 3000;
// A big job finishes many companies per second; the table and the totals
// don't need to be fetched again for each of them.
const REFRESH_EVERY_MS = 10_000;

/**
 * Follows one running job live. Reconnects by itself after a network drop or
 * a restart of the app, and catches up on what it missed.
 */
export function useSSEJob(jobId: string | null, projectId: string, token: string | null) {
  const queryClient = useQueryClient();
  const setProgress = useJobStore((s) => s.setProgress);

  useEffect(() => {
    if (!jobId || !token) return;

    let closed = false;
    let source: EventSource | null = null;
    let reconnect: ReturnType<typeof setTimeout> | undefined;
    let refresh: ReturnType<typeof setTimeout> | undefined;
    let lastSeq: number | null = null;

    const refreshAll = () => {
      for (const key of ["companies", "stats", "jobs"]) {
        queryClient.invalidateQueries({ queryKey: [key, projectId] });
      }
    };
    const refreshSoon = () => {
      refresh ??= setTimeout(() => {
        refresh = undefined;
        refreshAll();
      }, REFRESH_EVERY_MS);
    };

    const handle = (raw: MessageEvent) => {
      let event: string;
      let data: Record<string, unknown>;
      try {
        const payload = JSON.parse(raw.data);
        ({ event, data } = payload);
        lastSeq = payload.seq ?? lastSeq;
      } catch {
        return;
      }
      if (event === "progress") {
        setProgress(jobId, data as unknown as JobProgress);
      } else if (event === "company_done" || event === "company_failed") {
        refreshSoon();
      } else if (event === "status_change") {
        refreshAll();
      } else if (event === "complete") {
        refreshAll();
        queryClient.invalidateQueries({ queryKey: ["projects"] });
        toast.success("The run is finished.");
      } else if (event === "error") {
        refreshAll();
        toast.error((data.error as string) || "The run stopped because of an error.", { duration: 15_000 });
      }
    };

    const connect = async () => {
      try {
        const url = await api.streamUrl(token, jobId);
        if (closed) return;
        source = new EventSource(lastSeq === null ? url : `${url}&last_event_id=${lastSeq}`);
        for (const name of ["progress", "status_change", "company_done", "company_failed", "complete"]) {
          source.addEventListener(name, handle);
        }
        // "error" is both our own event (with data) and the browser's
        // "connection lost" (without).
        source.addEventListener("error", (e) => {
          if ((e as MessageEvent).data) return handle(e as MessageEvent);
          source?.close();
          retry();
        });
      } catch {
        retry();
      }
    };
    const retry = () => {
      if (!closed) reconnect = setTimeout(connect, RECONNECT_DELAY_MS);
    };

    connect();
    return () => {
      closed = true;
      source?.close();
      clearTimeout(reconnect);
      clearTimeout(refresh);
    };
  }, [jobId, projectId, token, queryClient, setProgress]);
}
