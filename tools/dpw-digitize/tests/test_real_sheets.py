"""Smoke tests on real grade sheets, when they have been mirrored.

Set DPW_TEST_TIFS to a folder holding 011_gm.tif and 090_gm.tif (for example
~/dpw-work/tif). Skipped otherwise; the sheets are not stored in the repo.
"""

import os
from pathlib import Path

import pytest

from dpw_digitize.detect import find_boxes, find_text
from dpw_digitize.imaging import despeckle, find_circles, find_frame, load_ink

TIFS = Path(os.environ.get("DPW_TEST_TIFS", "~/dpw-work/tif")).expanduser()


def sheet(name):
    path = TIFS / f"{name}_gm.tif"
    if not path.exists():
        pytest.skip(f"{path} not present")
    ink, _ = despeckle(load_ink(path))
    return ink


def test_sheet_090_circles_frame_and_labels():
    ink = sheet("090")
    frame = find_frame(ink)
    assert frame.sides_from_lines == 4
    circles = find_circles(ink)
    assert len(circles) == 28  # a 4 x 7 grid of intersections
    circ = [c.as_dict() for c in circles]
    assert len(find_boxes(ink, circ)) >= 8  # break elevations in ovals
    assert len(find_text(ink, circ, find_boxes(ink, circ))) > 100


def test_sheet_011_circles():
    ink = sheet("011")
    circles = find_circles(ink)
    # 32 intersections plus four centre-block crests (157, 270, 294, 239)
    assert 34 <= len(circles) <= 38


def test_sheet_011_circles_read_with_rapidocr(tmp_path):
    """The Filbert St elevations (280 at Hyde, 270 mid-block, 205 at Leavenworth) read correctly."""
    pytest.importorskip("rapidocr")
    import cv2

    from dpw_digitize.detect import save_crop
    from dpw_digitize.read import RapidEngine, parse

    ink = sheet("011")
    engine = RapidEngine()
    values = set()
    for i, c in enumerate(find_circles(ink)):
        c = c.as_dict()
        r = c["r"] * 0.78
        path = tmp_path / f"c{i}.png"
        save_crop(ink, [int(c["x"] - r), int(c["y"] - r), int(c["x"] + r), int(c["y"] + r)], path)
        for text, conf in engine.read(cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)):
            label, value = parse(text, "circle")
            if label == "elevation":
                values.add(value)
    assert {280.0, 270.0, 205.0} <= values
