"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowRight, Download, Lock, SlidersHorizontal } from "lucide-react";
import { UploadDropzone } from "@/components/UploadDropzone";
import { api } from "@/lib/api";
import type { ExamListItem } from "@/types/schemas";

export default function HomePage() {
  const [exams, setExams] = useState<ExamListItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listExams()
      .then(setExams)
      .catch((err: Error) => setError(err.message));
  }, []);

  return (
    <div className="space-y-5 sm:space-y-6">
      {/* Compact Clean Header */}
      <section className="flex flex-col justify-between gap-3 sm:flex-row sm:items-end">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-[#0F172A] sm:text-2xl">
            Handwritten Script OCR
          </h1>
          <p className="mt-1 text-sm text-[#475569]">
            Convert handwritten pages into structured Markdown &amp; PDFs with inline diagram crops.
          </p>
        </div>

        <Link
          href="/setup"
          className="inline-flex min-h-[40px] shrink-0 items-center justify-center gap-2 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-[#1E293B] shadow-sm transition-colors hover:bg-slate-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 sm:w-auto"
        >
          <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Exam Setup</span>
        </Link>
      </section>

      {error && (
        <div
          role="alert"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm font-medium text-red-800"
        >
          Backend connection error: {error}
        </div>
      )}

      {/* Primary Dropzone + Active Border Loaders + Queue */}
      <UploadDropzone />

      {/* Exam Rubrics (compact) */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="text-sm font-bold text-[#0F172A]">Exam Rubrics</h2>
          <Link
            href="/setup"
            className="inline-flex min-h-[36px] items-center gap-1 rounded-lg px-2 text-xs font-semibold text-[#2563EB] hover:bg-blue-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600"
          >
            <span>Manage</span>
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Link>
        </div>
        {exams.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-200 px-4 py-5 text-center text-xs text-[#475569]">
            No rubrics yet — standalone OCR works right above. Set up a rubric in{" "}
            <Link href="/setup" className="font-semibold text-[#2563EB] hover:underline">
              Exam Setup
            </Link>{" "}
            when you are ready for grading.
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3">
            {exams.map((ex) => (
              <div
                key={ex.exam_id}
                className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5 text-sm font-semibold text-[#0F172A]">
                    <span className="truncate">{ex.title}</span>
                    {ex.is_locked && (
                      <Lock className="h-3.5 w-3.5 shrink-0 text-[#1E293B]" aria-label="Locked" />
                    )}
                  </div>
                  <div className="mt-0.5 truncate text-xs text-[#475569]">
                    {ex.subject} &middot; {ex.total_marks} marks &middot; {ex.submission_count}{" "}
                    scripts
                  </div>
                </div>
                <a
                  href={api.exportCsvUrl(ex.exam_id)}
                  className="inline-flex min-h-[38px] shrink-0 items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 text-xs font-semibold text-[#1E293B] hover:bg-slate-100"
                >
                  <Download className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>CSV</span>
                </a>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
