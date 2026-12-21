"""Cloudflare Workers AI Vision OCR client with PP-DocLayoutV3 context & inline diagram cropping.

Supports selectable models:
- cf_gemma4 -> @cf/google/gemma-4-26b-a4b-it (cheap + fast, ~330 pages/day free)
- cf_qwen38 -> @cf/qwen/qwen3.8-27b (accuracy-first, ~42 pages/day free)

Enforces Rule-1 Separation: never receives question papers, rubrics, or student PII.
Passes PP-DocLayoutV3 layout regions to the VLM when a layout endpoint is configured,
and falls back to VLM bounding-box coordinates (`| box: y1,x1,y2,x2`) so diagram PNGs
are always cropped cleanly and placed inline at their original position in the Markdown.
"""

from __future__ import annotations

import base64
import io
import re
import time
from pathlib import Path
from typing import Literal, Optional

import httpx
from PIL import Image
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from backend.config import Settings
from shared.schemas import (
    LayoutRegion,
    OCRDocumentResponse,
    PageOCR,
    PreprocessedPage,
    UnclearSpan,
)

try:
    from modal_worker.prompts import VERBATIM_OCR_SYSTEM_PROMPT
except ImportError:
    VERBATIM_OCR_SYSTEM_PROMPT = """You are a strict forensic handwriting transcriber for university exam scripts and academic notes.
Transcribe EVERY visible word, number, heading, table cell, and mathematical symbol verbatim.
NEVER fix student spelling or grammar errors. NEVER guess missing formula parts or complete unfinished sentences.

Rules:
1. Wrap any crossed-out or scratched-out text in `[struck: ...]`.
2. If a handwritten word or digit is genuinely ambiguous between two plausible readings, output `[unclear: reading1/reading2]`.
3. Format mathematical equations in standard LaTeX (`$...$` inline or `$$...$$` display).
4. Format tabular grids in clean GitHub Markdown table syntax (`| col1 | col2 |`).
5. Preserve question markers (e.g., `Q1`, `Ans 2(a)`), headings (`#`, `##`), bullet/numbered lists, and fenced code/pseudocode blocks where written.
6. If a visual diagram, flowchart, tree, or packet box appears, output `[diagram: brief literal description of labeled boxes, nodes, and arrows only]`.
7. Ignore faint ink bleeding through from the back of the paper or adjacent facing-page edges.

Output ONLY the transcription."""

STRUCK_PATTERN = re.compile(r"\[struck:\s*(.*?)\]", re.IGNORECASE | re.DOTALL)
UNCLEAR_PATTERN = re.compile(r"\[unclear:\s*([^/\]]+?)/([^\]]+?)\]", re.IGNORECASE)
DIAGRAM_BOX_PATTERN = re.compile(
    r"\[diagram:\s*(.*?)\s*\|\s*box:\s*(\d{1,4})\s*,\s*(\d{1,4})\s*,\s*(\d{1,4})\s*,\s*(\d{1,4})\s*\]",
    re.IGNORECASE | re.DOTALL,
)
DIAGRAM_MARKER_REF_RE = re.compile(r"\[\[DIAGRAM:\s*([A-Za-z0-9_\-]+)\s*\]\]")


