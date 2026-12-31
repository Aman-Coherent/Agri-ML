"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

import { api, type JobScope } from "@/lib/api";

/** Every button that starts or stops work on a project. */
export function useJobControl(token: string | null, projectId: string) {
  const queryClient = useQueryClient();

  const action = useMutation({
    mutationFn: async ({ run }: { run: (token: string) => Promise<unknown>; done: string }) => {
      if (!token) throw new Error("Please wait a moment, the page is still loading.");
      return run(token);
    },
    onSuccess: (_data, { done }) => toast.success(done),
    onError: (err: Error) => toast.error(err.message || "Something went wrong. Please try again."),
    onSettled: () => {
      for (const key of [["jobs", projectId], ["companies", projectId], ["stats", projectId], ["projects"]]) {
        queryClient.invalidateQueries({ queryKey: key });
      }
    },
  });

  const STARTED: Record<JobScope, string> = {
    pending: "Started. You can close this page, the work continues.",
    failed: "Trying the failed companies again.",
    needs_source: "Looking again for a source for these companies.",
  };

  return {
    isBusy: action.isPending,
    start: (what: JobScope) =>
      action.mutate({ run: (t) => api.createJob(t, { project_id: projectId, what }), done: STARTED[what] }),
    pause: (jobId: string) =>
      action.mutate({ run: (t) => api.pauseJob(t, jobId), done: "Pausing. Everything finished so far is saved." }),
    resume: (jobId: string) => action.mutate({ run: (t) => api.resumeJob(t, jobId), done: "Continuing." }),
    stop: (jobId: string) =>
      action.mutate({ run: (t) => api.cancelJob(t, jobId), done: "Stopping. Everything finished so far is saved." }),
  };
}
