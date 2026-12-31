"use client";

import { ProjectsDashboard } from "@/components/dashboard/ProjectsDashboard";
import { DESCRIPTION_MODE } from "@/lib/api";

export default function DescriptionFinderPage() {
  return (
    <ProjectsDashboard
      title="Description Finder"
      subtitle="Write a clear, factual description of every company in your list."
      newProjectUrl="/dashboard/descriptions/new"
      emptyText="Create your first project to start writing company descriptions."
      filter={(p) => p.mode === DESCRIPTION_MODE}
    />
  );
}
