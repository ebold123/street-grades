"""prep: decode the TIFF, remove specks, find the frame and title block, save a preview."""

from __future__ import annotations

import cv2
import numpy as np

from .imaging import Frame, crop, despeckle, find_frame, load_ink, preview, save_ink, save_png, to_paper
from .work import Work, sheet_slug

PREVIEW_FACTOR = 8


def find_title_block(ink: np.ndarray, frame: Frame) -> list[int] | None:
    """Find a ruled box inside the top or bottom band of the frame (revision table).

    Returns [x0, y0, x1, y1] or None. A wrong pick is harmless: review shows the
    crop and the reviewer types the revision date.
    """
    fw, fh = frame.x1 - frame.x0, frame.y1 - frame.y0
    bands = [
        (frame.x0, frame.y0, frame.x1, frame.y0 + int(fh * 0.2)),
        (frame.x0, frame.y1 - int(fh * 0.2), frame.x1, frame.y1),
    ]
    best = None
    for bx0, by0, bx1, by1 in bands:
        band = ink[by0:by1, bx0:bx1]
        if band.size == 0:
            continue
        closed = cv2.morphologyEx(band, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        contours, _ = cv2.findContours(closed, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            x, y, w, h = cv2.boundingRect(cnt)
            area = w * h
            if not (0.003 * fw * fh < area < 0.06 * fw * fh and 1.2 < w / max(h, 1) < 6):
                continue
            rect_fill = cv2.contourArea(cnt) / area
            if rect_fill < 0.8:
                continue
            score = area * rect_fill
            if best is None or score > best[0]:
                best = (score, [bx0 + x, by0 + y, bx0 + x + w, by0 + y + h])
    return best[1] if best else None


def run(work: Work, sheet: str) -> str:
    src = work.tif_path(sheet)
    if not src.exists():
        raise FileNotFoundError(f"{src} not found; run 'mirror' first")
    ink = load_ink(src)
    clean, removed = despeckle(ink)
    frame = find_frame(clean)
    title = find_title_block(clean, frame)
    out = work.sheet_dir(sheet)
    save_ink(out / "clean.tif", clean)
    save_png(out / "preview.png", preview(clean, PREVIEW_FACTOR))
    if title:
        save_png(out / "title.png", to_paper(crop(clean, tuple(title), pad=20)))
    else:  # no ruled box found: keep the four frame corners for the reviewer
        fw, fh = frame.x1 - frame.x0, frame.y1 - frame.y0
        cw, ch = int(fw * 0.3), int(fh * 0.15)
        for name, (x, y) in {
            "tl": (frame.x0, frame.y0),
            "tr": (frame.x1 - cw, frame.y0),
            "bl": (frame.x0, frame.y1 - ch),
            "br": (frame.x1 - cw, frame.y1 - ch),
        }.items():
            save_png(out / f"title_{name}.png", to_paper(crop(clean, (x, y, x + cw, y + ch))))
    h, w = ink.shape
    work.write_step(
        sheet,
        "prep",
        {
            "slug": sheet_slug(sheet),
            "size": [w, h],
            "specks_removed": removed,
            "frame": frame.as_list(),
            "frame_sides_from_lines": frame.sides_from_lines,
            "title_block": title,
            "preview_factor": PREVIEW_FACTOR,
        },
    )
    return f"frame {frame.as_list()} ({frame.sides_from_lines}/4 ruled), title {'found' if title else 'not found'}"
