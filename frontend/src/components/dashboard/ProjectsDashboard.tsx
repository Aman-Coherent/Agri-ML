"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FolderPlus, Loader2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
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
import { Button } from "@/components/ui/button";
import { ProjectCard } from "@/components/dashboard/ProjectCard";
import { useBackendToken } from "@/hooks/useBackendToken";
import { api, type Project } from "@/lib/api";

/**
 * Project list for one section of the app: the main (entities/roles +
 * products) dashboard or the Description Finder. Both read the same
 * ["projects"] query and show only the projects `filter` keeps.
 */
export function ProjectsDashboard({
  title,
  subtitle,
  newProjectUrl,
  emptyText,
  filter,
}: {
  title: string;
  subtitle: string;
  newProjectUrl: string;
  emptyText: string;
  filter: (project: Project) => boolean;
}) {
  const { data: token, error: tokenError } = useBackendToken();
  const queryClient = useQueryClient();
  const [pendingDelete, setPendingDelete] = useState<Project | null>(null);

  const { data: allProjects, isLoading, error } = useQuery({
    queryKey: ["projects"],
    queryFn: () => api.listProjects(token as string),
    enabled: !!token,
    refetchInterval: 30_000,
  });
  const projects = allProjects?.filter(filter);

  async function confirmDelete() {
    if (!pendingDelete || !token) return;
    try {
      await api.deleteProject(token, pendingDelete.id);
      queryClient.invalidateQueries({ queryKey: ["projects"] });
      toast.success("Project deleted");
    } catch (err) {
      toast.error((err as Error).message || "The project could not be deleted.");
    } finally {
      setPendingDelete(null);
    }
  }

  const totalCompanies = projects?.reduce((sum, p) => sum + p.total_companies, 0) ?? 0;
  const activeJobs = projects?.filter((p) => p.latest_job_status === "RUNNING").length ?? 0;

  return (
    <div className="mx-auto max-w-6xl space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
          <p className="text-sm text-muted-foreground mt-1">{subtitle}</p>
        </div>
        <Button
          render={
            <Link href={newProjectUrl}>
              <FolderPlus className="mr-1.5 size-4" /> New Project
            </Link>
          }
        />
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <StatCard label="Projects" value={projects?.length ?? "…"} />
        <StatCard label="Companies" value={projects ? totalCompanies.toLocaleString() : "…"} />
        <StatCard label="Running now" value={projects ? activeJobs : "…"} />
      </div>

      {tokenError || error ? (
        <p role="alert" className="rounded-md border border-red-500/30 bg-red-500/10 p-4 text-sm">
          Your projects can&apos;t be shown: {(tokenError ?? error)!.message} Is the app still running? Reload the page to
          try again.
        </p>
      ) : isLoading || !allProjects ? (
        <div className="flex justify-center py-24 text-muted-foreground">
          <Loader2 className="size-6 animate-spin" />
        </div>
      ) : projects && projects.length > 0 ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {projects.map((project) => (
            <ProjectCard key={project.id} project={project} onDelete={() => setPendingDelete(project)} />
          ))}
        </div>
      ) : (
        <div className="flex flex-col items-center justify-center rounded-lg border border-dashed py-24 text-center">
          <FolderPlus className="mb-3 size-8 text-muted-foreground" />
          <p className="font-medium">No projects yet</p>
          <p className="mt-1 text-sm text-muted-foreground">{emptyText}</p>
          <Button className="mt-4" render={<Link href={newProjectUrl}>Create a project</Link>} />
        </div>
      )}

      <AlertDialog open={!!pendingDelete} onOpenChange={(open) => !open && setPendingDelete(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete &quot;{pendingDelete?.name}&quot;?</AlertDialogTitle>
            <AlertDialogDescription>
              The project, its {pendingDelete?.total_companies.toLocaleString()} companies and all results are deleted.
              This can&apos;t be undone.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={confirmDelete} className="bg-destructive text-white hover:bg-destructive/90">
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

function StatCard({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="rounded-lg border bg-card p-4">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="mt-1 text-2xl font-semibold tabular-nums">{value}</p>
    </div>
  );
}
