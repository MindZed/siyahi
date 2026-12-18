"""Deterministic Marks Aggregator: parses examiner margin marks & audits cover-sheet totals."""

from __future__ import annotations

import re
from typing import Optional

from backend.question_segmenter import normalize_question_no
from shared.schemas import (
    ExamRubric,
    MarginMarkEntry,
    MarksAggregationReport,
)

# Matches examiner margin annotations such as:
# "Q1: 4", "Q2(a) = 3.5/5", "[mark: Q3 = 2]", "Ans 4 - 5 marks", "Q.5: 1.5"
MARGIN_MARK_RE = re.compile(
    r"(?:\[mark:\s*)?(?:Question|Q\.?|Ans(?:wer)?\.?)\s*(\d+(?:\s*\([a-zA-Z0-9]+\))?)\s*[:=\-]\s*(\d+(?:\.\d+)?)(?:\s*/\s*(\d+(?:\.\d+)?))?(?:\s*marks?)?\]?",
    re.IGNORECASE,
)

# Matches cover-table total lines such as:
# "Total: 18.5", "Grand Total = 20 / 25", "Total Marks: 16"
COVER_TOTAL_RE = re.compile(
    r"(?:grand\s+)?total(?:\s+marks)?\s*[:=\-]\s*(\d+(?:\.\d+)?)(?:\s*/\s*(\d+(?:\.\d+)?))?",
    re.IGNORECASE,
)

# Matches orphan numbers written inside a [mark: 3.5] tag with no question label
UNASSIGNED_MARK_RE = re.compile(r"\[mark:\s*(\d+(?:\.\d+)?)\s*\]", re.IGNORECASE)


def parse_margin_marks_from_text(
    raw_text: str,
    source: str = "margin",
    page_number: Optional[int] = None,
) -> tuple[list[MarginMarkEntry], Optional[float], list[float]]:
    """Extract structured mark entries, explicit cover total, and unassigned orphan marks."""
    entries: list[MarginMarkEntry] = []
    unassigned: list[float] = []
    cover_total: Optional[float] = None

    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        matched_q = False
        for m in MARGIN_MARK_RE.finditer(stripped):
            matched_q = True
            q_no = normalize_question_no(m.group(1))
            marks_val = float(m.group(2))
            max_val = float(m.group(3)) if m.group(3) is not None else None
            entries.append(
                MarginMarkEntry(
                    question_no=q_no,
                    marks=marks_val,
                    max_marks=max_val,
                    page_number=page_number,
                    source="cover_table" if source == "cover_table" else "margin",
                    raw_text=m.group(0).strip(),
                )
            )

        if not matched_q:
            t_match = COVER_TOTAL_RE.search(stripped)
            if t_match:
                cover_total = float(t_match.group(1))
            else:
                for um in UNASSIGNED_MARK_RE.finditer(stripped):
                    unassigned.append(float(um.group(1)))

    return entries, cover_total, unassigned