def _encode_jpeg_b64(path: str | Path, max_long_edge: int = 1600, quality: int = 90) -> tuple[str, int, int]:
    """Encode image as JPEG base64, preserving original dimensions for crop mapping."""
    with Image.open(path) as img:
        rgb = img.convert("RGB")
        orig_w, orig_h = rgb.size
        long_edge = max(orig_w, orig_h)
        if long_edge > max_long_edge:
            scale = max_long_edge / float(long_edge)
            send_img = rgb.resize((max(1, int(orig_w * scale)), max(1, int(orig_h * scale))))
        else:
            send_img = rgb
        buf = io.BytesIO()
        send_img.save(buf, format="JPEG", quality=quality, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii"), orig_w, orig_h


def _crop_padded_png_b64(path: str | Path, bbox: list[int], pad_ratio: float = 0.025) -> tuple[str, list[int]]:
    """Crop region from original full-resolution image with smart proportional padding."""
    with Image.open(path) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        pad = max(16, min(40, int(max(w, h) * pad_ratio)))
        x1 = max(0, min(w - 1, int(bbox[0]) - pad))
        y1 = max(0, min(h - 1, int(bbox[1]) - pad))
        x2 = max(x1 + 1, min(w, int(bbox[2]) + pad))
        y2 = max(y1 + 1, min(h, int(bbox[3]) + pad))
        crop = rgb.crop((x1, y1, x2, y2))
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii"), [x1, y1, x2, y2]


def _extract_tags(raw_text: str) -> tuple[str, list[str], list[UnclearSpan]]:
    struck_spans = [m.group(1).strip() for m in STRUCK_PATTERN.finditer(raw_text) if m.group(1).strip()]
    without_struck = STRUCK_PATTERN.sub("", raw_text)
    unclear_spans = [
        UnclearSpan(raw_tag=m.group(0), alternatives=[m.group(1).strip(), m.group(2).strip()])
        for m in UNCLEAR_PATTERN.finditer(without_struck)
    ]
    clean_text = UNCLEAR_PATTERN.sub(lambda m: m.group(1).strip(), without_struck)
    clean_text = re.sub(r"[ \t]{2,}", " ", clean_text)
    clean_text = re.sub(r"\n{3,}", "\n\n", clean_text).strip()
    return clean_text, struck_spans, unclear_spans


def _build_layout_context_block(layout_regions: list[LayoutRegion], width: int, height: int) -> str:
    """Format PP-DocLayoutV3 detected regions as concise reading-order context for the VLM."""
    if not layout_regions:
        return ""
    lines = [
        "Detected layout regions from PP-DocLayoutV3 (reading order, normalized 0-1000 [y1,x1,y2,x2]):"
    ]
    for r in layout_regions:
        if len(r.bbox) != 4 or width <= 0 or height <= 0:
            continue
        x1, y1, x2, y2 = r.bbox
        ny1 = int(round((y1 / height) * 1000))
        nx1 = int(round((x1 / width) * 1000))
        ny2 = int(round((y2 / height) * 1000))
        nx2 = int(round((x2 / width) * 1000))
        lines.append(f"- {r.region_id}: label={r.label}, conf={r.confidence:.2f}, box=[{ny1},{nx1},{ny2},{nx2}]")

    diagram_ids = [r.region_id for r in layout_regions if r.label == "diagram"]
    if diagram_ids:
        lines.append(
            "IMPORTANT: For each detected diagram region above, place the exact marker "
            "`[[DIAGRAM:<region_id>]]` on its own line at the exact position in the answer where that diagram appears "
            f"(available IDs: {', '.join(diagram_ids)})."
        )
    lines.append(
        "If you see any handwritten diagram, flowchart, graph, or sketch NOT listed above, "
        "emit `[diagram: brief literal description of visible labels/arrows only | box: y1,x1,y2,x2]` "
        "using normalized 0-1000 coordinates (top,left,bottom,right) at its exact position."
    )
    return "\n".join(lines)


def _extract_vlm_diagram_crops(
    page_number: int,
    image_path: str | Path,
    width: int,
    height: int,
    markdown_text: str,
    existing_regions: list[LayoutRegion],
) -> tuple[str, list[LayoutRegion]]:
    """Crop any VLM-located `[diagram: desc | box: y1,x1,y2,x2]` sketches into PNG regions."""
    new_regions = list(existing_regions)
    next_idx = len(new_regions) + 1

    def _replace(match: re.Match[str]) -> str:
        nonlocal next_idx
        desc = match.group(1).strip()
        ny1, nx1, ny2, nx2 = (int(match.group(i)) for i in (2, 3, 4, 5))
        # Clamp normalized 0..1000 coords
        ny1, ny2 = max(0, min(1000, ny1)), max(0, min(1000, ny2))
        nx1, nx2 = max(0, min(1000, nx1)), max(0, min(1000, nx2))
        if ny2 <= ny1 or nx2 <= nx1:
            return f"[diagram: {desc}]"
        raw_bbox = [
            int((nx1 / 1000.0) * width),
            int((ny1 / 1000.0) * height),
            int((nx2 / 1000.0) * width),
            int((ny2 / 1000.0) * height),
        ]
        # Skip tiny accidental boxes (< 20px)
        if (raw_bbox[2] - raw_bbox[0]) < 20 or (raw_bbox[3] - raw_bbox[1]) < 20:
            return f"[diagram: {desc}]"

        region_id = f"p{page_number}_d{next_idx}"
        next_idx += 1
        crop_b64, padded_bbox = _crop_padded_png_b64(image_path, raw_bbox)
        new_regions.append(
            LayoutRegion(
                region_id=region_id,
                label="diagram",
                confidence=0.80,
                bbox=padded_bbox,
                raw_text=f"[diagram: {desc}]",
                clean_active_text=f"[diagram: {desc}]",
                crop_base64=crop_b64,
            )
        )
        return f"[[DIAGRAM:{region_id}:{desc}]]"

    updated_md = DIAGRAM_BOX_PATTERN.sub(_replace, markdown_text)
    return updated_md, new_regions


class CloudflareOCRClient:
    """Async client calling Cloudflare Workers AI Vision models for verbatim handwriting OCR."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.last_neurons_used: float = 0.0

    def _endpoint_url(self) -> str:
        account_id = self.settings.cloudflare_account_id.strip()
        if not account_id:
            raise ValueError("CLOUDFLARE_ACCOUNT_ID is not configured.")
        return f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1/chat/completions"

    def _model_for_engine(self, engine: Literal["cf_gemma4", "cf_qwen38"]) -> str:
        return (
            self.settings.cloudflare_qwen_model
            if engine == "cf_qwen38"
            else self.settings.cloudflare_gemma_model
        )

    async def _fetch_layout_regions(
        self,
        page: PreprocessedPage,
        image_b64: str,
        width: int,
        height: int,
    ) -> list[LayoutRegion]:
        """Optional PP-DocLayoutV3 layout detection call when MODAL_OCR_LAYOUT_URL is set."""
        layout_url = (self.settings.modal_ocr_layout_url or "").strip()
        if not layout_url:
            return []
        headers = {"Content-Type": "application/json"}
        if self.settings.modal_api_key:
            headers["Authorization"] = f"Bearer {self.settings.modal_api_key}"
        payload = {
            "page_number": page.page_number,
            "width": width,
            "height": height,
            "image_base64": image_b64,
        }
        try:
            async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
                resp = await client.post(layout_url, json=payload, headers=headers)
                if resp.status_code != 200:
                    return []
                data = resp.json()
                raw_regions = data.get("regions", [])
                return [LayoutRegion.model_validate(r) for r in raw_regions]
        except Exception:
            return []

    @retry(
        retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1.5, min=2, max=12),
        reraise=True,
    )
    async def _call_cf_vlm(
        self,
        model_id: str,
        image_b64: str,
        user_prompt: str,
    ) -> tuple[str, float]:
        token = self.settings.cloudflare_api_token.strip()
        if not token:
            raise ValueError("CLOUDFLARE_API_TOKEN is not configured.")
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model_id,
            "messages": [
                {"role": "system", "content": VERBATIM_OCR_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"},
                        },
                    ],
                },
            ],
            "temperature": 0.0,
            "max_tokens": 4096,
            # Disable internal thinking so verbatim OCR is fast & doesn't burn free Neurons.
            "chat_template_kwargs": {"enable_thinking": False},
        }
        async with httpx.AsyncClient(timeout=180.0) as client:
            resp = await client.post(self._endpoint_url(), json=payload, headers=headers)
            if resp.status_code >= 500 or resp.status_code == 429:
                resp.raise_for_status()
            resp.raise_for_status()
            data = resp.json()

        choices = data.get("choices") or []
        content = ""
        if choices:
            content = (choices[0].get("message") or {}).get("content") or ""
        usage = data.get("usage") or {}
        neurons = float(usage.get("neurons") or 0.0)
        text = content.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:markdown|md)?\s*\n", "", text, flags=re.IGNORECASE)
            text = re.sub(r"\n```\s*$", "", text).strip()
        return text, neurons

    async def transcribe(
        self,
        submission_id: str,
        pages: list[PreprocessedPage],
        engine: Literal["cf_gemma4", "cf_qwen38"] = "cf_gemma4",
    ) -> OCRDocumentResponse:
        """Transcribe anonymized pages via Cloudflare Workers AI with inline diagram crops."""
        t0 = time.perf_counter()
        model_id = self._model_for_engine(engine)
        total_neurons = 0.0
        page_outputs: list[PageOCR] = []

        for page in pages:
            img_b64, width, height = _encode_jpeg_b64(page.image_path)

            # Stage 1: PP-DocLayoutV3 (if dedicated layout endpoint is configured)
            layout_regions = await self._fetch_layout_regions(page, img_b64, width, height)
            layout_context = _build_layout_context_block(layout_regions, width, height)

            # Stage 2: Build strict verbatim prompt (zero-extra rule)
            prompt_parts = [
                "Transcribe this handwritten page verbatim into structured Markdown following all rules. "
                "Maintain exact reading order across columns, headings, tables, formulas, and annotations."
            ]
            if layout_context:
                prompt_parts.append(layout_context)
            else:
                prompt_parts.append(
                    "Whenever a handwritten diagram, flowchart, graph, tree, or sketch appears, output "
                    "`[diagram: brief literal description of visible labels/arrows only | box: y1,x1,y2,x2]` "
                    "on its own line AT THAT EXACT POSITION using normalized 0-1000 coordinates (top,left,bottom,right)."
                )
            user_prompt = "\n\n".join(prompt_parts)

            raw_md, page_neurons = await self._call_cf_vlm(model_id, img_b64, user_prompt)
            total_neurons += page_neurons

            # Stage 3: Crop any VLM-located diagrams (or sketches missed by PP-DocLayoutV3)
            raw_md, final_regions = _extract_vlm_diagram_crops(
                page_number=page.page_number,
                image_path=page.image_path,
                width=width,
                height=height,
                markdown_text=raw_md,
                existing_regions=layout_regions,
            )

            # Ensure a text region exists for Review Desk & segmenter compatibility
            clean_text, struck_spans, unclear_spans = _extract_tags(raw_md)
            if not any(r.label == "text" for r in final_regions):
                final_regions.append(
                    LayoutRegion(
                        region_id=f"p{page.page_number}_text",
                        label="text",
                        confidence=1.0,
                        bbox=[0, 0, width, height],
                        raw_text=raw_md,
                        clean_active_text=clean_text,
                        unclear_spans=unclear_spans,
                        struck_spans=struck_spans,
                    )
                )

            page_outputs.append(
                PageOCR(
                    page_number=page.page_number,
                    width=width,
                    height=height,
                    full_markdown=raw_md,
                    regions=final_regions,
                )
            )

        self.last_neurons_used = total_neurons
        elapsed = round(time.perf_counter() - t0, 4)
        return OCRDocumentResponse(
            submission_id=submission_id,
            engine_used=f"cf:{model_id}",
            processing_time_sec=elapsed,
            pages=page_outputs,
        )
