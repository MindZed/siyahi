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
