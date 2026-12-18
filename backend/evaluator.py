"""Deterministic evidence-locked rubric evaluator, quote verifier, and choice-group aggregator."""

from __future__ import annotations

import inspect
import itertools
import re
from typing import Optional

from rapidfuzz import fuzz

from backend.config import Settings
from backend.database import Database
from backend.grader_provider import GraderProvider, get_grader_provider
from backend.question_segmenter import SegmentedQuestion, segment_ocr_document
from shared.schemas import (
    CriterionEvaluation,
    EvaluationReport,
    ExamRubric,
    OCRDocumentResponse,
    QuestionEvaluation,
    QuestionRubric,
)

STRUCK_PATTERN = re.compile(r"\[struck:\s*(.*?)\]", re.IGNORECASE | re.DOTALL)
ROUGH_PATTERN = re.compile(r"\[rough(?:_work)?:\s*(.*?)\]", re.IGNORECASE | re.DOTALL)
UNCLEAR_PATTERN = re.compile(r"\[unclear:\s*([^/\]]+?)/([^\]]+?)\]", re.IGNORECASE)
SHORT_QUOTE_MAX_LEN = 12


def strip_struck_spans(raw_text: str) -> str:
    """Remove [struck: ...] and [rough: ...] spans AND their enclosed excluded student text."""
    cleaned = STRUCK_PATTERN.sub("", raw_text)
    cleaned = ROUGH_PATTERN.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def normalize_for_quote_check(text: str) -> str:
    """Normalize whitespace and casing while preserving math symbols and digits."""
    lowered = text.lower().strip()
    lowered = re.sub(r"\s+", " ", lowered)
    return lowered


def verify_student_quote(
    student_quote: Optional[str],
    clean_active_text: str,
    threshold: float = 85.0,
) -> bool:
    """Verify student_quote exists in clean_active_text with strict short-token guard.

    - Short tokens/numbers (<= 12 chars) require an exact boundary match so '1' or '5'
      never falsely matches inside '150' or '11.53'.
    - Longer prose (> 12 chars) checks exact substring first, then >= threshold partial ratio.
    """
    if not student_quote or not student_quote.strip():
        return False
    norm_quote = normalize_for_quote_check(student_quote)
    norm_source = normalize_for_quote_check(clean_active_text)
    if not norm_quote or not norm_source:
        return False

    if len(norm_quote) <= SHORT_QUOTE_MAX_LEN:
        # Reject partial hits inside words, integers, or decimals (e.g. '11.5' in '11.53'),
        # while allowing sentence-ending punctuation such as '11.53.' at end of a sentence.
        boundary_re = re.compile(
            rf"(?<![a-z0-9])(?<!\d\.){re.escape(norm_quote)}(?![a-z0-9]|\.\d)",
            re.IGNORECASE,
        )
        return bool(boundary_re.search(norm_source))

    if norm_quote in norm_source:
        return True
    score = fuzz.partial_ratio(norm_quote, norm_source)
    return float(score) >= threshold


def build_unclear_candidate_variants(raw_text: str, max_variants: int = 3) -> list[str]:
    """Expand [unclear: a/b] tags into up to `max_variants` unique clean active strings."""
    active_template = strip_struck_spans(raw_text)
    matches = list(UNCLEAR_PATTERN.finditer(active_template))
    if not matches:
        return [active_template]

    capped = matches[:3]
    options_per_match = [[m.group(1).strip(), m.group(2).strip()] for m in capped]

    variants: list[str] = []
    for combo in itertools.product(*options_per_match):
        out = active_template
        for m, chosen in zip(capped, combo):
            out = out.replace(m.group(0), chosen, 1)
        out = UNCLEAR_PATTERN.sub(lambda m: m.group(1).strip(), out)
        out = re.sub(r"[ \t]{2,}", " ", out).strip()
        if out not in variants:
            variants.append(out)
        if len(variants) >= max_variants:
            break
    return variants


async def _call_provider_grade(
    provider: GraderProvider,
    question_rubric: QuestionRubric,
    clean_active_text: str,
    diagram_crops: list[str],
) -> list[CriterionEvaluation]:
    """Invoke provider.grade_question while remaining compatible with 2-arg custom fakes."""
    sig = inspect.signature(provider.grade_question)
    if "diagram_crops" in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    ):
        return await provider.grade_question(
            question_rubric, clean_active_text, diagram_crops=diagram_crops or None
        )
    return await provider.grade_question(question_rubric, clean_active_text)


