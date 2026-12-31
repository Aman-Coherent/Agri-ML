"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, FileUp } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { CompanyFileImport } from "@/components/projects/CompanyFileImport";

interface Props {
  projectId: string;
  token: string | null;
  isActive: boolean; // a run is going on
  hasCompanies: boolean;
}

/** A new file replaces all companies of the project AND their results. */
export function ReuploadCsvDialog({ projectId, token, isActive, hasCompanies }: Props) {
  const [open, setOpen] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [isDone, setIsDone] = useState(false);
  const queryClient = useQueryClient();

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) {
          setConfirmed(false);
          setIsDone(false);
        }
      }}
    >
      <DialogTrigger
        render={
          <Button size="sm" variant="outline" disabled={isActive} title={isActive ? "Stop the running job first" : undefined}>
            <FileUp className="mr-1.5 size-3.5" /> {hasCompanies ? "Replace file" : "Upload file"}
          </Button>
        }
      />
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{hasCompanies ? "Replace the company list" : "Upload the company list"}</DialogTitle>
          <DialogDescription>
            {hasCompanies ? "The new file takes the place of everything in this project." : "One row per company."}
          </DialogDescription>
        </DialogHeader>

        {hasCompanies && !confirmed && !isDone ? (
          <div className="space-y-4">
            <div className="flex gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-sm">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-600 dark:text-amber-500" />
              <p>
                All companies in this project and everything found about them are deleted. This can&apos;t be undone. Export
                your results first if you still need them. To add companies, create a new project instead.
              </p>
            </div>
            <Button variant="destructive" className="w-full" onClick={() => setConfirmed(true)}>
              I understand, choose a file
            </Button>
          </div>
        ) : (
          <CompanyFileImport
            projectId={projectId}
            token={token}
            onImported={() => {
              setIsDone(true);
              queryClient.invalidateQueries();
            }}
          />
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)}>
            {isDone ? "Done" : "Cancel"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
