"use client";

import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";

const ACTIVE_STATUSES = new Set(["queued", "preprocessing", "ocr_running", "grading"]);

export function isSubmissionActive(status: string): boolean {
  return ACTIVE_STATUSES.has(status);
}

export function isCloudflareEngine(engineUsed: string): boolean {
  return engineUsed.startsWith("cf:") || engineUsed.startsWith("cf_");
}

export function formatEngineLabel(engineUsed: string): string {
  if (engineUsed.includes("gemma-4") || engineUsed === "cf_gemma4") return "Gemma 4";
  if (engineUsed.includes("qwen3.8") || engineUsed === "cf_qwen38") return "Qwen 3.8";
  if (engineUsed.includes("Qwen3.5") || engineUsed === "vlm") return "Modal GPU";
  if (engineUsed.includes("paddle")) return "Baseline";
  return engineUsed;
}

export function estimateOcrSeconds(engineUsed: string, pageCount = 1): number {
  const pages = Math.max(1, pageCount);
  if (engineUsed.includes("gemma-4") || engineUsed === "cf_gemma4") return 10 * pages;
  if (engineUsed.includes("qwen3.8") || engineUsed === "cf_qwen38") return 30 * pages;
  if (engineUsed.includes("paddle")) return 15 * pages;
  return 20 * pages;
}

function formatStageLabel(status: string): string {
  switch (status) {
    case "queued":
      return "Queued";
    case "preprocessing":
      return "Preparing page";
    case "ocr_running":
      return "Reading handwriting";
    case "grading":
      return "Evaluating rubric";
    default:
      return status;
  }
}

interface OcrBorderLoaderProps {
  status: string;
  engineUsed: string;
  createdAt: string;
  pageCount?: number;
  children: React.ReactNode;
}

/** Animated border-beam wrapper with live elapsed timer & ETA for active OCR jobs. */
export function OcrBorderLoader({
  status,
  engineUsed,
  createdAt,
  pageCount = 1,
  children,
}: OcrBorderLoaderProps) {
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  useEffect(() => {
    const timer = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  const createdMs = Date.parse(createdAt);
  const elapsedSec = Number.isNaN(createdMs)
    ? 0
    : Math.max(0, Math.floor((nowMs - createdMs) / 1000));
  const estTotalSec = estimateOcrSeconds(engineUsed, pageCount);
  const remainingSec = Math.max(0, estTotalSec - elapsedSec);
  const progressPct = Math.min(95, Math.max(8, Math.round((elapsedSec / estTotalSec) * 100)));

  return (
    <div className="ocr-border-loader shadow-sm" role="status" aria-live="polite">
      <div className="ocr-border-loader-inner p-3.5 sm:p-4">
        {children}
        <div className="mt-3 space-y-1.5 border-t border-blue-100 pt-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="inline-flex items-center gap-1.5 font-semibold text-[#2563EB]">
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              <span>{formatStageLabel(status)}...</span>
            </span>
            <span className="font-mono text-[11px] font-medium text-[#475569]">
              {elapsedSec}s elapsed &middot;{" "}
              <span className="font-semibold text-[#0F172A]">
                {remainingSec > 0 ? `~${remainingSec}s left` : "almost done..."}
              </span>
            </span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
            <div
              className="h-full rounded-full bg-[#2563EB] transition-all duration-700 ease-out"
              style={{ width: `${progressPct}%` }}
            />
          </div>
        </div>
      </div>
    </div>
  );
}