def reconcile_margin_and_cover_marks(
    submission_id: str,
    roll_number: str,
    entries: list[MarginMarkEntry],
    cover_entries: Optional[list[MarginMarkEntry]] = None,
    cover_total: Optional[float] = None,
    unassigned_marks: Optional[list[float]] = None,
    rubric: Optional[ExamRubric] = None,
) -> MarksAggregationReport:
    """Strictly sum examiner-assigned marks in Python and audit against cover totals.

    Never invents or adjusts marks. Flags:
      - Duplicate margin marks for the same question
      - Per-question mismatch between margin mark and cover table entry
      - Arithmetic mismatch between computed margin_sum and written cover_total
      - Unassigned orphan marks without a question number
      - Extra attempts ignored under rubric OR / best-N choice rules
    """
    cov_list = list(cover_entries or [])
    orphans = list(unassigned_marks or [])
    review_reasons: list[str] = []

    # Detect duplicate question entries in margin marks
    counts: dict[str, int] = {}
    by_q: dict[str, MarginMarkEntry] = {}
    duplicate_questions: list[str] = []
    for ent in entries:
        q_norm = normalize_question_no(ent.question_no) if not ent.question_no.upper().startswith("Q") else ent.question_no.upper()
        counts[q_norm] = counts.get(q_norm, 0) + 1
        if counts[q_norm] == 2:
            duplicate_questions.append(q_norm)
        # Keep the latest entry deterministically while flagging the duplicate for human check
        by_q[q_norm] = ent.model_copy(update={"question_no": q_norm})

    if duplicate_questions:
        review_reasons.append(
            f"Duplicate margin marks found for: {', '.join(duplicate_questions)} — verify which score stands"
        )

    # Check per-question consistency against cover table
    mismatched_questions: list[str] = []
    cov_by_q: dict[str, MarginMarkEntry] = {}
    for c_ent in cov_list:
        q_norm = normalize_question_no(c_ent.question_no) if not c_ent.question_no.upper().startswith("Q") else c_ent.question_no.upper()
        cov_by_q[q_norm] = c_ent.model_copy(update={"question_no": q_norm})
        if q_norm in by_q and abs(by_q[q_norm].marks - c_ent.marks) > 1e-6:
            mismatched_questions.append(q_norm)
            review_reasons.append(
                f"{q_norm}: margin mark ({by_q[q_norm].marks}) != cover table ({c_ent.marks})"
            )
        elif q_norm not in by_q:
            mismatched_questions.append(q_norm)
            review_reasons.append(
                f"{q_norm}: present on cover table ({c_ent.marks}) but missing in margin marks"
            )

    for q_norm, m_ent in by_q.items():
        if cov_by_q and q_norm not in cov_by_q:
            mismatched_questions.append(q_norm)
            review_reasons.append(
                f"{q_norm}: present in margin marks ({m_ent.marks}) but missing on cover table"
            )

    if orphans:
        review_reasons.append(
            f"Unassigned margin mark(s) without question label: {orphans}"
        )

    # Apply rubric OR / best-N choice rules when summing margin marks
    counted_questions: list[str] = []
    extra_questions: list[str] = []
    if rubric is None:
        counted_questions = list(by_q.keys())
        margin_sum = round(sum(by_q[q].marks for q in counted_questions), 2)
    else:
        grouped_q: dict[str, list[str]] = {}
        ungrouped_q: list[str] = []
        rubric_map = {q.question_no.upper(): q for q in rubric.questions}
        for q_no in by_q:
            qr = rubric_map.get(q_no)
            if qr and qr.choice_group and qr.choice_group in rubric.choice_group_limits:
                grouped_q.setdefault(qr.choice_group, []).append(q_no)
            else:
                ungrouped_q.append(q_no)

        for grp_name, q_list in grouped_q.items():
            limit = max(0, rubric.choice_group_limits[grp_name])
            ranked = sorted(q_list, key=lambda qn: by_q[qn].marks, reverse=True)
            counted_questions.extend(ranked[:limit])
            extra_questions.extend(ranked[limit:])

        if rubric.max_attempts is not None and len(ungrouped_q) > rubric.max_attempts:
            ranked_u = sorted(ungrouped_q, key=lambda qn: by_q[qn].marks, reverse=True)
            counted_questions.extend(ranked_u[: rubric.max_attempts])
            extra_questions.extend(ranked_u[rubric.max_attempts :])
        else:
            counted_questions.extend(ungrouped_q)

        margin_sum = round(sum(by_q[q].marks for q in counted_questions), 2)
        if extra_questions:
            review_reasons.append(
                f"Extra attempt(s) excluded by choice rule: {', '.join(extra_questions)}"
            )

    # Compare computed margin_sum against cover_total
    discrepancy: Optional[float] = None
    is_matched: Optional[bool] = None
    if cover_total is not None:
        discrepancy = round(margin_sum - cover_total, 2)
        is_matched = abs(discrepancy) <= 1e-6
        if not is_matched:
            review_reasons.append(
                f"Addition mismatch: margin sum ({margin_sum}) != cover total ({cover_total}), diff = {discrepancy:+.2f}"
            )

    return MarksAggregationReport(
        submission_id=submission_id,
        roll_number=roll_number,
        entries=list(by_q.values()),
        cover_entries=list(cov_by_q.values()),
        counted_questions=counted_questions,
        extra_questions=extra_questions,
        margin_sum=margin_sum,
        cover_total=cover_total,
        discrepancy=discrepancy,
        is_matched=is_matched,
        duplicate_questions=duplicate_questions,
        mismatched_questions=list(dict.fromkeys(mismatched_questions)),
        unassigned_marks=orphans,
        needs_human_review=len(review_reasons) > 0,
        review_reasons=review_reasons,
    )
