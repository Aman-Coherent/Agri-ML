"use client";

import { ProjectsDashboard } from "@/components/dashboard/ProjectsDashboard";
import { DESCRIPTION_MODE } from "@/lib/api";

export default function DashboardPage() {
  return (
    <ProjectsDashboard
      title="Dashboard"
      subtitle="Entities, roles, products and services of the companies in your lists."
      newProjectUrl="/dashboard/projects/new"
      emptyText="Create your first project and upload a company list."
      filter={(p) => p.mode !== DESCRIPTION_MODE}
    />
  );
}
