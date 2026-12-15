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
# Standard COCO-80 background furniture surfaces (couch, bed, dining table)
SURFACE_COCO_CLASSES = (57, 59, 60)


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

    def __init__(
        self,
        model_path: Path,
        imgsz: int = 640,
        conf_threshold: float = 0.20,
        min_area_ratio: float = 0.002,
        max_area_ratio: float = 0.65,
        max_detections: int = 30,
    ) -> None:
        self.model_path = model_path
        self.imgsz = imgsz
        self.conf_threshold = conf_threshold
        self.min_area_ratio = min_area_ratio
        self.max_area_ratio = max_area_ratio
        self.max_detections = max_detections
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
            logger.warning(
                "Failed to load ONNX model (%s: %s); falling back to stub mode",
                type(exc).__name__,
                exc,
            )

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
        if orig_h < 2 or orig_w < 2:
            return []

        size = self.imgsz
        scale = min(size / float(orig_w), size / float(orig_h))
        new_w = max(1, min(size, int(round(orig_w * scale))))
        new_h = max(1, min(size, int(round(orig_h * scale))))
        resized = cv2.resize(rgb, (new_w, new_h), interpolation=cv2.INTER_LINEAR)

        top = (size - new_h) // 2
        bottom = size - new_h - top
        left = (size - new_w) // 2
        right = size - new_w - left
        canvas = cv2.copyMakeBorder(
            resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=(114, 114, 114)
        )

        blob = np.ascontiguousarray(np.transpose(canvas, (2, 0, 1))[None, ...], dtype=np.float32) / 255.0

        input_name = self._session.get_inputs()[0].name
        outputs = self._session.run(None, {input_name: blob})
        if len(outputs) < 2:
            return []

        out0, out1 = outputs[0], outputs[1]
        if out0.ndim == 4 and out1.ndim == 3:
            out0, out1 = out1, out0

        preds = np.squeeze(out0, axis=0)
        protos = np.squeeze(out1, axis=0)  # (32, 160, 160)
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

        if num_classes == 80:
            class_scores = class_scores.copy()
            class_scores[:, SURFACE_COCO_CLASSES] = 0.0

        # Class-agnostic score: max probability across any class
        scores = np.max(class_scores, axis=1)
        keep = scores >= self.conf_threshold
        if not np.any(keep):
            return []

        boxes_xywh = boxes_xywh[keep]
        scores = scores[keep]
        mask_coeffs = mask_coeffs[keep]

        # Convert cx, cy, w, h -> x1, y1, w, h for cv2.dnn.NMSBoxes
        nms_boxes = [
            [float(cx - bw / 2.0), float(cy - bh / 2.0), float(bw), float(bh)]
            for cx, cy, bw, bh in boxes_xywh
        ]

        indices = cv2.dnn.NMSBoxes(nms_boxes, scores.tolist(), self.conf_threshold, 0.45)
        if len(indices) == 0:
            return []

        sorted_indices = sorted(
            np.asarray(indices).flatten().tolist(),
            key=lambda i: float(scores[i]),
            reverse=True,
        )

        proto_h, proto_w = protos.shape[1], protos.shape[2]
        flat_protos = protos.reshape(num_masks, -1)
        accepted_masks: list[np.ndarray] = []
        results: list[SegmentedObject] = []

        for idx in sorted_indices:
            if len(results) >= self.max_detections:
                break

            coeff = mask_coeffs[idx]
            raw_mask = coeff @ flat_protos
            mask_prob = 1.0 / (1.0 + np.exp(-np.clip(raw_mask, -30.0, 30.0)))
            mask_160 = mask_prob.reshape(proto_h, proto_w)

            cx, cy, bw, bh = boxes_xywh[idx]
            x1_640 = max(0, min(size, int(np.floor(cx - bw / 2.0))))
            y1_640 = max(0, min(size, int(np.floor(cy - bh / 2.0))))
            x2_640 = max(0, min(size, int(np.ceil(cx + bw / 2.0))))
            y2_640 = max(0, min(size, int(np.ceil(cy + bh / 2.0))))
            if x2_640 <= x1_640 or y2_640 <= y1_640:
                continue

            mask_640 = cv2.resize(mask_160, (size, size), interpolation=cv2.INTER_LINEAR)
            crop_mask = np.zeros((size, size), dtype=np.uint8)
            crop_mask[y1_640:y2_640, x1_640:x2_640] = (
                mask_640[y1_640:y2_640, x1_640:x2_640] > 0.5
            ).astype(np.uint8)

            unpadded = crop_mask[top : top + new_h, left : left + new_w]
            if unpadded.size == 0:
                continue
            area_ratio = float(np.count_nonzero(unpadded)) / float(unpadded.size)
            if area_ratio < self.min_area_ratio or area_ratio > self.max_area_ratio:
                continue

            # Deduplicate overlapping detections across different COCO classes on the same object
            is_duplicate = False
            for prev_mask in accepted_masks:
                inter = float(np.count_nonzero(unpadded & prev_mask))
                if inter == 0.0:
                    continue
                union = float(np.count_nonzero(unpadded | prev_mask))
                if union > 0.0 and (inter / union) > 0.55:
                    is_duplicate = True
                    break
            if is_duplicate:
                continue

            contours, _ = cv2.findContours(unpadded, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not contours:
                continue
            largest = max(contours, key=cv2.contourArea)
            if float(cv2.contourArea(largest)) / float(unpadded.size) < (self.min_area_ratio * 0.5):
                continue

            peri = cv2.arcLength(largest, True)
            approx = cv2.approxPolyDP(largest, 0.012 * peri, True)
            if len(approx) > 64:
                approx = cv2.approxPolyDP(largest, 0.025 * peri, True)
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
            xs = [p[0] for p in poly]
            ys = [p[1] for p in poly]
            span_w = max(xs) - min(xs)
            span_h = max(ys) - min(ys)
            if span_w < MIN_BOX_SPAN or span_h < MIN_BOX_SPAN:
                continue
            if (span_w * span_h) > self.max_area_ratio:
                continue

            accepted_masks.append(unpadded)
            results.append(SegmentedObject(polygon=poly, confidence=float(scores[idx]), source="onnx"))

        def _reading_order(det: SegmentedObject) -> tuple[int, float]:
            xs = [p[0] for p in det.polygon]
            ys = [p[1] for p in det.polygon]
            cx = (min(xs) + max(xs)) / 2.0
            cy = (min(ys) + max(ys)) / 2.0
            return (int(cy // 0.20), cx)

        results.sort(key=_reading_order)
        return results