def _finalize_criteria(
    raw_criteria: list[CriterionEvaluation],
    question_rubric: QuestionRubric,
    clean_active_text: str,
    strict_evidence_lock: bool = True,
) -> tuple[list[CriterionEvaluation], float, list[str]]:
    """Clamp scores, enforce evidence-locked quote verification, and sum in Python."""
    by_id = {c.criterion_id: c for c in raw_criteria}
    final_criteria: list[CriterionEvaluation] = []
    warnings: list[str] = []

    for rub_c in question_rubric.criteria:
        c = by_id.get(rub_c.criterion_id)
        if c is None:
            final_criteria.append(
                CriterionEvaluation(
                    criterion_id=rub_c.criterion_id,
                    max_points=rub_c.max_points,
                    awarded_points=0.0,
                    student_quote=None,
                    quote_verified=False,
                    reason="Criterion omitted by grader; defaulted to 0.",
                )
            )
            continue

        proposed = round(min(max(0.0, float(c.awarded_points)), rub_c.max_points), 2)
        verified = verify_student_quote(c.student_quote, clean_active_text)
        awarded = proposed
        unverified_held = False
        held_pts = 0.0
        reason = c.reason

        if proposed > 0.0 and not verified:
            if strict_evidence_lock:
                unverified_held = True
                held_pts = proposed
                awarded = 0.0
                reason = (
                    f"{c.reason} [HELD {held_pts} pts: student quote not verified in active text]"
                ).strip()
                warnings.append(
                    f"Unverified student quote on {rub_c.criterion_id} — held {held_pts} pts pending teacher review"
                )
            else:
                warnings.append(f"Unverified student quote on {rub_c.criterion_id}")

        final_criteria.append(
            CriterionEvaluation(
                criterion_id=rub_c.criterion_id,
                max_points=rub_c.max_points,
                awarded_points=awarded,
                student_quote=c.student_quote,
                quote_verified=verified,
                unverified_quote_held=unverified_held,
                held_points=held_pts,
                reason=reason,
            )
        )

    total = round(min(question_rubric.max_marks, sum(c.awarded_points for c in final_criteria)), 2)
    return final_criteria, total, warnings


def apply_choice_and_total_rules(
    question_evals: list[QuestionEvaluation],
    rubric: Optional[ExamRubric] = None,
) -> tuple[float, float, float]:
    """Deterministically apply OR-choice groups & best-N max_attempts without double counting.

    Returns (total_max_marks, total_ai_marks, total_final_marks).
    """
    # Reset extra_not_counted so regrade/override recalculates cleanly from current scores
    for q in question_evals:
        has_content = bool(q.clean_active_text.strip()) or bool(q.diagram_crops)
        if not has_content and q.final_marks == 0.0 and q.ai_awarded_marks == 0.0:
            q.attempt_status = "unattempted"
        else:
            q.attempt_status = "attempted"

    if rubric is None:
        return (
            round(sum(q.max_marks for q in question_evals), 2),
            round(sum(q.ai_awarded_marks for q in question_evals), 2),
            round(sum(q.final_marks for q in question_evals), 2),
        )

    by_no = {q.question_no: q for q in question_evals}
    order_idx = {q.question_no: idx for idx, q in enumerate(question_evals)}
    counted_nos: set[str] = set()
    total_max = 0.0

    # 1. Per choice_group OR / best-K rules
    grouped_rubrics: dict[str, list[QuestionRubric]] = {}
    ungrouped_rubrics: list[QuestionRubric] = []
    for qr in rubric.questions:
        if qr.choice_group and qr.choice_group in rubric.choice_group_limits:
            grouped_rubrics.setdefault(qr.choice_group, []).append(qr)
        else:
            ungrouped_rubrics.append(qr)

    for grp_name, grp_questions in grouped_rubrics.items():
        limit = max(0, rubric.choice_group_limits[grp_name])
        grp_evals = [by_no[qr.question_no] for qr in grp_questions if qr.question_no in by_no]
        # Keep highest-scoring attempts; tie-break by original rubric order
        ranked = sorted(
            grp_evals,
            key=lambda q: (
                q.attempt_status != "unattempted",
                q.final_marks,
                q.ai_awarded_marks,
                -order_idx.get(q.question_no, 0),
            ),
            reverse=True,
        )
        for q in ranked[:limit]:
            counted_nos.add(q.question_no)
        for q in ranked[limit:]:
            if q.attempt_status == "attempted":
                q.attempt_status = "extra_not_counted"

        top_maxes = sorted((qr.max_marks for qr in grp_questions), reverse=True)
        total_max += sum(top_maxes[:limit])

    # 2. Ungrouped questions (with optional global max_attempts best-N rule)
    ungrouped_evals = [by_no[qr.question_no] for qr in ungrouped_rubrics if qr.question_no in by_no]
    if rubric.max_attempts is not None and len(ungrouped_evals) > rubric.max_attempts:
        ranked_u = sorted(
            ungrouped_evals,
            key=lambda q: (
                q.attempt_status != "unattempted",
                q.final_marks,
                q.ai_awarded_marks,
                -order_idx.get(q.question_no, 0),
            ),
            reverse=True,
        )
        for q in ranked_u[: rubric.max_attempts]:
            counted_nos.add(q.question_no)
        for q in ranked_u[rubric.max_attempts :]:
            if q.attempt_status == "attempted":
                q.attempt_status = "extra_not_counted"
        top_u_max = sorted((qr.max_marks for qr in ungrouped_rubrics), reverse=True)
        total_max += sum(top_u_max[: rubric.max_attempts])
    else:
        for q in ungrouped_evals:
            counted_nos.add(q.question_no)
        total_max += sum(qr.max_marks for qr in ungrouped_rubrics)

    total_ai = sum(q.ai_awarded_marks for q in question_evals if q.question_no in counted_nos)
    total_final = sum(q.final_marks for q in question_evals if q.question_no in counted_nos)
    return round(total_max, 2), round(total_ai, 2), round(total_final, 2)


