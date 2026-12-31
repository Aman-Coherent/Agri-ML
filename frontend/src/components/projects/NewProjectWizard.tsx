"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { Boxes, Check, FileText, ListChecks, Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { CompanyFileImport } from "@/components/projects/CompanyFileImport";
import { useBackendToken } from "@/hooks/useBackendToken";
import { api, DESCRIPTION_MODE, type Project, type UploadCsvResult } from "@/lib/api";
import { cn } from "@/lib/utils";

// "both" = the full analysis (entities/roles + products; legacy mode name),
// "description" = Description Finder (company descriptions only). Same steps,
// different wording.
type WizardMode = "both" | typeof DESCRIPTION_MODE;

const READ_STEP =
  "The company's website is read (homepage and its product pages). Without a website, or when it doesn't open, " +
  "its e-mail domain and a web search are tried (the search needs a Groq key).";
const NO_SOURCE_STEP =
  'No trustworthy page found? Then the company is marked "Needs source" and nothing is claimed about it.';

const COPY: Record<
  WizardMode,
  { title: string; subtitle: string; namePlaceholder: string; icon: typeof Boxes; steps: string[] }
> = {
  both: {
    title: "New project",
    subtitle: "Find the entity, roles, products and services of every company in your list.",
    namePlaceholder: "Agri leads - batch 1",
    icon: Boxes,
    steps: [
      READ_STEP,
      "The AI picks the roles that fit, only from your own list of entities and roles. If none fits, the role stays blank.",
      "It lists the products and services named there. Each one is checked against the page and kept only with the sentence that proves it.",
      NO_SOURCE_STEP,
    ],
  },
  description: {
    title: "New description project",
    subtitle: "Write a factual description of every company in your list.",
    namePlaceholder: "Company descriptions - batch 1",
    icon: FileText,
    steps: [
      READ_STEP,
      "The AI writes 2-4 factual sentences from that page: what the company is, where it is based, what it makes or sells.",
      NO_SOURCE_STEP,
    ],
  },
};

const STEPS = ["Project", "Company list", "Start"];

export function NewProjectWizard({ mode = "both" }: { mode?: WizardMode }) {
  const copy = COPY[mode];
  const router = useRouter();
  const { data: token } = useBackendToken();

  const [step, setStep] = useState(0);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [project, setProject] = useState<Project | null>(null);
  const [imported, setImported] = useState<UploadCsvResult | null>(null);
  const [isBusy, setIsBusy] = useState(false);
  const [concurrency, setConcurrency] = useState(50);

  async function run(action: (token: string) => Promise<void>) {
    if (!token) {
      toast.error("Please wait a moment, the page is still loading.");
      return;
    }
    setIsBusy(true);
    try {
      await action(token);
    } catch (err) {
      toast.error((err as Error).message || "Something went wrong. Please try again.");
    } finally {
      setIsBusy(false);
    }
  }

  const createProject = () =>
    run(async (t) => {
      setProject(await api.createProject(t, { name: name.trim(), description: description.trim() || undefined, mode }));
      setStep(1);
    });

  const launch = () =>
    run(async (t) => {
      await api.createJob(t, { project_id: project!.id, concurrency });
      toast.success("Started. You can close this page, the work continues.");
      router.push(`/dashboard/projects/${project!.id}`);
    });

  return (
    <div className="mx-auto max-w-3xl space-y-8">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">{copy.title}</h1>
        <p className="mt-1 text-sm text-muted-foreground">{copy.subtitle}</p>
      </div>

      <ol className="flex items-center gap-2">
        {STEPS.map((label, i) => (
          <li key={label} aria-current={i === step ? "step" : undefined} className="flex flex-1 items-center gap-2 last:flex-none">
            <span
              className={cn(
                "flex size-7 shrink-0 items-center justify-center rounded-full border text-xs font-medium",
                i < step
                  ? "border-primary bg-primary text-primary-foreground"
                  : i === step
                    ? "border-primary text-primary"
                    : "border-muted-foreground/30 text-muted-foreground"
              )}
            >
              {i < step ? <Check className="size-3.5" /> : i + 1}
            </span>
            <span className={cn("text-sm", i === step ? "font-medium" : "text-muted-foreground")}>{label}</span>
            {i < STEPS.length - 1 && <span className="h-px flex-1 bg-border" />}
          </li>
        ))}
      </ol>

      {step === 0 && (
        <Card className="p-6">
          <form
            className="space-y-6"
            onSubmit={(e) => {
              e.preventDefault();
              if (name.trim()) createProject();
            }}
          >
            <div className="space-y-2">
              <Label htmlFor="name">Project name</Label>
              <Input id="name" value={name} maxLength={255} onChange={(e) => setName(e.target.value)} placeholder={copy.namePlaceholder} />
            </div>
            <div className="space-y-2">
              <Label htmlFor="description">Note (optional)</Label>
              <Textarea id="description" value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What is this project for?" rows={2} />
            </div>
            <div className="flex justify-end">
              <Button type="submit" disabled={!name.trim() || isBusy}>
                {isBusy && <Loader2 className="mr-1.5 size-4 animate-spin" />} Continue
              </Button>
            </div>
          </form>
        </Card>
      )}

      {/* The project exists from here on, so there is no way back to step 1
          (that used to create the same project a second time). */}
      {step === 1 && project && (
        <Card className="space-y-6 p-6">
          <CompanyFileImport
            projectId={project.id}
            token={token ?? null}
            onImported={(result) => {
              setImported(result);
              setStep(2);
            }}
          />
        </Card>
      )}

      {step === 2 && project && imported && (
        <Card className="space-y-6 p-6">
          <div className="flex items-center gap-3 rounded-lg border p-4">
            <copy.icon className="size-8 shrink-0 text-primary" />
            <div className="min-w-0">
              <p className="truncate font-medium">{project.name}</p>
              <p className="text-xs text-muted-foreground">
                {imported.total_rows.toLocaleString()} companies, {imported.with_website.toLocaleString()} with a website
              </p>
            </div>
          </div>

          <div className="space-y-2 rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
            <p className="flex items-center gap-1.5 font-medium text-foreground">
              <ListChecks className="size-4" /> What happens for every company
            </p>
            <ol className="list-decimal space-y-1 pl-5">
              {copy.steps.map((text) => (
                <li key={text}>{text}</li>
              ))}
            </ol>
          </div>

          <div className="space-y-2">
            <Label htmlFor="concurrency">Companies worked on at the same time</Label>
            <Input
              id="concurrency"
              type="number"
              min={1}
              max={200}
              value={concurrency}
              onChange={(e) => setConcurrency(Math.min(200, Math.max(1, Number(e.target.value) || 1)))}
              className="w-28"
            />
            <p className="text-xs text-muted-foreground">50 is right for most cases. The free AI quota sets the real speed.</p>
          </div>

          <div className="flex justify-between">
            <Button variant="outline" onClick={() => setStep(1)} disabled={isBusy}>
              Choose another file
            </Button>
            <Button onClick={launch} disabled={isBusy}>
              {isBusy && <Loader2 className="mr-1.5 size-4 animate-spin" />} Start
            </Button>
          </div>
        </Card>
      )}
    </div>
  );
}
