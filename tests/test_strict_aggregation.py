"""Tests for strict evidence-locking, Y-band diagram mapping, choice rules, multimodal crops & marks aggregator."""

from pathlib import Path
from typing import Optional

import pytest
from fastapi.testclient import TestClient

import backend.main as main_mod
from backend.config import Settings
from backend.database import Database
from backend.evaluator import (
    evaluate_question,
    evaluate_submission,
    strip_struck_spans,
    verify_student_quote,
)
from backend.grader_provider import GraderProvider, MockGraderProvider
from backend.marks_aggregator import (
    parse_margin_marks_from_text,
    reconcile_margin_and_cover_marks,
)
from backend.question_segmenter import segment_ocr_document
from shared.schemas import (
    CriterionEvaluation,
    ExamRubric,
    LayoutRegion,
    OCRDocumentResponse,
    PageOCR,
    QuestionRubric,
    RubricCriterion,
)


class CropCapturingProvider(GraderProvider):
    """Records attached diagram crops to verify multimodal forwarding."""

    def __init__(self) -> None:
        self.received_crops: list[Optional[list[str]]] = []

    async def draft_rubric(self, exam_id, subject, title, question_paper_text, model_answer_text):
        raise NotImplementedError

    async def grade_question(
        self,
        question_rubric: QuestionRubric,
        clean_active_text: str,
        diagram_crops: Optional[list[str]] = None,
    ) -> list[CriterionEvaluation]:
        self.received_crops.append(diagram_crops)
        return [
            CriterionEvaluation(
                criterion_id=c.criterion_id,
                max_points=c.max_points,
                awarded_points=c.max_points if "correct" in clean_active_text.lower() else 0.0,
                student_quote="correct answer" if "correct" in clean_active_text.lower() else None,
                quote_verified=False,
                reason="Captured crops for multimodal verification.",
            )
            for c in question_rubric.criteria
        ]


def test_y_band_multi_question_diagram_mapping_and_rough_exclusion() -> None:
    """Q1's diagram must stay with Q1 and rough_work must be excluded from active crops."""
    ocr = OCRDocumentResponse(
        submission_id="SUB_MULTI",
        engine_used="mock",
        processing_time_sec=0.2,
        pages=[
            PageOCR(
                page_number=1,
                width=1000,
                height=1000,
                full_markdown=(
                    "## Q1\n"
                    "Explain binary search tree.\n"
                    "[diagram: BST root 10 -> 5, 15]\n"
                    "[rough: scratch 1+2=3]\n"
                    "## Q2\n"
                    "Define normalization.\n"
                    "It removes redundancy."
                ),
                regions=[
                    LayoutRegion(
                        region_id="p1_r1",
                        label="diagram",
                        confidence=0.95,
                        bbox=[100, 180, 900, 380],
                        raw_text="",
                        crop_base64="UTFfRElBR1JBTQ==",
                    ),
                    LayoutRegion(
                        region_id="p1_r2",
                        label="rough_work",
                        confidence=0.80,
                        bbox=[700, 400, 950, 500],
                        raw_text="",
                        crop_base64="Uk9VR0hfV09SSw==",
                    ),
                    LayoutRegion(
                        region_id="p1_r3",
                        label="text",
                        confidence=0.93,
                        bbox=[100, 720, 900, 940],
                        raw_text="",
                    ),
                ],
            )
        ],
    )

    segments, region_map = segment_ocr_document(ocr, expected_questions=["Q1", "Q2"])
    assert segments["Q1"].diagram_crops == ["UTFfRElBR1JBTQ=="]
    assert segments["Q2"].diagram_crops == []
    assert "scratch 1+2=3" not in segments["Q1"].clean_active_text
    assert "scratch 1+2=3" not in strip_struck_spans(segments["Q1"].raw_transcript)
    assert any(r.region_id == "p1_r1" for r in region_map["Q1"])
    assert any(r.region_id == "p1_r3" for r in region_map["Q2"])


def test_short_token_quote_verification_blocks_false_substring_match() -> None:
    source = "Total frequency is 150 and mean is 11.53."
    assert verify_student_quote("1", source) is False
    assert verify_student_quote("5", source) is False
    assert verify_student_quote("15", source) is False
    assert verify_student_quote("150", source) is True
    assert verify_student_quote("11.53", source) is True
    assert verify_student_quote("11.5", source) is False
    assert verify_student_quote("11", source) is False
    assert verify_student_quote("53", source) is False


@pytest.mark.asyncio
async def test_multimodal_crop_forwarding_and_mock_diagram_safety() -> None:
    q_rubric = QuestionRubric(
        question_no="Q1",
        question_text="Draw ER diagram and give correct answer.",
        max_marks=5.0,
        question_type="diagram_heavy",
        criteria=[
            RubricCriterion(
                criterion_id="Q1_C1",
                description="Diagram drawn correctly",
                max_points=5.0,
                requires_diagram=True,
            )
        ],
    )

    cap = CropCapturingProvider()
    await evaluate_question(
        question_rubric=q_rubric,
        raw_transcript="Here is my correct answer.",
        diagram_crops=["Q1JPUF9QTkc="],
        provider=cap,
    )
    assert cap.received_crops == [["Q1JPUF9QTkc="]]

    # Offline mock grader must NEVER auto-award unverified diagram points
    mock_eval = await evaluate_question(
        question_rubric=q_rubric,
        raw_transcript="[diagram: box A -> box B]",
        diagram_crops=["Q1JPUF9QTkc="],
        provider=MockGraderProvider(),
    )
    assert mock_eval.ai_awarded_marks == 0.0
    assert mock_eval.needs_human_review is True