async def evaluate_question(
    question_rubric: QuestionRubric,
    raw_transcript: str,
    diagram_crops: list[str],
    provider: GraderProvider,
    strict_evidence_lock: bool = True,
) -> QuestionEvaluation:
    """Evaluate a single question with strict evidence-locking, diagram crops & Delta_y routing."""
    variants = build_unclear_candidate_variants(raw_transcript, max_variants=3)
    primary_clean = variants[0] if variants else strip_struck_spans(raw_transcript)

    if not primary_clean.strip() and not diagram_crops:
        empty_criteria = [
            CriterionEvaluation(
                criterion_id=c.criterion_id,
                max_points=c.max_points,
                awarded_points=0.0,
                student_quote=None,
                quote_verified=False,
                reason="No active student response detected.",
            )
            for c in question_rubric.criteria
        ]
        return QuestionEvaluation(
            question_no=question_rubric.question_no,
            max_marks=question_rubric.max_marks,
            ai_awarded_marks=0.0,
            final_marks=0.0,
            raw_transcript=raw_transcript,
            clean_active_text="",
            attempt_status="unattempted",
            mark_spread_delta=0.0,
            needs_human_review=False,
            review_reasons=[],
            criteria_breakdown=empty_criteria,
            diagram_crops=[],
        )

    raw_crit = await _call_provider_grade(provider, question_rubric, primary_clean, diagram_crops)
    criteria_breakdown, primary_score, quote_warnings = _finalize_criteria(
        raw_crit, question_rubric, primary_clean, strict_evidence_lock=strict_evidence_lock
    )

    # Sensitivity Check across unclear alternatives (Delta_y)
    variant_scores = [primary_score]
    for alt_clean in variants[1:]:
        alt_raw = await _call_provider_grade(provider, question_rubric, alt_clean, diagram_crops)
        _, alt_score, _ = _finalize_criteria(
            alt_raw, question_rubric, alt_clean, strict_evidence_lock=strict_evidence_lock
        )
        variant_scores.append(alt_score)

    mark_spread_delta = round(max(variant_scores) - min(variant_scores), 2)
    sensitivity_threshold = max(0.5, round(0.10 * question_rubric.max_marks, 2))

    review_reasons: list[str] = list(quote_warnings)
    if mark_spread_delta >= sensitivity_threshold or (
        "[unclear:" in raw_transcript.lower() and mark_spread_delta > 0.0
    ):
        review_reasons.append(
            f"Mark Spread Δŷ = {mark_spread_delta} >= {sensitivity_threshold} on ambiguous text"
        )

    has_diagram = bool(diagram_crops) or "[diagram:" in raw_transcript.lower() or any(
        c.requires_diagram for c in question_rubric.criteria
    )
    if has_diagram and (diagram_crops or "[diagram:" in raw_transcript.lower()):
        review_reasons.append("Diagram/Table crop detected — verify visually")
    elif any(c.requires_diagram for c in question_rubric.criteria) and not diagram_crops:
        review_reasons.append("Rubric requires diagram but no crop was detected — check scan")

    if (
        question_rubric.question_type == "short_answer"
        and question_rubric.max_marks <= 2.0
        and 0.0 < primary_score < question_rubric.max_marks
    ):
        review_reasons.append("Short-answer partial credit awarded — quick check recommended")

    return QuestionEvaluation(
        question_no=question_rubric.question_no,
        max_marks=question_rubric.max_marks,
        ai_awarded_marks=primary_score,
        final_marks=primary_score,
        raw_transcript=raw_transcript,
        clean_active_text=primary_clean,
        attempt_status="attempted",
        mark_spread_delta=mark_spread_delta,
        needs_human_review=len(review_reasons) > 0,
        review_reasons=review_reasons,
        criteria_breakdown=criteria_breakdown,
        diagram_crops=diagram_crops,
    )


