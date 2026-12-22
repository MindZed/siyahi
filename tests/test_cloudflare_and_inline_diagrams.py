"""Tests for Cloudflare OCR helper utilities and inline diagram Markdown placement."""

from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image

from backend.cloudflare_client import (
    _build_layout_context_block,
    _extract_vlm_diagram_crops,
)
from backend.document_renderer import (
    build_markdown_variants,
    render_pen_to_print_pdf,
    save_diagram_crops,
)
from shared.schemas import LayoutRegion, OCRDocumentResponse, PageOCR


def _dummy_png_b64() -> str:
    img = Image.new("RGB", (20, 20), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_inline_diagram_marker_stays_in_original_position() -> None:
    crop_b64 = _dummy_png_b64()
    ocr = OCRDocumentResponse(
        submission_id="SUB_test1",
        engine_used="cf:@cf/google/gemma-4-26b-a4b-it",
        processing_time_sec=1.2,
        pages=[
            PageOCR(
                page_number=1,
                width=1000,
                height=1400,
                full_markdown=(
                    "## Q1\n"
                    "Start of answer.\n\n"
                    "[[DIAGRAM:p1_r2:Flowchart A -> B]]\n\n"
                    "Conclusion after diagram."
                ),
                regions=[
                    LayoutRegion(
                        region_id="p1_r2",
                        label="diagram",
                        confidence=0.92,
                        bbox=[100, 300, 800, 700],
                        raw_text="[diagram: Flowchart A -> B]",
                        clean_active_text="[diagram: Flowchart A -> B]",
                        crop_base64=crop_b64,
                    )
                ],
            )
        ],
    )
    clean_md, annotated_md = build_markdown_variants(ocr, crops_rel_dir="crops")
    expected_link = "![Diagram p1_r2 — Flowchart A -> B](crops/p1_r2.png)"
    assert expected_link in clean_md
    assert clean_md.index("Start of answer.") < clean_md.index(expected_link) < clean_md.index("Conclusion after diagram.")
    assert clean_md.count("crops/p1_r2.png") == 1
    assert expected_link in annotated_md


def test_inline_diagram_tag_replaces_in_order_and_appends_leftover() -> None:
    crop_b64 = _dummy_png_b64()
    ocr = OCRDocumentResponse(
        submission_id="SUB_test2",
        engine_used="vlm",
        processing_time_sec=2.0,
        pages=[
            PageOCR(
                page_number=1,
                width=1000,
                height=1000,
                full_markdown=(
                    "Before.\n\n"
                    "[diagram: Binary tree root P | box: 100,100,400,900]\n\n"
                    "After."
                ),
                regions=[
                    LayoutRegion(
                        region_id="p1_d1",
                        label="diagram",
                        confidence=0.9,
                        bbox=[100, 100, 900, 400],
                        crop_base64=crop_b64,
                    ),
                    LayoutRegion(
                        region_id="p1_d2",
                        label="diagram",
                        confidence=0.85,
                        bbox=[100, 600, 900, 900],
                        crop_base64=crop_b64,
                    ),
                ],
            )
        ],
    )
    clean_md, _ = build_markdown_variants(ocr, crops_rel_dir="crops")
    first_link = "![Diagram p1_d1 — Binary tree root P](crops/p1_d1.png)"
    leftover_link = "![Diagram p1_d2](crops/p1_d2.png)"
    assert "| box:" not in clean_md
    assert clean_md.index("Before.") < clean_md.index(first_link) < clean_md.index("After.")
    assert clean_md.index("After.") < clean_md.index(leftover_link)


def test_extract_vlm_diagram_crops_creates_padded_png_region(tmp_path: Path) -> None:
    img_path = tmp_path / "page1.png"
    Image.new("RGB", (1000, 1000), "white").save(img_path)

    raw_md = (
        "## Q2\n"
        "[diagram: Box A arrow Box B | box: 200,150,500,850]\n"
        "End."
    )
    updated_md, regions = _extract_vlm_diagram_crops(
        page_number=1,
        image_path=img_path,
        width=1000,
        height=1000,
        markdown_text=raw_md,
        existing_regions=[],
    )
    assert len(regions) == 1
    r = regions[0]
    assert r.label == "diagram"
    assert r.crop_base64
    assert f"[[DIAGRAM:{r.region_id}:Box A arrow Box B]]" in updated_md
    # Proportional padding expands slightly beyond raw [150, 200, 850, 500]
    assert r.bbox[0] < 150 and r.bbox[1] < 200
    assert r.bbox[2] > 850 and r.bbox[3] > 500


def test_layout_context_block_includes_diagram_marker_instructions() -> None:
    regions = [
        LayoutRegion(
            region_id="p1_r1",
            label="diagram",
            confidence=0.95,
            bbox=[100, 200, 900, 600],
        )
    ]
    ctx = _build_layout_context_block(regions, width=1000, height=1000)
    assert "PP-DocLayoutV3" in ctx
    assert "p1_r1" in ctx
    assert "[[DIAGRAM:<region_id>]]" in ctx


def test_pdf_renders_inline_diagram_image_successfully(tmp_path: Path) -> None:
    crop_img = Image.new("RGB", (320, 180), "lightblue")
    buf = io.BytesIO()
    crop_img.save(buf, format="PNG")
    crop_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    ocr = OCRDocumentResponse(
        submission_id="SUB_pdf_inline",
        engine_used="cf:@cf/qwen/qwen3.8-27b",
        processing_time_sec=1.0,
        pages=[
            PageOCR(
                page_number=1,
                width=1000,
                height=1400,
                full_markdown=(
                    "## Q1\n"
                    "Paragraph before diagram.\n\n"
                    "[[DIAGRAM:p1_r1:Block diagram]]\n\n"
                    "Paragraph after diagram."
                ),
                regions=[
                    LayoutRegion(
                        region_id="p1_r1",
                        label="diagram",
                        confidence=0.95,
                        bbox=[100, 300, 800, 700],
                        crop_base64=crop_b64,
                    )
                ],
            )
        ],
    )
    crops_dir = tmp_path / "crops"
    saved = save_diagram_crops(ocr, crops_dir)
    assert "p1_r1" in saved and saved["p1_r1"].exists()

    clean_md, _ = build_markdown_variants(ocr, crops_rel_dir="crops")
    pdf_path = tmp_path / "out.pdf"
    render_pen_to_print_pdf(clean_md, pdf_path, title="Inline Test", crops_dir=crops_dir)
    assert pdf_path.exists()
    assert pdf_path.stat().st_size > 2000
    # Verify PDF contains an embedded XObject Image stream
    raw_pdf = pdf_path.read_bytes()
    assert b"/Subtype /Image" in raw_pdf


def test_nine_fragmented_vlm_boxes_merge_into_single_diagram_crop(tmp_path: Path) -> None:
    """Regression test from real OS scheduler script (SUB_4bc1b5f2, 2539x3382)."""
    w, h = 2539, 3382
    img_path = tmp_path / "os_script.png"
    Image.new("RGB", (w, h), "white").save(img_path)

    # Convert pixel boxes back to normalized 0..1000 [y1,x1,y2,x2]
    px_boxes = [
        ("box labeled partially executed", [962, 534, 1715, 902]),
        ("arrow swapped out to ready queue", [493, 805, 1055, 1088]),
        ("arrow ready queue to CPU", [924, 1008, 1741, 1257]),
        ("arrow CPU to end", [1940, 1076, 2426, 1223]),
        ("arrow CPU to I/O waiting queues", [1331, 1143, 2020, 1460]),
        ("arrow I/O waiting queues to I/O", [721, 1380, 1411, 1629]),
        ("arrow I/O to ready queue", [670, 1380, 1030, 1629]),
        ("arrow CPU to swap out", [1635, 602, 2020, 817]),
        ("arrow swap in to ready queue", [518, 602, 877, 817]),
    ]
    lines = ["# Medium Term Scheduler", ""]
    for desc, (x1, y1, x2, y2) in px_boxes:
        ny1, nx1 = int(round(y1 / h * 1000)), int(round(x1 / w * 1000))
        ny2, nx2 = int(round(y2 / h * 1000)), int(round(x2 / w * 1000))
        lines.append(f"[diagram: {desc} | box: {ny1},{nx1},{ny2},{nx2}]")
    lines.append("\nExplanation after diagram.")
    raw_md = "\n".join(lines)

    updated_md, regions = _extract_vlm_diagram_crops(
        page_number=1,
        image_path=img_path,
        width=w,
        height=h,
        markdown_text=raw_md,
        existing_regions=[],
    )
    assert len(regions) == 1
    r = regions[0]
    assert r.label == "diagram"
    assert r.crop_base64
    # Merged box should span the full diagram (around x: 493..2426, y: 534..1629 + padding)
    assert r.bbox[0] <= 500 and r.bbox[2] >= 2420
    assert r.bbox[1] <= 540 and r.bbox[3] >= 1620
    assert updated_md.count("[[DIAGRAM:") == 1
    assert "Explanation after diagram." in updated_md


def test_identical_unclear_collapses_and_latex_arrows_render() -> None:
    from backend.cloudflare_client import _collapse_identical_unclear
    from backend.document_renderer import latex_to_readable_text

    assert _collapse_identical_unclear("[unclear: CPU/CPU]") == "CPU"
    assert _collapse_identical_unclear("[unclear: cpu/CPU]") == "cpu"
    assert _collapse_identical_unclear("[unclear: 11.53/11.58]") == "[unclear: 11.53/11.58]"
    assert latex_to_readable_text(r"A \leftrightarrow B \leftarrow C \rightarrow D") == "A ↔ B ← C → D"
    assert latex_to_readable_text(r"\text{\_\_\_}") == "___"


def test_usage_totals_separates_modal_gpu_and_cloudflare_costs(tmp_path: Path) -> None:
    from backend.database import Database
    from shared.schemas import OCRDocumentResponse

    db = Database(tmp_path / "test.db")
    db.create_submission("SUB_gpu", "R1", "a.png", engine_used="vlm")
    db.save_ocr_result(
        "SUB_gpu",
        OCRDocumentResponse(submission_id="SUB_gpu", engine_used="vlm", processing_time_sec=10.0, pages=[]),
        clean_markdown="hi",
        annotated_markdown="hi",
        estimated_cost_usd=0.005,
    )
    db.create_submission("SUB_cf", "R2", "b.png", engine_used="cf:@cf/google/gemma-4-26b-a4b-it")
    db.save_ocr_result(
        "SUB_cf",
        OCRDocumentResponse(submission_id="SUB_cf", engine_used="cf:@cf/google/gemma-4-26b-a4b-it", processing_time_sec=8.0, pages=[]),
        clean_markdown="hi",
        annotated_markdown="hi",
        estimated_cost_usd=0.0002,
    )
    totals = db.get_modal_usage_totals()
    assert totals["siyahi_gpu_cost_usd"] == 0.005
    assert totals["siyahi_cf_cost_usd"] == 0.0002
    assert totals["cf_submissions"] == 1
