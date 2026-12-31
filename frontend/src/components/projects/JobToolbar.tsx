"use client";

import { useState } from "react";
import { ChevronDown, Download, Loader2, Pause, Play, RotateCcw, Search, Square } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useJobControl } from "@/hooks/useJobControl";
import { api, type ExportKind, type Job } from "@/lib/api";

interface Props {
  job: Job | null;
  token: string | null;
  projectId: string;
  counts: { pending: number; failed: number; needs_source: number };
  isDescription: boolean; // Description Finder project: descriptions export only
}

const EXPORTS: { label: string; fmt: "csv" | "json"; kind: ExportKind }[] = [
  { label: "Entities & roles (CSV)", fmt: "csv", kind: "entities" },
  { label: "Products & services (CSV)", fmt: "csv", kind: "products" },
  { label: "Products & services (JSON)", fmt: "json", kind: "products" },
];
const DESCRIPTION_EXPORTS: typeof EXPORTS = [
  { label: "Descriptions (CSV)", fmt: "csv", kind: "descriptions" },
  { label: "Descriptions (JSON)", fmt: "json", kind: "descriptions" },
];

export function JobToolbar({ job, token, projectId, counts, isDescription }: Props) {
  const control = useJobControl(token, projectId);
  const status = job?.status;
  const isActive = status === "RUNNING" || status === "QUEUED" || status === "PENDING";
  const canContinue = status === "PAUSED" || status === "FAILED" || status === "CANCELLED";
  const busy = control.isBusy || !token;

  return (
    <div className="flex flex-wrap items-center gap-2">
      {!isActive && counts.pending > 0 && (
        <Button
          size="sm"
          disabled={busy}
          onClick={() => (canContinue ? control.resume(job!.id) : control.start("pending"))}
        >
          <Play className="mr-1.5 size-3.5" />
          {canContinue ? "Resume" : "Start"} ({counts.pending.toLocaleString()} companies)
        </Button>
      )}
      {status === "RUNNING" && (
        <Button variant="outline" size="sm" onClick={() => control.pause(job!.id)} disabled={busy}>
          <Pause className="mr-1.5 size-3.5" /> Pause
        </Button>
      )}
      {isActive && (
        <Button variant="outline" size="sm" onClick={() => control.stop(job!.id)} disabled={busy}>
          <Square className="mr-1.5 size-3.5" /> Stop
        </Button>
      )}
      {!isActive && (counts.failed > 0 || counts.needs_source > 0) && (
        <DropdownMenu>
          <DropdownMenuTrigger
            render={
              <Button variant="outline" size="sm" disabled={busy}>
                <RotateCcw className="mr-1.5 size-3.5" /> Try again <ChevronDown className="ml-1 size-3.5" />
              </Button>
            }
          />
          <DropdownMenuContent align="end" className="w-auto">
            {counts.failed > 0 && (
              <DropdownMenuItem onClick={() => control.start("failed")}>
                <RotateCcw className="size-3.5" /> {counts.failed.toLocaleString()} failed companies
              </DropdownMenuItem>
            )}
            {counts.needs_source > 0 && (
              <DropdownMenuItem onClick={() => control.start("needs_source")}>
                <Search className="size-3.5" /> {counts.needs_source.toLocaleString()} companies that need a source
              </DropdownMenuItem>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
      <ExportMenu projectId={projectId} token={token} exports={isDescription ? DESCRIPTION_EXPORTS : EXPORTS} />
    </div>
  );
}

function ExportMenu({ projectId, token, exports }: { projectId: string; token: string | null; exports: typeof EXPORTS }) {
  const [isPreparing, setIsPreparing] = useState(false);

  async function download(item: (typeof EXPORTS)[number]) {
    if (!token) return;
    setIsPreparing(true);
    const message = toast.loading("Preparing the file. This can take a minute for a big project.");
    try {
      const { url, filename } = await api.prepareExport(token, projectId, item.fmt, item.kind);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.click();
      toast.success(`${filename} is being downloaded.`, { id: message });
    } catch (err) {
      toast.error((err as Error).message || "The export did not work. Please try again.", { id: message });
    } finally {
      setIsPreparing(false);
    }
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <Button variant="secondary" size="sm" disabled={isPreparing || !token}>
            {isPreparing ? <Loader2 className="mr-1.5 size-3.5 animate-spin" /> : <Download className="mr-1.5 size-3.5" />}
            Export
          </Button>
        }
      />
      <DropdownMenuContent align="end" className="w-auto">
        {exports.map((item) => (
          <DropdownMenuItem key={item.label} onClick={() => download(item)}>
            {item.label}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
