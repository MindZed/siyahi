"""Segments OCR output by Question Markers across pages and maps bounding boxes accurately."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from shared.schemas import LayoutRegion, OCRDocumentResponse, RegionRef, UnclearSpan

STRUCK_PATTERN = re.compile(r"\[struck:\s*(.*?)\]", re.IGNORECASE | re.DOTALL)
ROUGH_PATTERN = re.compile(r"\[rough(?:_work)?:\s*(.*?)\]", re.IGNORECASE | re.DOTALL)
UNCLEAR_PATTERN = re.compile(r"\[unclear:\s*([^/\]]+?)/([^\]]+?)\]", re.IGNORECASE)

# Matches line-start markers like:
# "## Q1", "Q.1", "Q 2(a)", "Ans 2(b):", "Answer 3.", "Question 4(ii)"
QUESTION_MARKER_RE = re.compile(
    r"^\s*(?:#{1,4}\s*)?(?:Question|Q\.?|Ans(?:wer)?\.?)\s*(\d+(?:\s*\([a-zA-Z0-9]+\))?)\s*[:.\-\)]*\s*(.*)$",
    re.IGNORECASE,
)


@dataclass
class SegmentedQuestion:
    """Aggregated raw/clean text, tags, and source bounding boxes for one question."""

    question_no: str
    raw_lines: list[str] = field(default_factory=list)
    region_refs: list[RegionRef] = field(default_factory=list)
    diagram_crops: list[str] = field(default_factory=list)
    unclear_spans: list[UnclearSpan] = field(default_factory=list)
    struck_spans: list[str] = field(default_factory=list)

    @property
    def raw_transcript(self) -> str:
        return "\n".join(self.raw_lines).strip()

    @property
    def clean_active_text(self) -> str:
        text = STRUCK_PATTERN.sub("", self.raw_transcript)
        text = ROUGH_PATTERN.sub("", text)
        text = UNCLEAR_PATTERN.sub(lambda m: m.group(1).strip(), text)
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def normalize_question_no(raw_num: str) -> str:
    """Canonicalize '2 (a)' or '1' into 'Q2(a)' or 'Q1'."""
    compact = re.sub(r"\s+", "", raw_num).lower()
    return f"Q{compact}"


def _resolve_region_question(
    region: LayoutRegion,
    page_height: int,
    line_questions: list[str],
    fallback_q: str,
) -> str:
    """Map a region/diagram/table crop to its exact owning question on the page.

    Priority:
      1. Explicit question marker inside region.raw_text.
      2. If only one question spans the page, assign directly.
      3. Vertical Y-center band mapped proportionally to the page's line-to-question map.
    """
    if region.raw_text:
        for line in region.raw_text.splitlines():
            m = QUESTION_MARKER_RE.match(line)
            if m:
                return normalize_question_no(m.group(1))

    if not line_questions:
        return fallback_q

    unique_qs = list(dict.fromkeys(line_questions))
    if len(unique_qs) == 1:
        return unique_qs[0]

    # Map region vertical center [0..page_height] -> line index [0..len-1]
    _, y1, _, y2 = region.bbox
    y_center = (y1 + y2) / 2.0
    ratio = min(1.0, max(0.0, y_center / float(max(1, page_height))))
    est_line_idx = min(len(line_questions) - 1, int(round(ratio * (len(line_questions) - 1))))
    return line_questions[est_line_idx]


def segment_ocr_document(
    ocr: OCRDocumentResponse,
    expected_questions: list[str] | None = None,
) -> tuple[dict[str, SegmentedQuestion], dict[str, list[RegionRef]]]:
    """Segment pages line-by-line into question blocks and map crops via Y-bands."""
    segments: dict[str, SegmentedQuestion] = {}
    current_q = "UNASSIGNED"
    found_any_marker = False

    def _ensure_segment(q_no: str) -> SegmentedQuestion:
        if q_no not in segments:
            segments[q_no] = SegmentedQuestion(question_no=q_no)
        return segments[q_no]

    for page in ocr.pages:
        page_text = page.full_markdown.strip()
        if not page_text and page.regions:
            page_text = "\n\n".join(r.raw_text for r in page.regions if r.raw_text)

        line_questions: list[str] = []
        for line in page_text.splitlines():
            match = QUESTION_MARKER_RE.match(line)
            if match:
                found_any_marker = True
                current_q = normalize_question_no(match.group(1))
                seg = _ensure_segment(current_q)
                trailing = match.group(2).strip()
                if trailing:
                    seg.raw_lines.append(trailing)
            else:
                seg = _ensure_segment(current_q)
                seg.raw_lines.append(line)
            line_questions.append(current_q)

        # Assign every detected region/crop to its exact owning question (never dump all onto last Q)
        for region in page.regions:
            owner_q = _resolve_region_question(
                region=region,
                page_height=page.height,
                line_questions=line_questions,
                fallback_q=current_q,
            )
            target_seg = _ensure_segment(owner_q)
            ref = RegionRef(
                page_number=page.page_number,
                region_id=region.region_id,
                label=region.label,
                bbox=region.bbox,
            )
            if not any(
                r.page_number == ref.page_number and r.region_id == ref.region_id
                for r in target_seg.region_refs
            ):
                target_seg.region_refs.append(ref)

            # Exclude rough_work / rough margin boxes from active grading diagram crops
            if region.crop_base64 and region.label.lower() in {"diagram", "table"}:
                if region.crop_base64 not in target_seg.diagram_crops:
                    target_seg.diagram_crops.append(region.crop_base64)

            for u in region.unclear_spans:
                if not any(existing.raw_tag == u.raw_tag for existing in target_seg.unclear_spans):
                    target_seg.unclear_spans.append(u)
            for s in region.struck_spans:
                if s not in target_seg.struck_spans:
                    target_seg.struck_spans.append(s)

    # If no Q1/Ans markers existed at all (e.g., pure study notes), rename UNASSIGNED -> FULL_DOCUMENT
    if not found_any_marker and "UNASSIGNED" in segments:
        doc_seg = segments.pop("UNASSIGNED")
        doc_seg.question_no = "FULL_DOCUMENT"
        segments["FULL_DOCUMENT"] = doc_seg

    # Ensure every expected rubric question exists (even if unanswered by the student)
    if expected_questions:
        for q_no in expected_questions:
            _ensure_segment(q_no)

    # Extract any tags directly from accumulated raw lines if region-level extraction missed them
    for seg in segments.values():
        raw = seg.raw_transcript
        for m in STRUCK_PATTERN.finditer(raw):
            val = m.group(1).strip()
            if val and val not in seg.struck_spans:
                seg.struck_spans.append(val)
        for m in UNCLEAR_PATTERN.finditer(raw):
            tag = m.group(0)
            if not any(u.raw_tag == tag for u in seg.unclear_spans):
                seg.unclear_spans.append(
                    UnclearSpan(raw_tag=tag, alternatives=[m.group(1).strip(), m.group(2).strip()])
                )

    region_map = {q_no: seg.region_refs for q_no, seg in segments.items()}
    return segments, region_map
