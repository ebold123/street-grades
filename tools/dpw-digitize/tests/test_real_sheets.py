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
