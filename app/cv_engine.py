"""Decoupled CV segmentation engine (stub/fallback in Phase 1, YOLO-seg ONNX ready)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

logger = logging.getLogger("fiao.cv")

MIN_BOX_SPAN = 0.015


class InvalidBoxError(ValueError):
    """Raised when a manual bounding box is malformed or too small."""


@dataclass(frozen=True)
class SegmentedObject:
    """Normalized polygon detection result."""

    polygon: list[list[float]]
    confidence: float = 1.0
    source: str = "auto"


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def box_to_4vertex_polygon(x1: float, y1: float, x2: float, y2: float) -> list[list[float]]:
    """Convert normalized box [x1, y1, x2, y2] into a 4-vertex normalized polygon."""
    xa, xb = sorted((_clamp01(x1), _clamp01(x2)))
    ya, yb = sorted((_clamp01(y1), _clamp01(y2)))
    if (xb - xa) < MIN_BOX_SPAN or (yb - ya) < MIN_BOX_SPAN:
        raise InvalidBoxError("El recuadro es demasiado pequeño; arrastra un área más grande")
    return [
        [round(xa, 4), round(ya, 4)],
        [round(xb, 4), round(ya, 4)],
        [round(xb, 4), round(yb, 4)],
        [round(xa, 4), round(yb, 4)],
    ]


def validate_polygon(points: list[list[float]]) -> list[list[float]]:
    """Validate and normalize an arbitrary polygon with >= 3 vertices."""
    if not isinstance(points, list) or len(points) < 3 or len(points) > 64:
        raise InvalidBoxError("El polígono debe tener entre 3 y 64 vértices")
    cleaned: list[list[float]] = []
    for pt in points:
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            raise InvalidBoxError("Cada vértice debe tener formato [x, y]")
        cleaned.append([round(_clamp01(float(pt[0])), 4), round(_clamp01(float(pt[1])), 4)])
    xs = [p[0] for p in cleaned]
    ys = [p[1] for p in cleaned]
    if (max(xs) - min(xs)) < MIN_BOX_SPAN or (max(ys) - min(ys)) < MIN_BOX_SPAN:
        raise InvalidBoxError("El polígono es demasiado pequeño")
    return cleaned


class CVEngine:
    """
    Class-agnostic YOLO-seg ONNX CPU engine with Semaphore(1) + asyncio.to_thread.
    Runs cleanly in 'stub' mode until models/yolo-seg.onnx is provided.
    """

    def __init__(self, model_path: Path, imgsz: int = 640, conf_threshold: float = 0.20) -> None:
        self.model_path = model_path
        self.imgsz = imgsz
        self.conf_threshold = conf_threshold
        self.mode: str = "stub"
        self._session: Any = None
        self._cv2: Any = None
        self._semaphore = asyncio.Semaphore(1)

    def load(self) -> None:
        """Load ONNX Runtime session once during FastAPI lifespan if model file exists."""
        if not self.model_path.is_file():
            self.mode = "stub"
            self._session = None
            logger.info("CVEngine running in stub mode (model not found at %s)", self.model_path)
            return

        try:
            import cv2  # type: ignore
            import onnxruntime as ort  # type: ignore

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            self._session = ort.InferenceSession(
                str(self.model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            self._cv2 = cv2
            self.mode = "onnx"
            logger.info("CVEngine loaded YOLO-seg ONNX model from %s", self.model_path)
        except Exception as exc:
            self.mode = "stub"
            self._session = None
            logger.warning("Failed to load ONNX model (%s); falling back to stub mode", type(exc).__name__)

    def status(self) -> dict[str, Any]:
        """Health summary for /health."""
        return {
            "ready": True,
            "mode": self.mode,
            "onnx_loaded": self._session is not None,
            "model_path": str(self.model_path),
        }

    async def segment(self, image: Image.Image) -> list[SegmentedObject]:
        """Run object segmentation without blocking the FastAPI event loop."""
        async with self._semaphore:
            return await asyncio.to_thread(self._segment_sync, image)

    def _segment_sync(self, image: Image.Image) -> list[SegmentedObject]:
        if self.mode != "onnx" or self._session is None or self._cv2 is None:
            return []
        return self._run_yolo_seg(image)

    def _run_yolo_seg(self, image: Image.Image) -> list[SegmentedObject]:
        """Standard YOLO-seg ONNX inference (imgsz=640, class-agnostic, NMS + approxPolyDP)."""
        cv2 = self._cv2
        rgb = np.asarray(image.convert("RGB"))
        orig_h, orig_w = rgb.shape[:2]
        size = self.imgsz

        scale = min(size / orig_w, size / orig_h)
        new_w = int(round(orig_w * scale))
        new_h = int(round(orig_h * scale))
        resized = cv2.resize(rgb, (new_w, new_h), interpolation=cv2.INTER_LINEAR)

        pad_w = (size - new_w) / 2.0
        pad_h = (size - new_h) / 2.0
        top, bottom = int(round(pad_h - 0.1)), int(round(pad_h + 0.1))
        left, right = int(round(pad_w - 0.1)), int(round(pad_w + 0.1))
        canvas = cv2.copyMakeBorder(
            resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=(114, 114, 114)
        )
        if canvas.shape[0] != size or canvas.shape[1] != size:
            canvas = cv2.resize(canvas, (size, size), interpolation=cv2.INTER_LINEAR)

        blob = canvas.astype(np.float32) / 255.0
        blob = np.transpose(blob, (2, 0, 1))[None, ...]

        input_name = self._session.get_inputs()[0].name
        outputs = self._session.run(None, {input_name: blob})
        if len(outputs) < 2:
            return []

        preds = np.squeeze(outputs[0], axis=0)
        protos = np.squeeze(outputs[1], axis=0)  # (32, 160, 160)
        if preds.ndim != 2 or protos.ndim != 3:
            return []

        # Ultralytics YOLO-seg output shape is (4 + num_classes + 32, num_anchors)
        if preds.shape[0] < preds.shape[1]:
            preds = preds.T

        num_masks = protos.shape[0]
        num_classes = preds.shape[1] - 4 - num_masks
        if num_classes <= 0:
            return []

        boxes_xywh = preds[:, :4]
        class_scores = preds[:, 4 : 4 + num_classes]
        mask_coeffs = preds[:, 4 + num_classes :]

        # Class-agnostic score: max probability across any class
        scores = np.max(class_scores, axis=1)
        keep = scores >= self.conf_threshold
        if not np.any(keep):
            return []

        boxes_xywh = boxes_xywh[keep]
        scores = scores[keep]
        mask_coeffs = mask_coeffs[keep]

        # Convert cx, cy, w, h -> x1, y1, w, h for cv2.dnn.NMSBoxes
        nms_boxes = []
        for cx, cy, bw, bh in boxes_xywh:
            nms_boxes.append([float(cx - bw / 2.0), float(cy - bh / 2.0), float(bw), float(bh)])

        indices = cv2.dnn.NMSBoxes(nms_boxes, scores.tolist(), self.conf_threshold, 0.45)
        if len(indices) == 0:
            return []

        proto_h, proto_w = protos.shape[1], protos.shape[2]
        flat_protos = protos.reshape(num_masks, -1)
        results: list[SegmentedObject] = []

        for idx in np.asarray(indices).flatten():
            coeff = mask_coeffs[idx]
            raw_mask = coeff @ flat_protos
            mask_prob = 1.0 / (1.0 + np.exp(-np.clip(raw_mask, -30.0, 30.0)))
            mask_160 = mask_prob.reshape(proto_h, proto_w)

            cx, cy, bw, bh = boxes_xywh[idx]
            x1_640 = max(0, int(cx - bw / 2.0))
            y1_640 = max(0, int(cy - bh / 2.0))
            x2_640 = min(size, int(cx + bw / 2.0))
            y2_640 = min(size, int(cy + bh / 2.0))

            mask_640 = cv2.resize(mask_160, (size, size), interpolation=cv2.INTER_LINEAR)
            crop_mask = np.zeros((size, size), dtype=np.uint8)
            crop_mask[y1_640:y2_640, x1_640:x2_640] = (
                mask_640[y1_640:y2_640, x1_640:x2_640] > 0.5
            ).astype(np.uint8)

            unpadded = crop_mask[top : top + new_h, left : left + new_w]
            if unpadded.size == 0:
                continue
            area_ratio = float(np.count_nonzero(unpadded)) / float(unpadded.size)
            if area_ratio < 0.004 or area_ratio > 0.65:
                continue

            contours, _ = cv2.findContours(unpadded, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not contours:
                continue
            largest = max(contours, key=cv2.contourArea)
            peri = cv2.arcLength(largest, True)
            approx = cv2.approxPolyDP(largest, 0.015 * peri, True)
            if len(approx) < 3:
                continue

            poly: list[list[float]] = []
            for pt in approx.reshape(-1, 2):
                poly.append(
                    [
                        round(_clamp01(float(pt[0]) / float(new_w)), 4),
                        round(_clamp01(float(pt[1]) / float(new_h)), 4),
                    ]
                )
            results.append(SegmentedObject(polygon=poly, confidence=float(scores[idx]), source="onnx"))

        return results
