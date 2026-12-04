"""Image helpers shared by the steps. Arrays are uint8, ink = 1, paper = 0."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None

# Sheets are scanned at 400 dpi and drawn at 1 in = 100 ft, so a pixel is 0.25 ft.
# Georef also tries other scales; these defaults only size detection windows.
DPI = 400
FT_PER_PX = 0.25

# Intersection circles are about 0.95 in across on the sheets (r ~ 96 px).
CIRCLE_R_MIN_PX = 60
CIRCLE_R_MAX_PX = 150


def load_ink(path: Path) -> np.ndarray:
    img = Image.open(path)
    if img.mode == "1":
        arr = np.array(img, dtype=bool)
        return (~arr).astype(np.uint8)
    return (np.array(img.convert("L")) < 128).astype(np.uint8)


def save_ink(path: Path, ink: np.ndarray) -> None:
    """Save as a Group 4 TIFF, the same compact format as the originals."""
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(ink == 0).save(path, compression="group4")


def despeckle(ink: np.ndarray, min_area: int = 16) -> tuple[np.ndarray, int]:
    """Remove connected specks smaller than min_area pixels. Returns (clean, removed)."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    small = np.zeros(n, dtype=bool)
    small[1:] = stats[1:, cv2.CC_STAT_AREA] < min_area
    clean = ink.copy()
    clean[small[labels]] = 0
    return clean, int(small.sum())


@dataclass
class Frame:
    x0: int
    y0: int
    x1: int
    y1: int
    sides_from_lines: int  # how many of the 4 sides came from drawn lines

    def as_list(self) -> list[int]:
        return [self.x0, self.y0, self.x1, self.y1]

    def corners(self) -> list[tuple[float, float]]:
        """Pixel corners in order top-left, top-right, bottom-right, bottom-left."""
        return [(self.x0, self.y0), (self.x1, self.y0), (self.x1, self.y1), (self.x0, self.y1)]


