"""Optional synthetic diagnostic-image payload hook.

Generates a small grayscale "phantom" (soft ellipse + structure + noise) and a
metadata/quality record. Pixels are *not* sent by default - real devices would
upload bulk imaging via a separate channel (DICOM/object storage) and only
announce it with metadata on the telemetry bus.

Integration point: replace :meth:`SyntheticImageSource.next_image` with a reader
for sample scans (e.g. ``cv2.imread``) - the metadata/quality code is unchanged.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any

import numpy as np
from scipy.signal import convolve2d

_IMMERKAER = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], dtype=float)


def estimate_noise_sigma(img: np.ndarray) -> float:
    """Immerkaer fast noise-level estimate for a 2-D float image in [0, 1]."""
    h, w = img.shape
    conv = convolve2d(img, _IMMERKAER, mode="valid")
    return float(np.sqrt(np.pi / 2.0) * np.abs(conv).sum() / (6.0 * (w - 2) * (h - 2)))


def sharpness(img: np.ndarray) -> float:
    """Variance of the discrete Laplacian (higher = sharper)."""
    lap = convolve2d(img, np.array([[0, 1, 0], [1, -4, 1], [0, 1, 0]], float), mode="valid")
    return float(lap.var())


def image_quality(img: np.ndarray) -> dict[str, float]:
    """Heuristic quality score in [0, 1] from SNR and contrast (placeholder metric)."""
    sigma = max(estimate_noise_sigma(img), 1e-6)
    contrast = float(img.std())
    snr_db = 20.0 * np.log10(max(contrast, 1e-6) / sigma)
    score = float(np.clip((snr_db - 3.0) / 22.0, 0.0, 1.0))
    return {
        "noise_sigma_est": round(sigma, 5),
        "contrast": round(contrast, 4),
        "snr_db": round(float(snr_db), 2),
        "quality_score": round(score, 3),
    }


class SyntheticImageSource:
    """Deterministic synthetic scan generator."""

    def __init__(self, seed: int = 0, size: int = 64) -> None:
        self._rng = np.random.default_rng(seed + 10_007)
        self._size = size
        self._n = 0

    def next_image(self) -> np.ndarray:
        n = self._size
        yy, xx = np.mgrid[0:n, 0:n] / (n - 1) - 0.5
        cx, cy = self._rng.uniform(-0.05, 0.05, 2)
        body = np.exp(-(((xx - cx) / 0.32) ** 2 + ((yy - cy) / 0.40) ** 2) ** 2)
        lesion = 0.35 * np.exp(-(((xx - 0.1) / 0.07) ** 2 + ((yy + 0.08) / 0.07) ** 2))
        img = 0.15 + 0.55 * body + lesion * body
        sigma = float(self._rng.uniform(0.005, 0.08))
        img = img + self._rng.normal(0.0, sigma, img.shape)
        return np.clip(img, 0.0, 1.0)

    def next_payload(self, device_id: str, t: float, include_pixels: bool = False) -> dict[str, Any]:
        img = self.next_image()
        self._n += 1
        u8 = (img * 255).astype(np.uint8)
        payload: dict[str, Any] = {
            "image_id": f"{device_id}-IMG-{self._n:05d}",
            "t": round(float(t), 3),
            "modality": "synthetic-phantom",
            "width": int(u8.shape[1]),
            "height": int(u8.shape[0]),
            "channels": 1,
            "dtype": "uint8",
            "sharpness": round(sharpness(img), 6),
            "sha256": hashlib.sha256(u8.tobytes()).hexdigest(),
            **image_quality(img),
        }
        if include_pixels:
            payload["pixels_b64"] = base64.b64encode(u8.tobytes()).decode("ascii")
        return payload
