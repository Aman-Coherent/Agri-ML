"use client";

import { useState } from "react";
import { useDropzone } from "react-dropzone";
import { AlertTriangle, CheckCircle2, FileSpreadsheet, Loader2, Upload } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { FormatGuideModal } from "@/components/projects/FormatGuideModal";
import { api, type ColumnChoice, type UploadCsvResult } from "@/lib/api";
import { cn } from "@/lib/utils";

interface Props {
  projectId: string;
  token: string | null;
  onImported: (result: UploadCsvResult) => void;
}

/**
 * Importing a company list in two steps: the file is first only checked, the
 * user sees which column was taken for what (and can correct it) with the
 * first rows as they will be used, and only then is it saved.
 */
export function CompanyFileImport({ projectId, token, onImported }: Props) {
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<UploadCsvResult | null>(null);
  const [busy, setBusy] = useState<"checking" | "saving" | null>(null);

  async function send(selected: File, columns: ColumnChoice | null, mode: "checking" | "saving") {
    if (!token) {
      toast.error("Please wait a moment, the page is still loading.");
      return;
    }
    setBusy(mode);
    try {
      const result = await api.uploadCsv(token, projectId, selected, columns, mode === "checking");
      setPreview(result);
      if (mode === "saving") {
        toast.success(`${result.total_rows.toLocaleString()} companies imported.`);
        onImported(result);
      }
    } catch (err) {
      toast.error((err as Error).message || "The file could not be read.", { duration: 10_000 });
    } finally {
      setBusy(null);
    }
  }

  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    onDrop: (accepted, rejected) => {
      if (rejected.length) toast.error("Please choose one CSV file. In Excel: File > Save as > CSV UTF-8.");
      if (!accepted[0]) return;
      setFile(accepted[0]);
      setPreview(null);
      send(accepted[0], null, "checking");
    },
    // Windows reports CSV files as Excel files when Excel is installed.
    accept: { "text/csv": [".csv"], "application/vnd.ms-excel": [".csv"], "text/plain": [".csv"] },
    maxFiles: 1,
    disabled: !!busy,
  });

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-sm font-medium">Company list (CSV file)</p>
        <FormatGuideModal />
      </div>

      <div
        {...getRootProps()}
        className={cn(
          "flex cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border-2 border-dashed text-center transition-colors",
          preview ? "p-4" : "p-10",
          isDragActive ? "border-primary bg-primary/5" : "border-muted-foreground/25 hover:bg-muted/40"
        )}
      >
        <input {...getInputProps()} aria-label="Choose a CSV file" />
        {file ? <FileSpreadsheet className="size-7 text-primary" /> : <Upload className="size-8 text-muted-foreground" />}
        <p className="text-sm font-medium break-all">
          {file ? file.name : isDragActive ? "Drop the file here" : "Drop your CSV file here, or click to choose it"}
        </p>
        {file && !busy && <p className="text-xs text-muted-foreground">Click to choose another file</p>}
        {busy && (
          <p role="status" className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <Loader2 className="size-3.5 animate-spin" /> {busy === "saving" ? "Saving the companies..." : "Checking the file..."}
          </p>
        )}
      </div>

      {file && preview && !preview.saved && (
        <ColumnCheck
          preview={preview}
          disabled={!!busy}
          onChange={(columns) => send(file, columns, "checking")}
          onConfirm={() => send(file, preview.chosen, "saving")}
        />
      )}
      {preview?.saved && (
        <p className="flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-sm">
          <CheckCircle2 className="size-4 shrink-0 text-emerald-600 dark:text-emerald-500" />
          {preview.total_rows.toLocaleString()} companies imported.
        </p>
      )}
    </div>
  );
}

const NONE = "";