@pytest.mark.asyncio
async def test_choice_group_or_and_best_n_aggregation(tmp_path: Path) -> None:
    rubric = ExamRubric(
        exam_id="EXAM_CHOICE",
        subject="cs",
        title="OR Choice Test",
        total_marks=10.0,
        is_locked=True,
        choice_group_limits={"OR_1": 1},
        questions=[
            QuestionRubric(
                question_no="Q1",
                question_text="Mandatory question",
                max_marks=5.0,
                question_type="short_answer",
                criteria=[
                    RubricCriterion(
                        criterion_id="Q1_C1",
                        description="Mentions alpha",
                        max_points=5.0,
                        expected_keywords=["alpha"],
                    )
                ],
            ),
            QuestionRubric(
                question_no="Q2",
                question_text="Option A",
                max_marks=5.0,
                question_type="short_answer",
                choice_group="OR_1",
                criteria=[
                    RubricCriterion(
                        criterion_id="Q2_C1",
                        description="Mentions beta",
                        max_points=5.0,
                        expected_keywords=["beta"],
                    )
                ],
            ),
            QuestionRubric(
                question_no="Q3",
                question_text="Option B",
                max_marks=5.0,
                question_type="short_answer",
                choice_group="OR_1",
                criteria=[
                    RubricCriterion(
                        criterion_id="Q3_C1",
                        description="Mentions gamma and delta",
                        max_points=5.0,
                        expected_keywords=["gamma", "delta"],
                    )
                ],
            ),
        ],
    )
    ocr = OCRDocumentResponse(
        submission_id="SUB_CHOICE",
        engine_used="mock",
        processing_time_sec=0.1,
        pages=[
            PageOCR(
                page_number=1,
                width=800,
                height=1000,
                full_markdown=(
                    "## Q1\nalpha is defined.\n"
                    "## Q2\nbeta is explained.\n"
                    "## Q3\ngamma is noted."
                ),
                regions=[],
            )
        ],
    )
    settings = Settings(database_path=str(tmp_path / "c.db"), storage_dir=str(tmp_path / "u"), mock_gemini=True)
    report = await evaluate_submission("SUB_CHOICE", "ROLL01", rubric, ocr, settings)
    by_q = {q.question_no: q for q in report.questions}

    # Max marks = 5 (Q1) + 5 (1 from OR_1) = 10, NOT 15
    assert report.total_max_marks == 10.0
    # Q2 scores 5.0, Q3 scores 2.5 -> Q2 counted, Q3 marked extra_not_counted
    assert by_q["Q2"].attempt_status == "attempted"
    assert by_q["Q3"].attempt_status == "extra_not_counted"
    assert report.total_final_marks == 10.0


def test_marks_aggregator_discrepancy_and_api(tmp_path: Path, monkeypatch) -> None:
    raw_margin = (
        "Q1: 4\n"
        "Q2(a) = 3.5/5\n"
        "Q3: 2\n"
        "Q1: 4.5\n"
        "[mark: 1.5]\n"
    )
    entries, total_seen, orphans = parse_margin_marks_from_text(raw_margin, source="margin")
    assert len(entries) == 4
    assert total_seen is None
    assert orphans == [1.5]

    report = reconcile_margin_and_cover_marks(
        submission_id="SUB_M1",
        roll_number="CSE101",
        entries=entries,
        cover_total=9.0,
        unassigned_marks=orphans,
    )
    # Latest Q1 (4.5) + Q2(a) (3.5) + Q3 (2.0) = 10.0 != cover_total 9.0
    assert report.margin_sum == 10.0
    assert report.discrepancy == 1.0
    assert report.is_matched is False
    assert report.duplicate_questions == ["Q1"]
    assert report.needs_human_review is True

    # Test /api/marks/aggregate endpoint cleanly
    test_settings = Settings(database_path=str(tmp_path / "m.db"), storage_dir=str(tmp_path / "u"))
    monkeypatch.setattr(main_mod, "settings", test_settings)
    monkeypatch.setattr(main_mod, "db", Database(test_settings.db_path))
    client = TestClient(main_mod.app)

    resp = client.post(
        "/api/marks/aggregate",
        json={
            "submission_id": "SUB_M2",
            "roll_number": "CSE102",
            "raw_margin_text": "Q1: 5\nQ2: 3.5\n",
            "raw_cover_text": "Q1: 5\nQ2: 3.5\nTotal: 8.5\n",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["margin_sum"] == 8.5
    assert data["cover_total"] == 8.5
    assert data["is_matched"] is True
    assert data["needs_human_review"] is False
