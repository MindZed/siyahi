"""Lightweight CPU-only Modal worker for PP-DocLayoutV3 layout detection & diagram cropping.

Designed to pair with serverless Vision APIs (Cloudflare Gemma 4 / Qwen 3.8):
- Zero GPU cost (CPU only, 2 vCPU, 4 GiB RAM).
- min_containers=0, scaledown_window=60, CPU memory snapshot enabled for fast wakeups.
- Dedicated App name (`exam-grader-layout`) so existing Modal apps are untouched.
- Enforces Separation Rule: receives ONLY anonymized page images.
"""

from __future__ import annotations

import base64
import io
import os
import time
from typing import Any

import modal

try:
    from fastapi import Header, HTTPException
except ImportError:  # pragma: no cover
    def Header(default: Any = None) -> Any:  # type: ignore[misc]
        return default

    class HTTPException(Exception):  # type: ignore[no-redef]
        def __init__(self, status_code: int, detail: str) -> None:
            super().__init__(detail)

APP_NAME = "exam-grader-layout"
VOLUME_NAME = "exam-grader-weights"
SECRET_NAME = "exam-grader-secrets"
LAYOUT_MODEL_ID = "PaddlePaddle/PP-DocLayoutV3_safetensors"

LAYOUT_CATEGORY_MAP = {
    "text": "text",
    "content": "text",
    "abstract": "text",
    "aside_text": "text",
    "reference": "text",
    "reference_content": "text",
    "vertical_text": "text",
    "footnote": "text",
    "vision_footnote": "text",
    "header": "text",
    "footer": "text",
    "number": "text",
    "doc_title": "title",
    "paragraph_title": "title",
    "figure_title": "title",
    "display_formula": "formula",
    "inline_formula": "formula",
    "formula_number": "formula",
    "algorithm": "text",
    "table": "table",
    "image": "diagram",
    "chart": "diagram",
    "header_image": "diagram",
    "footer_image": "diagram",
    "seal": "diagram",
}

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install(
        "torch>=2.5.0",
        "transformers>=5.16.1,<5.23.0",
        "pillow>=10.4.0",
        "fastapi[standard]>=0.115.0",
        "pydantic>=2.7.0",
        "hf-transfer",
    )
    .env({"HF_HUB_ENABLE_HF_TRANSFER": "1"})
)

volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
app = modal.App(APP_NAME)


def _crop_padded_b64_png(pil_img: Any, bbox: list[int], pad_ratio: float = 0.025) -> tuple[str, list[int]]:
    w, h = pil_img.size
    pad = max(16, min(40, int(max(w, h) * pad_ratio)))
    x1 = max(0, min(w - 1, int(bbox[0]) - pad))
    y1 = max(0, min(h - 1, int(bbox[1]) - pad))
    x2 = max(x1 + 1, min(w, int(bbox[2]) + pad))
    y2 = max(y1 + 1, min(h, int(bbox[3]) + pad))
    crop = pil_img.crop((x1, y1, x2, y2))
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii"), [x1, y1, x2, y2]


@app.cls(
    image=image,
    cpu=2.0,
    memory=4096,
    region="us-east",
    min_containers=0,
    max_containers=2,
    scaledown_window=60,
    timeout=120,
    startup_timeout=180,
    volumes={"/root/.cache/huggingface": volume},
    secrets=[modal.Secret.from_name(SECRET_NAME)],
    enable_memory_snapshot=True,
)
class LayoutService:
    """CPU-only PP-DocLayoutV3 layout detection & diagram crop service."""

    @modal.enter(snap=True)
    def load_model(self) -> None:
        from transformers import AutoImageProcessor, AutoModelForObjectDetection

        print(f"[LayoutService] Loading {LAYOUT_MODEL_ID} on CPU...")
        self.processor = AutoImageProcessor.from_pretrained(LAYOUT_MODEL_ID)
        self.model = AutoModelForObjectDetection.from_pretrained(LAYOUT_MODEL_ID)
        self.model.eval()
        print("[LayoutService] Ready for snapshot.")

    @modal.fastapi_endpoint(method="POST")
    def detect(
        self,
        payload: dict[str, Any],
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        import torch
        from PIL import Image

        expected_key = os.environ.get("MODAL_API_KEY", "").strip()
        if expected_key:
            provided = (authorization or "").removeprefix("Bearer ").strip()
            if provided != expected_key:
                raise HTTPException(status_code=401, detail="Invalid API key.")

        t0 = time.perf_counter()
        page_number = int(payload.get("page_number") or 1)
        b64 = str(payload.get("image_base64") or "")
        if not b64:
            raise HTTPException(status_code=400, detail="Missing image_base64.")

        img_bytes = base64.b64decode(b64)
        pil_img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        w, h = pil_img.size

        inputs = self.processor(images=pil_img, return_tensors="pt")
        with torch.no_grad():
            outputs = self.model(**inputs)

        target_sizes = torch.tensor([[h, w]])
        results = self.processor.post_process_object_detection(
            outputs, threshold=0.35, target_sizes=target_sizes
        )[0]

        id2label = getattr(self.model.config, "id2label", {})
        raw_boxes: list[dict[str, Any]] = []
        for score, label_id, box in zip(
            results["scores"].tolist(),
            results["labels"].tolist(),
            results["boxes"].tolist(),
        ):
            raw_label = str(id2label.get(int(label_id), "text")).lower()
            category = LAYOUT_CATEGORY_MAP.get(raw_label, "text")
            x1, y1, x2, y2 = (int(round(v)) for v in box)
            x1, x2 = max(0, min(w, x1)), max(0, min(w, x2))
            y1, y2 = max(0, min(h, y1)), max(0, min(h, y2))
            if (x2 - x1) < 20 or (y2 - y1) < 20:
                continue
            raw_boxes.append(
                {
                    "label": category,
                    "confidence": round(float(score), 4),
                    "bbox": [x1, y1, x2, y2],
                }
            )

        # Reading order: top-to-bottom (row-quantized), then left-to-right
        raw_boxes.sort(key=lambda b: (int(b["bbox"][1] / 60), b["bbox"][0]))

        regions: list[dict[str, Any]] = []
        for idx, b in enumerate(raw_boxes, start=1):
            region_id = f"p{page_number}_r{idx}"
            crop_b64 = None
            bbox = b["bbox"]
            if b["label"] in {"diagram", "table"}:
                crop_b64, bbox = _crop_padded_b64_png(pil_img, bbox)
            regions.append(
                {
                    "region_id": region_id,
                    "label": b["label"],
                    "confidence": b["confidence"],
                    "bbox": bbox,
                    "raw_text": "",
                    "clean_active_text": "",
                    "crop_base64": crop_b64,
                }
            )

        return {
            "page_number": page_number,
            "width": w,
            "height": h,
            "processing_time_sec": round(time.perf_counter() - t0, 4),
            "regions": regions,
        }