function ColumnCheck({
  preview,
  disabled,
  onChange,
  onConfirm,
}: {
  preview: UploadCsvResult;
  disabled: boolean;
  onChange: (columns: ColumnChoice) => void;
  onConfirm: () => void;
}) {
  const { chosen, columns } = preview;
  const ready = !!chosen.native_id && !!chosen.company_name && preview.total_rows > 0;
  const n = (value: number) => value.toLocaleString();

  const fields: { key: "native_id" | "company_name" | "url"; label: string; required: boolean }[] = [
    { key: "native_id", label: "Lead ID", required: true },
    { key: "company_name", label: "Company name", required: true },
    { key: "url", label: "Website", required: false },
  ];
  const facts = [
    preview.with_website > 0 && `${n(preview.with_website)} have a website`,
    preview.with_email_website > 0 && `${n(preview.with_email_website)} have none, but a business e-mail that shows where to look`,
  ].filter(Boolean);
  const warnings = [
    preview.skipped > 0 &&
      `${n(preview.skipped)} rows will be left out: ${preview.problems.slice(0, 3).map((p) => `row ${p.row} (${p.message})`).join(", ")}${preview.skipped > 3 ? ", ..." : "."}`,
    preview.duplicate_ids > 0 && `${n(preview.duplicate_ids)} rows repeat a Lead ID that is already in the file. They are imported too.`,
    preview.unusable_websites > 0 && `${n(preview.unusable_websites)} entries in the website column are not a website and are ignored.`,
    preview.emails_removed > 0 && `${n(preview.emails_removed)} e-mail addresses were found in the location. They are left out.`,
  ].filter(Boolean);

  return (
    <div className="space-y-4 rounded-lg border p-4">
      <div>
        <p className="text-sm font-medium">Is this right?</p>
        <p className="text-xs text-muted-foreground">Nothing is saved yet. Correct a column if it was recognised wrongly.</p>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        {fields.map((field) => (
          <ColumnSelect
            key={field.key}
            label={field.label}
            required={field.required}
            value={chosen[field.key]}
            columns={columns}
            disabled={disabled}
            onChange={(value) => onChange({ ...chosen, [field.key]: value })}
          />
        ))}
        <fieldset disabled={disabled} className="space-y-1.5">
          <legend className="text-sm font-medium">Location</legend>
          <div className="max-h-28 space-y-1 overflow-y-auto rounded-md border p-2">
            {columns.map((column) => (
              <label key={column} className="flex items-center gap-2 text-xs">
                <input
                  type="checkbox"
                  checked={chosen.location.includes(column)}
                  onChange={(e) =>
                    onChange({
                      ...chosen,
                      location: columns.filter((c) => (c === column ? e.target.checked : chosen.location.includes(c))),
                    })
                  }
                />
                <span className="truncate">{column}</span>
              </label>
            ))}
          </div>
        </fieldset>
      </div>

      {preview.preview.length > 0 && (
        <div className="overflow-x-auto rounded-md border">
          <table className="w-full text-xs">
            <caption className="sr-only">The first rows as they will be used</caption>
            <thead className="bg-muted text-left">
              <tr>
                {["Lead ID", "Company name", "Location", "Website"].map((title) => (
                  <th key={title} className="px-3 py-2 font-medium whitespace-nowrap">{title}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {preview.preview.map((row, i) => (
                <tr key={i} className="border-t">
                  {[row.native_id, row.company_name, row.location, row.url].map((value, j) => (
                    <td key={j} className="max-w-56 truncate px-3 py-2 text-muted-foreground" title={value ?? undefined}>{value || "—"}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {facts.length > 0 && <p className="text-xs text-muted-foreground">{facts.join(" · ")}</p>}
      {warnings.length > 0 && (
        <ul className="space-y-1 text-xs text-amber-700 dark:text-amber-500">
          {warnings.map((text) => (
            <li key={text as string} className="flex items-start gap-1.5">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" /> {text}
            </li>
          ))}
        </ul>
      )}

      <Button className="w-full" onClick={onConfirm} disabled={disabled || !ready}>
        {ready ? `Yes, import ${n(preview.total_rows)} companies` : "Choose the Lead ID and company name columns first"}
      </Button>
    </div>
  );
}

function ColumnSelect({
  label,
  required,
  value,
  columns,
  disabled,
  onChange,
}: {
  label: string;
  required: boolean;
  value: string | null;
  columns: string[];
  disabled: boolean;
  onChange: (value: string | null) => void;
}) {
  const id = `column-${label.toLowerCase().replace(/\W+/g, "-")}`;
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>
        {label} {required && <span className="text-xs font-normal text-muted-foreground">(required)</span>}
      </Label>
      <select
        id={id}
        value={value ?? NONE}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value || null)}
        className={cn(
          "h-9 w-full rounded-md border bg-background px-2 text-sm",
          required && !value && "border-red-500"
        )}
      >
        <option value={NONE}>{required ? "Please choose" : "Not in this file"}</option>
        {columns.map((column) => (
          <option key={column} value={column}>{column}</option>
        ))}
      </select>
    </div>
  );
}
