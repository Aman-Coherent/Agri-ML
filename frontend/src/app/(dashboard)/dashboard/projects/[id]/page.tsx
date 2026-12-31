"use client";

import { useQuery } from "@tanstack/react-query";
import { useParams } from "next/navigation";

import { CompanyTable } from "@/components/projects/CompanyTable";
import { JobToolbar } from "@/components/projects/JobToolbar";
import { LiveProgressBar } from "@/components/projects/LiveProgressBar";
import { ReuploadCsvDialog } from "@/components/projects/ReuploadCsvDialog";
import { StatsCards } from "@/components/projects/StatsCards";
import { useBackendToken } from "@/hooks/useBackendToken";
import { useSSEJob } from "@/hooks/useSSEJob";
import { api, DESCRIPTION_MODE } from "@/lib/api";
import { useJobStore } from "@/store/jobStore";

const ACTIVE = ["RUNNING", "QUEUED", "PENDING"];

export default function ProjectDetailPage() {
  const { id: projectId } = useParams<{ id: string }>();
  const { data: token, error: tokenError } = useBackendToken();

  const { data: jobs } = useQuery({
    queryKey: ["jobs", projectId],
    queryFn: () => api.listJobsForProject(token as string, projectId),
    enabled: !!token,
    refetchInterval: (query) => (ACTIVE.includes(query.state.data?.[0]?.status ?? "") ? 10_000 : 60_000),
  });
  const job = jobs?.[0] ?? null;
  const isActive = !!job && ACTIVE.includes(job.status);

  const { data: project, error: projectError } = useQuery({
    queryKey: ["jobs", projectId, "project"], // refreshed together with the jobs
    queryFn: () => api.getProject(token as string, projectId),
    enabled: !!token,
  });
  // Description Finder projects: descriptions only - no products/roles.
  const isDescription = project?.mode === DESCRIPTION_MODE;

  const { data: stats } = useQuery({
    queryKey: ["stats", projectId],
    queryFn: () => api.getStats(token as string, projectId),
    enabled: !!token && !!project && !isDescription && project.total_companies > 0,
  });

  useSSEJob(isActive ? job.id : null, projectId, token ?? null);
  const live = useJobStore((s) => (isActive ? s.progress[job.id] : undefined));

  const error = tokenError ?? projectError;
  if (error) {
    return (
      <p role="alert" className="mx-auto max-w-6xl rounded-md border border-red-500/30 bg-red-500/10 p-4 text-sm">
        This project can&apos;t be shown: {error.message} Is the app still running? Reload the page to try again.
      </p>
    );
  }

  const total = project?.total_companies ?? 0;
  const counts = {
    pending: project?.counts?.pending ?? 0,
    done: project?.counts?.done ?? 0,
    needs_source: project?.counts?.needs_source ?? 0,
    failed: project?.counts?.failed ?? 0,
  };

  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-tight break-words">{project?.name ?? "Loading..."}</h1>
          {project?.description && <p className="mt-1 text-sm text-muted-foreground">{project.description}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <ReuploadCsvDialog projectId={projectId} token={token ?? null} isActive={isActive} hasCompanies={total > 0} />
          {project && (
            <JobToolbar job={job} token={token ?? null} projectId={projectId} counts={counts} isDescription={isDescription} />
          )}
        </div>
      </div>

      {job && project && (
        // While a run is going on its own live numbers are the newest; the
        // rest of the time the companies themselves are counted.
        <LiveProgressBar job={job} progress={isActive ? live : { ...counts, total }} />
      )}
      {!isDescription && total > 0 && <StatsCards stats={stats} />}

      {project && <CompanyTable projectId={projectId} token={token ?? null} counts={counts} isDescription={isDescription} />}
    </div>
  );
}