async def evaluate_submission(
    submission_id: str,
    roll_number: str,
    rubric: ExamRubric,
    ocr: OCRDocumentResponse,
    settings: Settings,
    db: Optional[Database] = None,
    provider: Optional[GraderProvider] = None,
    strict_evidence_lock: bool = True,
) -> EvaluationReport:
    """Segment an OCR document against a locked rubric and grade with choice-group totals."""
    active_provider = provider or get_grader_provider(settings, db=db)
    expected_nos = [q.question_no for q in rubric.questions]
    segments, _ = segment_ocr_document(ocr, expected_questions=expected_nos)

    question_evals: list[QuestionEvaluation] = []
    for q_rubric in rubric.questions:
        seg: Optional[SegmentedQuestion] = segments.get(q_rubric.question_no)
        raw_transcript = seg.raw_transcript if seg else ""
        diagram_crops = seg.diagram_crops if seg else []
        q_eval = await evaluate_question(
            question_rubric=q_rubric,
            raw_transcript=raw_transcript,
            diagram_crops=diagram_crops,
            provider=active_provider,
            strict_evidence_lock=strict_evidence_lock,
        )
        question_evals.append(q_eval)

    total_max, total_ai, total_final = apply_choice_and_total_rules(question_evals, rubric=rubric)
    return EvaluationReport(
        submission_id=submission_id,
        exam_id=rubric.exam_id,
        roll_number=roll_number,
        subject=rubric.subject,
        total_max_marks=total_max,
        total_ai_marks=total_ai,
        total_final_marks=total_final,
        needs_review_count=sum(1 for q in question_evals if q.needs_human_review),
        questions=question_evals,
    )


async def regrade_single_question(
    report: EvaluationReport,
    rubric: ExamRubric,
    question_no: str,
    edited_transcript: str,
    teacher_note: str,
    settings: Settings,
    db: Optional[Database] = None,
    provider: Optional[GraderProvider] = None,
    strict_evidence_lock: bool = True,
) -> EvaluationReport:
    """Save a manual transcript edit and re-run deterministic grading for one question."""
    q_rubric = next((q for q in rubric.questions if q.question_no == question_no), None)
    if not q_rubric:
        raise ValueError(f"Question '{question_no}' not found in rubric '{rubric.exam_id}'.")

    existing_q = next((q for q in report.questions if q.question_no == question_no), None)
    prev_marks = existing_q.final_marks if existing_q else 0.0
    crops = existing_q.diagram_crops if existing_q else []

    active_provider = provider or get_grader_provider(settings, db=db)
    regraded = await evaluate_question(
        question_rubric=q_rubric,
        raw_transcript=edited_transcript,
        diagram_crops=crops,
        provider=active_provider,
        strict_evidence_lock=strict_evidence_lock,
    )
    regraded.override_note = teacher_note or "Re-graded after manual transcript edit"

    updated_questions = [
        regraded if q.question_no == question_no else q for q in report.questions
    ]
    if existing_q is None:
        updated_questions.append(regraded)

    if db:
        db.add_audit_override(
            submission_id=report.submission_id,
            question_no=question_no,
            previous_marks=prev_marks,
            new_marks=regraded.final_marks,
            edited_transcript=edited_transcript,
            teacher_note=regraded.override_note,
        )

    total_max, total_ai, total_final = apply_choice_and_total_rules(
        updated_questions, rubric=rubric
    )
    return EvaluationReport(
        submission_id=report.submission_id,
        exam_id=report.exam_id,
        roll_number=report.roll_number,
        subject=report.subject,
        total_max_marks=total_max,
        total_ai_marks=total_ai,
        total_final_marks=total_final,
        needs_review_count=sum(1 for q in updated_questions if q.needs_human_review),
        questions=updated_questions,
    )
