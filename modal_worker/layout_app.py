"""Ultra-lightweight CPU-only Modal worker for PP-DocLayoutV3 via ONNX Runtime.

Replaces the heavy PyTorch/transformers worker:
- Zero PyTorch, zero runtime Hugging Face downloads (`inference.onnx` baked into image).
- Uses official `PaddlePaddle/PP-DocLayoutV3_onnx` (~100-150 MB) on `onnxruntime` CPU.
- Sub-second warm inference, fast cold boot, `min_containers=0`, `scaledown_window=60`.
- Merges overlapping/nearby diagram boxes with Union-Find and pads crops (4.5%, 32-90px).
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
SECRET_NAME = "exam-grader-secrets"
ONNX_URL = "https://huggingface.co/PaddlePaddle/PP-DocLayoutV3_onnx/resolve/main/inference.onnx"
ONNX_PATH = "/models/inference.onnx"

# Exact 25-class label list from PaddlePaddle/PP-DocLayoutV3_onnx/inference.yml
LABEL_LIST = [
    "abstract",
    "algorithm",
    "aside_text",
    "chart",
    "content",
    "display_formula",
    "doc_title",
    "figure_title",
    "footer",
    "footer_image",
    "footnote",
    "formula_number",
    "header",
    "header_image",
    "image",
    "inline_formula",
    "number",
    "paragraph_title",
    "reference",
    "reference_content",
    "seal",
    "table",
    "text",
    "vertical_text",
    "vision_footnote",
]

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
    .apt_install("curl")
    .pip_install(
        "onnxruntime>=1.20.0",
        "numpy>=1.26.0",
        "pillow>=10.4.0",
        "fastapi[standard]>=0.115.0",
    )
    .run_commands(
        f"mkdir -p /models && curl -fsSL -L '{ONNX_URL}' -o {ONNX_PATH} && ls -lh {ONNX_PATH}"
    )
)

app = modal.App(APP_NAME)


def _crop_padded_b64_png(pil_img: Any, bbox: list[int], pad_ratio: float = 0.045) -> tuple[str, list[int]]:
    w, h = pil_img.size
    pad = max(32, min(90, int(max(w, h) * pad_ratio)))
    x1 = max(0, min(w - 1, int(bbox[0]) - pad))
    y1 = max(0, min(h - 1, int(bbox[1]) - pad))
    x2 = max(x1 + 1, min(w, int(bbox[2]) + pad))
    y2 = max(y1 + 1, min(h, int(bbox[3]) + pad))
    crop = pil_img.crop((x1, y1, x2, y2))
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii"), [x1, y1, x2, y2]


def _merge_nearby_diagrams(raw_boxes: list[dict[str, Any]], w: int, h: int) -> list[dict[str, Any]]:
    """Merge overlapping/nearby diagram boxes so one sketch stays one single crop."""
    diagrams = [b for b in raw_boxes if b["label"] == "diagram"]
    others = [b for b in raw_boxes if b["label"] != "diagram"]
    if len(diagrams) <= 1:
        return raw_boxes

    gap_x = max(24.0, w * 0.06)
    gap_y = max(24.0, h * 0.05)
    n = len(diagrams)
    parent = list(range(n))

    def _find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def _near(a: list[int], b: list[int]) -> bool:
        return not (
            a[2] + gap_x < b[0]
            or b[2] + gap_x < a[0]
            or a[3] + gap_y < b[1]
            or b[3] + gap_y < a[1]
        )

    for i in range(n):
        for j in range(i + 1, n):
            if _near(diagrams[i]["bbox"], diagrams[j]["bbox"]):
                parent[_find(i)] = _find(j)

    groups: dict[int, list[dict[str, Any]]] = {}
    for i, item in enumerate(diagrams):
        groups.setdefault(_find(i), []).append(item)

    merged_diagrams = []
    for members in groups.values():
        merged_diagrams.append(
            {
                "label": "diagram",
                "confidence": round(max(m["confidence"] for m in members), 4),
                "bbox": [
                    min(m["bbox"][0] for m in members),
                    min(m["bbox"][1] for m in members),
                    max(m["bbox"][2] for m in members),
                    max(m["bbox"][3] for m in members),
                ],
            }
        )
    return others + merged_diagrams


@app.cls(
    image=image,
    cpu=2.0,
    memory=2048,
    region="us-east",
    min_containers=0,
    max_containers=2,
    scaledown_window=60,
    timeout=60,
    startup_timeout=60,
    secrets=[modal.Secret.from_name(SECRET_NAME)],
    enable_memory_snapshot=True,
)
class LayoutService:
    """CPU-only ONNX Runtime PP-DocLayoutV3 layout detection & diagram crop service."""

    @modal.enter(snap=True)
    def load_model(self) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(ONNX_PATH, sess_options=opts, providers=["CPUExecutionProvider"])
        self.input_names = [i.name for i in self.session.get_inputs()]
        self.output_names = [o.name for o in self.session.get_outputs()]
        print(f"[LayoutONNX] Loaded {ONNX_PATH} | inputs={self.input_names} | outputs={self.output_names}")

    @modal.fastapi_endpoint(method="POST")
    def detect(
        self,
        payload: dict[str, Any],
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        import numpy as np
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

        pil_img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
        w, h = pil_img.size

        # Preprocess per inference.yml: Resize 800x800 (keep_ratio=false), float32 / 255.0, CHW
        target = 800
        resized = pil_img.resize((target, target), Image.BILINEAR)
        arr = np.asarray(resized, dtype=np.float32) / 255.0
        arr = np.transpose(arr, (2, 0, 1))[None, ...]  # (1, 3, 800, 800)

        scale_y = target / float(max(1, h))
        scale_x = target / float(max(1, w))
        feed: dict[str, Any] = {}
        for name in self.input_names:
            lname = name.lower()
            if "im_shape" in lname:
                feed[name] = np.array([[float(target), float(target)]], dtype=np.float32)
            elif "scale_factor" in lname:
                feed[name] = np.array([[scale_y, scale_x]], dtype=np.float32)
            else:
                feed[name] = arr

        outputs = self.session.run(self.output_names, feed)
        # First output is DETR fetch_targets: [N, 6] or [N, 7] -> (cls_id, score, x1, y1, x2, y2[, order])
        boxes_arr = np.asarray(outputs[0])
        if boxes_arr.ndim == 1:
            boxes_arr = boxes_arr.reshape(-1, 6) if boxes_arr.size % 6 == 0 else np.zeros((0, 6))

        raw_boxes: list[dict[str, Any]] = []
        for row in boxes_arr:
            if row.size < 6:
                continue
            cls_id = int(row[0])
            score = float(row[1])
            if score < 0.35:
                continue
            x1, y1, x2, y2 = (int(round(float(v))) for v in row[2:6])
            x1, x2 = max(0, min(w, x1)), max(0, min(w, x2))
            y1, y2 = max(0, min(h, y1)), max(0, min(h, y2))
            if (x2 - x1) < 20 or (y2 - y1) < 20:
                continue
            raw_label = LABEL_LIST[cls_id] if 0 <= cls_id < len(LABEL_LIST) else "text"
            category = LAYOUT_CATEGORY_MAP.get(raw_label, "text")
            raw_boxes.append(
                {
                    "label": category,
                    "raw_label": raw_label,
                    "confidence": round(score, 4),
                    "bbox": [x1, y1, x2, y2],
                }
            )

        raw_boxes = _merge_nearby_diagrams(raw_boxes, w, h)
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
            "engine": "onnxruntime-cpu",
            "processing_time_sec": round(time.perf_counter() - t0, 4),
            "regions": regions,
        }