def find_frame(ink: np.ndarray) -> Frame:
    """Find the drawing frame from long ruled lines; fall back to the ink extent per side."""
    h, w = ink.shape
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(50, w // 8), 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(50, h // 8)))
    hl = cv2.morphologyEx(ink, cv2.MORPH_OPEN, hk)
    vl = cv2.morphologyEx(ink, cv2.MORPH_OPEN, vk)
    rows = np.where(hl.sum(axis=1) > 0.3 * w)[0]
    cols = np.where(vl.sum(axis=0) > 0.3 * h)[0]
    ys, xs = np.nonzero(ink[:: 4, :: 4])
    ext = (
        int(np.percentile(xs, 0.5)) * 4,
        int(np.percentile(ys, 0.5)) * 4,
        int(np.percentile(xs, 99.5)) * 4,
        int(np.percentile(ys, 99.5)) * 4,
    )
    sides = 0

    def pick(candidates: np.ndarray, low: bool, fallback: int, limit: int) -> int:
        nonlocal sides
        near = candidates[candidates < limit * 0.35] if low else candidates[candidates > limit * 0.65]
        if len(near):
            sides += 1
            return int(near.min() if low else near.max())
        return fallback

    return Frame(
        x0=pick(cols, True, ext[0], w),
        y0=pick(rows, True, ext[1], h),
        x1=pick(cols, False, ext[2], w),
        y1=pick(rows, False, ext[3], h),
        sides_from_lines=sides,
    )


def preview(ink: np.ndarray, factor: int = 8) -> np.ndarray:
    """Grayscale preview (paper white) downsampled by factor with area averaging."""
    h, w = ink.shape
    paper = (1 - ink) * 255
    return cv2.resize(paper.astype(np.uint8), (w // factor, h // factor), interpolation=cv2.INTER_AREA)


def save_png(path: Path, gray: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), gray)


@dataclass
class Circle:
    x: float
    y: float
    r: float
    ring: float  # fraction of the circumference that is ink
    inside: float  # ink fraction inside the circle

    def as_dict(self) -> dict:
        return {k: round(float(v), 3) for k, v in self.__dict__.items()}


def find_circles(ink: np.ndarray, r_min: int = CIRCLE_R_MIN_PX, r_max: int = CIRCLE_R_MAX_PX) -> list[Circle]:
    """Hough candidates on a 1:4 copy, kept only if they pass a closed-ring test."""
    h, w = ink.shape
    small = cv2.resize(((1 - ink) * 255).astype(np.uint8), (w // 4, h // 4), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (5, 5), 1.5)
    found = cv2.HoughCircles(
        small,
        cv2.HOUGH_GRADIENT,
        dp=1,
        minDist=r_min // 2,
        param1=120,
        param2=22,
        minRadius=r_min // 4,
        maxRadius=r_max // 4,
    )
    if found is None:
        return []
    out: list[Circle] = []
    for cx, cy, r in found[0]:
        circle = ring_test(ink, cx * 4, cy * 4, r * 4)
        if circle is not None:
            out.append(circle)
    return dedupe_circles(out)


def ring_test(ink: np.ndarray, cx: float, cy: float, r: float) -> Circle | None:
    """Refine radius and centre; accept only a closed, mostly empty ring."""
    h, w = ink.shape
    angles = np.deg2rad(np.arange(0, 360, 2.0))
    best: tuple[float, float, float, float] | None = None
    for dx in (-6, 0, 6):
        for dy in (-6, 0, 6):
            for dr in range(-10, 11, 2):
                rr = r + dr
                if rr <= 10:
                    continue
                xs = (cx + dx + rr * np.cos(angles)).astype(int)
                ys = (cy + dy + rr * np.sin(angles)).astype(int)
                if xs.min() < 2 or ys.min() < 2 or xs.max() >= w - 2 or ys.max() >= h - 2:
                    continue
                # A 3x3 neighbourhood tolerates line thickness and wobble.
                hit = np.zeros(len(xs), dtype=bool)
                for ox in (-2, 0, 2):
                    for oy in (-2, 0, 2):
                        hit |= ink[ys + oy, xs + ox] > 0
                frac = float(hit.mean())
                if best is None or frac > best[3]:
                    best = (cx + dx, cy + dy, rr, frac)
    if best is None or best[3] < 0.85:
        return None
    bx, by, br, frac = best
    yy, xx = np.ogrid[: h, : w]
    y0, y1 = int(max(0, by - br)), int(min(h, by + br))
    x0, x1 = int(max(0, bx - br)), int(min(w, bx + br))
    patch = ink[y0:y1, x0:x1]
    mask = (xx[:, x0:x1] - bx) ** 2 + (yy[y0:y1, :] - by) ** 2 < (br * 0.8) ** 2
    inside = float(patch[mask].mean()) if mask.any() else 1.0
    if inside > 0.35:  # a filled blob or dense hatching, not a labelled circle
        return None
    return Circle(bx, by, br, frac, inside)


def dedupe_circles(circles: list[Circle]) -> list[Circle]:
    circles = sorted(circles, key=lambda c: -c.ring)
    kept: list[Circle] = []
    for c in circles:
        if all(math.hypot(c.x - k.x, c.y - k.y) > max(c.r, k.r) for k in kept):
            kept.append(c)
    return kept


def crop(ink: np.ndarray, box: tuple[int, int, int, int], pad: int = 0) -> np.ndarray:
    h, w = ink.shape
    x0, y0, x1, y1 = box
    x0, y0 = max(0, int(x0) - pad), max(0, int(y0) - pad)
    x1, y1 = min(w, int(x1) + pad), min(h, int(y1) + pad)
    return ink[y0:y1, x0:x1]


def to_paper(ink_patch: np.ndarray) -> np.ndarray:
    return ((1 - ink_patch) * 255).astype(np.uint8)
