"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Download,
  FileText,
  Gauge,
  Loader2,
  SlidersHorizontal,
  Sparkles,
  UploadCloud,
  X,
} from "lucide-react";
import { api } from "@/lib/api";
import {
  OcrBorderLoader,
  formatEngineLabel,
  isCloudflareEngine,
  isSubmissionActive,
} from "@/components/OcrBorderLoader";
import type { ExamListItem, SubmissionSummary } from "@/types/schemas";

type EngineOption = "cf_gemma4" | "cf_qwen38" | "vlm" | "paddle_trocr";

const QUICK_ENGINES: {
  id: EngineOption;
  title: string;
  meta: string;
  icon: typeof Gauge;
}[] = [
  { id: "cf_gemma4", title: "Fast · Gemma 4", meta: "~10s / page · Free tier", icon: Gauge },
  { id: "cf_qwen38", title: "Accurate · Qwen 3.8", meta: "~30s / page · Best tables", icon: Sparkles },
];

export function UploadDropzone() {
  const [exams, setExams] = useState<ExamListItem[]>([]);
  const [selectedExamId, setSelectedExamId] = useState<string>("");
  const [engine, setEngine] = useState<EngineOption>("cf_gemma4");
  const [mode, setMode] = useState<"hybrid" | "whole_page" | "strict_regions">("hybrid");
  const [skipCoverPage, setSkipCoverPage] = useState(true);
  const [sensitivitySampling, setSensitivitySampling] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);

  const [files, setFiles] = useState<File[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [submissions, setSubmissions] = useState<SubmissionSummary[]>([]);
  const [error, setError] = useState<string | null>(null);

  const loadData = async () => {
    try {
      const [exList, subList] = await Promise.all([
        api.listExams(),
        api.listSubmissions(selectedExamId || undefined),
      ]);
      setExams(exList);
      setSubmissions(subList);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load queue");
    }
  };

  useEffect(() => {
    loadData();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedExamId]);

  // Poll faster (1.5s) while any submission is actively running
  useEffect(() => {
    const active = submissions.some((s) => isSubmissionActive(s.status));
    if (!active) return;
    const timer = setInterval(() => {
      loadData();
    }, 1500);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [submissions, selectedExamId]);

  const addFiles = (incoming: FileList | File[]) => {
    const list = Array.from(incoming);
    if (list.length === 0) return;
    setFiles((prev) => {
      const existing = new Set(prev.map((f) => `${f.name}-${f.size}`));
      return [...prev, ...list.filter((f) => !existing.has(`${f.name}-${f.size}`))];
    });
  };

  const removeFile = (target: File) => {
    setFiles((prev) => prev.filter((f) => f !== target));
  };

  const handleUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (files.length === 0) return;
    setUploading(true);
    setError(null);
    try {
      const fd = new FormData();
      files.forEach((f) => fd.append("files", f));
      if (selectedExamId) fd.append("exam_id", selectedExamId);
      fd.append("engine", engine);
      fd.append("mode", mode);
      fd.append("skip_cover_page", String(skipCoverPage));
      fd.append("enable_sensitivity_sampling", String(sensitivitySampling));

      await api.uploadSubmissions(fd);
      setFiles([]);
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploading(false);
    }
  };

  const renderStatusBadge = (status: string) => {
    if (isSubmissionActive(status)) {
      return (
        <span className="inline-flex items-center gap-1.5 rounded-full bg-blue-50 px-2.5 py-1 text-[11px] font-semibold text-[#2563EB]">
          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
          <span>{status === "ocr_running" ? "Scanning" : status}</span>
        </span>
      );
    }
    if (status.startsWith("failed")) {
      return (
        <span className="inline-flex items-center rounded-full bg-red-50 px-2.5 py-1 text-[11px] font-semibold text-red-700">
          Failed
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-1 text-[11px] font-semibold text-emerald-700">
        <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
        <span>{status === "ocr_completed" ? "Ready" : status}</span>
      </span>
    );
  };

  const activeSubmissions = submissions.filter((s) => isSubmissionActive(s.status));
  const completedSubmissions = submissions.filter((s) => !isSubmissionActive(s.status));

  return (
    <div className="space-y-5 sm:space-y-6">
      {/* Simple Dropzone-First Upload Card */}
      <form
        onSubmit={handleUpload}
        className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-6"
      >
        <label
          onDragOver={(e) => {
            e.preventDefault();
            setIsDragging(true);
          }}
          onDragLeave={() => setIsDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setIsDragging(false);
            if (e.dataTransfer.files) addFiles(e.dataTransfer.files);
          }}
          className={`flex min-h-[148px] cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-4 py-8 text-center transition-colors focus-within:ring-2 focus-within:ring-blue-600 sm:px-6 ${
            isDragging
              ? "border-[#2563EB] bg-blue-50/70"
              : "border-slate-300 bg-slate-50/70 hover:border-[#2563EB] hover:bg-blue-50/30"
          }`}
        >
          <div className="flex h-11 w-11 items-center justify-center rounded-full bg-white text-[#2563EB] shadow-sm ring-1 ring-slate-200">
            <UploadCloud className="h-5 w-5" aria-hidden="true" />
          </div>
          <div className="mt-3 text-sm font-semibold text-[#0F172A]">
            Drop handwritten PDFs or photos here, or{" "}
            <span className="text-[#2563EB] underline underline-offset-2">browse</span>
          </div>
          <div className="mt-1 text-xs text-[#475569]">
            PDF, JPG, PNG, WEBP &middot; First page details stay local when privacy strip is on
          </div>
          <input
            type="file"
            multiple
            accept=".pdf,.png,.jpg,.jpeg,.webp"
            onChange={(e) => {
              if (e.target.files) addFiles(e.target.files);
              e.target.value = "";
            }}
            className="sr-only"
          />
        </label>

        {files.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {files.map((f) => (
              <span
                key={`${f.name}-${f.size}`}
                className="inline-flex items-center gap-1.5 rounded-full bg-[#1E293B] py-1 pl-3 pr-1.5 text-xs font-medium text-white"
              >
                <span className="max-w-[200px] truncate">{f.name}</span>
                <button
                  type="button"
                  onClick={() => removeFile(f)}
                  aria-label={`Remove ${f.name}`}
                  className="inline-flex h-5 w-5 items-center justify-center rounded-full text-slate-300 hover:bg-slate-700 hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
                >
                  <X className="h-3 w-3" aria-hidden="true" />
                </button>
              </span>
            ))}
          </div>
        )}

        {/* Simple Engine Picker + Submit */}
        <div className="mt-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {QUICK_ENGINES.map(({ id, title, meta, icon: Icon }) => {
              const selected = engine === id;
              return (
                <button
                  key={id}
                  type="button"
                  onClick={() => setEngine(id)}
                  className={`flex min-h-[48px] items-center gap-2.5 rounded-lg border px-3.5 py-2 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 ${
                    selected
                      ? "border-[#2563EB] bg-blue-50/70 text-[#0F172A] ring-1 ring-[#2563EB]/20"
                      : "border-slate-200 bg-white text-[#334155] hover:border-slate-300 hover:bg-slate-50"
                  }`}
                >
                  <Icon
                    className={`h-4 w-4 shrink-0 ${selected ? "text-[#2563EB]" : "text-[#475569]"}`}
                    aria-hidden="true"
                  />
                  <div className="min-w-0">
                    <div className="text-xs font-semibold">{title}</div>
                    <div className="text-[11px] text-[#475569]">{meta}</div>
                  </div>
                </button>
              );
            })}
          </div>

          <button
            type="submit"
            disabled={uploading || files.length === 0}
            className="inline-flex min-h-[48px] w-full shrink-0 items-center justify-center gap-2 rounded-lg bg-[#2563EB] px-6 py-2.5 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-blue-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto"
          >
            {uploading ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                <span>Uploading...</span>
              </>
            ) : (
              <span>
                {files.length > 1 ? `Scan ${files.length} Scripts` : "Scan Script"}
              </span>
            )}
          </button>
        </div>

        {/* Clean Collapsible Advanced Options */}
        <div className="mt-3 border-t border-slate-100 pt-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="inline-flex min-h-[36px] cursor-pointer items-center gap-2 text-xs font-medium text-[#334155]">
              <input
                type="checkbox"
                checked={skipCoverPage}
                onChange={(e) => setSkipCoverPage(e.target.checked)}
                className="h-4 w-4 rounded border-slate-300 text-[#2563EB] focus:ring-blue-600"
              />
              <span>Skip Page 1 (student details cover sheet)</span>
            </label>

            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              aria-expanded={showAdvanced}
              className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg px-2.5 text-xs font-semibold text-[#475569] hover:bg-slate-100 hover:text-[#0F172A] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
              <span>More options</span>
              <ChevronDown
                className={`h-3.5 w-3.5 transition-transform ${showAdvanced ? "rotate-180" : ""}`}
                aria-hidden="true"
              />
            </button>
          </div>

          {showAdvanced && (
            <div className="mt-3 grid grid-cols-1 gap-3 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5 sm:grid-cols-3">
              <div>
                <label
                  htmlFor="exam-select"
                  className="block text-[11px] font-semibold uppercase tracking-wider text-[#475569]"
                >
                  Mode / Exam Link
                </label>
                <select
                  id="exam-select"
                  value={selectedExamId}
                  onChange={(e) => setSelectedExamId(e.target.value)}
                  className="mt-1 min-h-[42px] w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-[#0F172A] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                >
                  <option value="">OCR Only (No AI Grader)</option>
                  {exams.map((ex) => (
                    <option key={ex.exam_id} value={ex.exam_id}>
                      {ex.title} ({ex.subject})
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label
                  htmlFor="ocr-engine"
                  className="block text-[11px] font-semibold uppercase tracking-wider text-[#475569]"
                >
                  All OCR Engines
                </label>
                <select
                  id="ocr-engine"
                  value={engine}
                  onChange={(e) => setEngine(e.target.value as EngineOption)}
                  className="mt-1 min-h-[42px] w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-[#0F172A] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                >
                  <option value="cf_gemma4">Cloudflare Gemma 4 26B (Fast)</option>
                  <option value="cf_qwen38">Cloudflare Qwen 3.8 27B (Accurate)</option>
                  <option value="vlm">Modal GPU · Qwen3.5-9B</option>
                  <option value="paddle_trocr">PaddleOCR + TrOCR (Baseline)</option>
                </select>
              </div>

              <div>
                <label
                  htmlFor="layout-strategy"
                  className="block text-[11px] font-semibold uppercase tracking-wider text-[#475569]"
                >
                  Layout Mode
                </label>
                <select
                  id="layout-strategy"
                  value={mode}
                  onChange={(e) =>
                    setMode(e.target.value as "hybrid" | "whole_page" | "strict_regions")
                  }
                  className="mt-1 min-h-[42px] w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-[#0F172A] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                >
                  <option value="hybrid">Hybrid (Text + Diagram Crops)</option>
                  <option value="whole_page">Whole-Page Markdown Only</option>
                  <option value="strict_regions">Strict Region-by-Region</option>
                </select>
              </div>

              <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-[#334155] sm:col-span-3">
                <input
                  type="checkbox"
                  checked={sensitivitySampling}
                  onChange={(e) => setSensitivitySampling(e.target.checked)}
                  className="h-4 w-4 rounded border-slate-300 text-[#2563EB] focus:ring-blue-600"
                />
                <span>Enable K=3 ambiguity sampling on unclear regions (Modal GPU only)</span>
              </label>
            </div>
          )}
        </div>

        {error && (
          <div
            role="alert"
            className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs font-medium text-red-800"
          >
            {error}
          </div>
        )}
      </form>

      {/* Active Jobs with Animated Box-Border Loader & Live ETA */}
      {activeSubmissions.length > 0 && (
        <div className="space-y-3">
          <div className="text-xs font-semibold uppercase tracking-wider text-[#475569]">
            Processing ({activeSubmissions.length})
          </div>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {activeSubmissions.map((sub) => (
              <OcrBorderLoader
                key={sub.submission_id}
                status={sub.status}
                engineUsed={sub.engine_used}
                createdAt={sub.created_at}
                pageCount={sub.page_count || 1}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="truncate text-sm font-bold text-[#0F172A]">
                      {sub.original_filename}
                    </div>
                    <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-[#475569]">
                      <span className="font-mono">{sub.submission_id}</span>
                      <span>&middot;</span>
                      <span>{formatEngineLabel(sub.engine_used)}</span>
                    </div>
                  </div>
                  {renderStatusBadge(sub.status)}
                </div>
              </OcrBorderLoader>
            ))}
          </div>
        </div>
      )}

      {/* Completed Queue List */}
      <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50/70 px-4 py-3 sm:px-5">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-bold text-[#0F172A]">Recent Scripts</h2>
            {completedSubmissions.length > 0 && (
              <span className="rounded-full bg-slate-200/80 px-2 py-0.5 text-[11px] font-semibold text-[#334155]">
                {completedSubmissions.length}
              </span>
            )}
          </div>
          {selectedExamId && (
            <a
              href={api.exportCsvUrl(selectedExamId)}
              className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-[#1E293B] hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
            >
              <Download className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Export CSV</span>
            </a>
          )}
        </div>

        {/* Mobile Cards (< md) */}
        <div className="divide-y divide-slate-100 md:hidden">
          {completedSubmissions.map((sub) => (
            <div key={sub.submission_id} className="min-w-0 space-y-2.5 p-3.5">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-semibold text-[#0F172A]">
                    {sub.original_filename}
                  </div>
                  <div className="mt-0.5 truncate text-xs text-[#475569]">
                    {formatEngineLabel(sub.engine_used)} &middot;{" "}
                    <span className="font-mono">{sub.submission_id}</span>
                  </div>
                </div>
                <div className="shrink-0">{renderStatusBadge(sub.status)}</div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#475569]">
                <span className="font-mono">
                  {sub.wall_time_sec !== null && sub.wall_time_sec !== undefined
                    ? `${sub.wall_time_sec.toFixed(1)}s (${sub.ocr_time_sec?.toFixed(1) ?? "?"}s ${
                        isCloudflareEngine(sub.engine_used) ? "OCR" : "GPU"
                      })${
                        sub.estimated_cost_usd !== null && sub.estimated_cost_usd !== undefined
                          ? ` · $${sub.estimated_cost_usd.toFixed(4)}`
                          : ""
                      }`
                    : sub.status.startsWith("failed")
                    ? sub.status.replace(/^failed:\s*/i, "").slice(0, 60)
                    : "—"}
                </span>
                {sub.needs_review_count > 0 && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 font-semibold text-amber-800">
                    <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                    {sub.needs_review_count} flagged
                  </span>
                )}
              </div>

              <div className="grid grid-cols-3 gap-2">
                <a
                  href={api.exportMdUrl(sub.submission_id, "clean")}
                  className="inline-flex min-h-[42px] items-center justify-center rounded-lg border border-slate-200 bg-white px-2 text-xs font-semibold text-[#1E293B] hover:bg-slate-50"
                >
                  .MD
                </a>
                <a
                  href={api.exportPdfUrl(sub.submission_id)}
                  className="inline-flex min-h-[42px] items-center justify-center rounded-lg border border-slate-200 bg-white px-2 text-xs font-semibold text-[#1E293B] hover:bg-slate-50"
                >
                  .PDF
                </a>
                <Link
                  href={`/review/${sub.submission_id}`}
                  className="inline-flex min-h-[42px] items-center justify-center gap-1 rounded-lg bg-[#1E293B] px-2 text-xs font-semibold text-white hover:bg-slate-800"
                >
                  <FileText className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                  <span>Open</span>
                </Link>
              </div>
            </div>
          ))}
          {completedSubmissions.length === 0 && activeSubmissions.length === 0 && (
            <div className="px-4 py-10 text-center text-sm text-[#475569]">
              No scripts processed yet. Drop a photo or PDF above to start.
            </div>
          )}
        </div>

        {/* Desktop Table (>= md) */}
        <div className="hidden overflow-x-auto md:block">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-200 bg-white text-[11px] font-semibold uppercase tracking-wider text-[#475569]">
              <tr>
                <th className="px-5 py-3">Script</th>
                <th className="px-4 py-3">Engine</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Speed &amp; Cost</th>
                <th className="px-5 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {completedSubmissions.map((sub) => (
                <tr key={sub.submission_id} className="transition-colors hover:bg-slate-50/70">
                  <td className="px-5 py-3">
                    <div className="max-w-[280px] truncate font-semibold text-[#0F172A]">
                      {sub.original_filename}
                    </div>
                    <div className="mt-0.5 text-xs text-[#475569]">
                      {sub.roll_number} &middot;{" "}
                      <span className="font-mono">{sub.submission_id}</span>
                      {sub.needs_review_count > 0 && (
                        <span className="ml-2 inline-flex items-center gap-0.5 rounded-full bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800">
                          <AlertTriangle className="h-2.5 w-2.5" aria-hidden="true" />
                          {sub.needs_review_count}
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    <span className="rounded-md bg-slate-100 px-2 py-1 text-xs font-medium text-[#334155]">
                      {formatEngineLabel(sub.engine_used)}
                    </span>
                  </td>
                  <td className="px-4 py-3">{renderStatusBadge(sub.status)}</td>
                  <td className="px-4 py-3 font-mono text-xs text-[#334155]">
                    {sub.wall_time_sec !== null && sub.wall_time_sec !== undefined ? (
                      <div>
                        <span className="font-semibold text-[#0F172A]">
                          {sub.wall_time_sec.toFixed(1)}s
                        </span>{" "}
                        <span className="text-[#475569]">
                          ({sub.ocr_time_sec?.toFixed(1) ?? "?"}s{" "}
                          {isCloudflareEngine(sub.engine_used) ? "OCR" : "GPU"})
                        </span>
                        {sub.estimated_cost_usd !== null && sub.estimated_cost_usd !== undefined && (
                          <div className="text-[11px] text-[#475569]">
                            ${sub.estimated_cost_usd.toFixed(4)}
                          </div>
                        )}
                      </div>
                    ) : (
                      <span className="text-slate-400">—</span>
                    )}
                  </td>
                  <td className="px-5 py-3 text-right">
                    <div className="inline-flex items-center gap-2">
                      <a
                        href={api.exportMdUrl(sub.submission_id, "clean")}
                        className="inline-flex min-h-[36px] items-center rounded-lg border border-slate-200 px-2.5 text-xs font-semibold text-[#1E293B] hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                      >
                        .MD
                      </a>
                      <a
                        href={api.exportPdfUrl(sub.submission_id)}
                        className="inline-flex min-h-[36px] items-center rounded-lg border border-slate-200 px-2.5 text-xs font-semibold text-[#1E293B] hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                      >
                        .PDF
                      </a>
                      <Link
                        href={`/review/${sub.submission_id}`}
                        className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg bg-[#1E293B] px-3 text-xs font-semibold text-white hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
                      >
                        <FileText className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>Open</span>
                      </Link>
                    </div>
                  </td>
                </tr>
              ))}
              {completedSubmissions.length === 0 && activeSubmissions.length === 0 && (
                <tr>
                  <td colSpan={5} className="px-5 py-10 text-center text-sm text-[#475569]">
                    No scripts processed yet. Drop a photo or PDF above to start.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
