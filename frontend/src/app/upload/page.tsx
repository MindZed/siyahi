import { UploadDropzone } from "@/components/UploadDropzone";

export default function UploadPage() {
  return (
    <div className="space-y-5 sm:space-y-6">
      <div className="space-y-1">
        <h1 className="text-xl font-bold tracking-tight text-[#0F172A] sm:text-2xl">
          Handwritten Script Upload &amp; OCR Queue
        </h1>
        <p className="text-sm leading-relaxed text-[#475569]">
          Upload handwritten scripts to generate clean Markdown &amp; PDFs with inline diagrams,
          or link a locked exam rubric for grading.
        </p>
      </div>
      <UploadDropzone />
    </div>
  );
}
