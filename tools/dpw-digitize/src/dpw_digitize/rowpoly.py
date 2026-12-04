"""Right-of-way widths from DataSF's "Right of Way Polygons" (h8n7-e4ns, PDDL).

The dataset apportions the street right of way into one polygon per street segment
and one per intersection, keyed by CNN, with each polygon's area and perimeter in
square feet and feet (CA State Plane). A segment's polygon runs from one
intersection polygon to the next, property line to property line, so it is close to
a rectangle: its short side is the right-of-way width. For a rectangle with area A
and perimeter P the sides are (P/2 +- sqrt(P^2/4 - 4A)) / 2.

These widths replace the widths read off the sheets for block lengths. Printed widths
are kept only as a cross-check. A polygon that is nearly square (a very short
segment) gives an ambiguous width and is skipped, as is anything outside 10 to 150 ft.
"""

from __future__ import annotations

import hashlib
import json
import math

import httpx

from .work import Work, log, now_iso, read_json, write_json

ROW_URL = "https://data.sfgov.org/resource/h8n7-e4ns.json"
MIN_ASPECT = 1.4  # long side / short side; squarer polygons are ambiguous
WIDTH_RANGE = (10.0, 150.0)


def rectangle_sides(area: float, perimeter: float) -> tuple[float, float] | None:
    """(short, long) sides of the rectangle with this area and perimeter."""
    half = perimeter / 2
    disc = half * half - 4 * area
    if area <= 0 or perimeter <= 0 or disc < 0:
        return None
    root = math.sqrt(disc)
    return (half - root) / 2, (half + root) / 2


def width_from_polygon(area: float, perimeter: float) -> tuple[float | None, float | None]:
    """(width ft or None, aspect ratio)."""
    sides = rectangle_sides(area, perimeter)
    if sides is None or sides[0] <= 0:
        return None, None
    short, long_ = sides
    aspect = long_ / short
    if aspect < MIN_ASPECT or not (WIDTH_RANGE[0] <= short <= WIDTH_RANGE[1]):
        return None, round(aspect, 2)
    return round(short, 2), round(aspect, 2)


def fetch(work: Work, http: httpx.Client) -> dict:
    """Download cnn, polygon id, area and perimeter; save widths per CNN segment."""
    resp = http.get(ROW_URL, params={"$select": "cnn,fid_1,shape_area,shape_leng", "$limit": "200000"})
    resp.raise_for_status()
    rows = resp.json()
    if not rows or "cnn" not in rows[0] or "shape_area" not in rows[0]:
        raise RuntimeError(f"right-of-way polygons: unexpected fields {sorted(rows[0]) if rows else 'no rows'}")
    widths: dict[str, dict] = {}
    skipped = 0
    for r in rows:
        try:
            cnn = str(int(float(r["cnn"])))
            area, perim = float(r["shape_area"]), float(r["shape_leng"])
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        width, aspect = width_from_polygon(area, perim)
        if width is None:
            skipped += 1
            continue
        widths[cnn] = {"width_ft": width, "polygon_id": r.get("fid_1"), "aspect": aspect}
    write_json(work.root / "row" / "widths.json", widths)
    meta = {"source": str(resp.url), "dataset": "h8n7-e4ns", "date": now_iso(), "polygons": len(rows),
            "segments_with_width": len(widths), "skipped": skipped,
            "sha256": hashlib.sha256(resp.content).hexdigest()}
    write_json(work.root / "row" / "snapshot.json", meta)
    log(f"right of way: {len(widths)} segment widths from {len(rows)} polygons")
    return meta


def load(work: Work) -> dict[int, dict]:
    """Widths by CNN segment, or {} when the snapshot is missing."""
    path = work.root / "row" / "widths.json"
    if not path.exists():
        return {}
    return {int(k): v for k, v in read_json(path).items()}


def dumps(widths: dict) -> str:  # debugging helper
    return json.dumps(widths, indent=1)
