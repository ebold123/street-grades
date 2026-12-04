"""detect: find label candidates on a georeferenced sheet and save them as crops.

Candidates:
  circle  intersection circles (from georef); unmatched ones are crests or breaks
  box     rounded boxes and ovals: alley-mouth, curb and break elevations
  text    word blobs: grades, right-of-way widths, station dimensions, "See Q-..." notes
  tick    short lines across a street's centreline that mark a grade break

Each candidate inside a street corridor gets the CNN segment it lies on, its
station (ft from the segment's from-node, along the centreline) and its lateral
offset. Text crops are rotated so the street runs left to right; the reader tries
the other orientations itself.
"""

from __future__ import annotations

import math

import cv2
import numpy as np

from .cnn import Segment, load_network, locate_on_polyline
from .georef import apply
from .imaging import crop, load_ink, save_png, to_paper
from .mirror import sheet_polygon
from .work import Work

CORRIDOR_FT = 55.0  # half-width of the band searched along a street
NEAR_NODE_FT = 40.0
TICK_BAND_FT = 22.0
END_ZONE_FT = 55.0  # ticks closer than this to a node are block-end property lines
TICK_ISOLATION_FT = 12.0


def find_boxes(ink: np.ndarray, circles: list[dict]) -> list[list[int]]:
    """Boxed or oval labels, found by their clean white interiors (holes)."""
    contours, hierarchy = cv2.findContours(ink, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    if hierarchy is None:
        return out
    for i, cnt in enumerate(contours):
        if hierarchy[0][i][3] == -1:  # holes only
            continue
        x, y, w, h = cv2.boundingRect(cnt)
        long_side, short_side = max(w, h), min(w, h)
        if not (70 <= long_side <= 500 and 32 <= short_side <= 200 and long_side / short_side >= 1.3):
            continue
        area = cv2.contourArea(cnt)
        if area < 0.55 * w * h or area < 0.9 * cv2.contourArea(cv2.convexHull(cnt)):
            continue
        cx, cy = x + w / 2, y + h / 2
        if any(math.hypot(cx - c["x"], cy - c["y"]) < c["r"] for c in circles):
            continue
        mask = np.zeros((h, w), np.uint8)
        cv2.drawContours(mask, [cnt - [x, y]], -1, 1, -1)
        fill = ink[y : y + h, x : x + w][mask > 0].mean()
        if 0.03 < fill < 0.45:  # some lettering inside, not a blank or solid shape
            out.append([int(x), int(y), int(x + w), int(y + h)])
    return out


def find_text(ink: np.ndarray, circles: list[dict], boxes: list[list[int]]) -> list[list[int]]:
    """Word blobs once circles, boxes and long ruled lines are masked out."""
    work = ink.copy()
    for c in circles:
        cv2.circle(work, (int(c["x"]), int(c["y"])), int(c["r"] + 12), 0, -1)
    for x0, y0, x1, y1 in boxes:
        cv2.rectangle(work, (x0 - 10, y0 - 10), (x1 + 10, y1 + 10), 0, -1)
    for k in ((161, 1), (1, 161)):
        lines = cv2.morphologyEx(work, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, k))
        work[cv2.dilate(lines, np.ones((5, 5), np.uint8)) > 0] = 0
    n, labels, stats, _ = cv2.connectedComponentsWithStats(work, connectivity=8)
    keep = np.zeros(n, dtype=bool)
    sizes = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT])
    keep[1:] = (stats[1:, cv2.CC_STAT_AREA] >= 25) & (sizes[1:] <= 220)
    glyphs = keep[labels].astype(np.uint8)
    merged = cv2.dilate(glyphs, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (23, 23)))
    n2, _, stats2, _ = cv2.connectedComponentsWithStats(merged, connectivity=8)
    out = []
    for i in range(1, n2):
        x, y, w, h, _ = stats2[i]
        if 45 <= max(w, h) <= 900 and 28 <= min(w, h) <= 260:
            out.append([int(x), int(y), int(x + w), int(y + h)])
    return out


def segment_px(seg: Segment, inverse: np.ndarray) -> np.ndarray:
    return apply(inverse, np.array(seg.coords))


def assign(xy_ft: tuple[float, float], segments: list[Segment], corridor: float = CORRIDOR_FT):
    """Nearest segment whose corridor holds the point: (segment, station, offset) or None."""
    best = None
    for seg in segments:
        station, dist = locate_on_polyline(seg.coords, xy_ft)
        length = seg.length_ft
        if dist <= corridor and -5 <= station <= length + 5 and (best is None or dist < best[2]):
            best = (seg, station, dist)
    if best is None:
        return None
    seg, station, dist = best
    side = _side(seg.coords, station, xy_ft)
    return seg, station, side * dist


def _side(coords, station, xy) -> float:
    """+1 left of the direction of travel, -1 right."""
    a, b = _piece_at(coords, station)
    cross = (b[0] - a[0]) * (xy[1] - a[1]) - (b[1] - a[1]) * (xy[0] - a[0])
    return 1.0 if cross >= 0 else -1.0


def _piece_at(coords, station):
    run = 0.0
    for a, b in zip(coords, coords[1:]):
        length = math.dist(a, b)
        if run + length >= station:
            return a, b
        run += length
    return coords[-2], coords[-1]


def point_at(coords, station) -> tuple[float, float]:
    run = 0.0
    for a, b in zip(coords, coords[1:]):
        length = math.dist(a, b)
        if length and run + length >= station:
            t = (station - run) / length
            return a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
        run += length
    return coords[-1]


def find_ticks(ink: np.ndarray, seg: Segment, inverse: np.ndarray, ft_per_px: float) -> list[float]:
    """Stations (ft) where a short line crosses the centreline, away from both ends."""
    length = seg.length_ft
    h, w = ink.shape
    stations = []
    run_start = None
    for s in np.arange(END_ZONE_FT, length - END_ZONE_FT, 1.0):
        a, b = _piece_at(seg.coords, s)
        dx, dy = b[0] - a[0], b[1] - a[1]
        norm = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / norm, dx / norm
        p = point_at(seg.coords, s)
        offsets = np.arange(-TICK_BAND_FT, TICK_BAND_FT, ft_per_px * 2)
        pts = np.array([[p[0] + o * nx, p[1] + o * ny] for o in offsets])
        px = apply(inverse, pts).round().astype(int)
        inside = (px[:, 0] >= 2) & (px[:, 0] < w - 2) & (px[:, 1] >= 2) & (px[:, 1] < h - 2)
        if not inside.all():
            continue
        hits = np.zeros(len(px), dtype=bool)
        for ox in (-2, 0, 2):  # tolerate a tick that is not exactly perpendicular
            hits |= ink[px[:, 1], px[:, 0] + ox] > 0
        on = hits.mean() >= 0.5
        if on and run_start is None:
            run_start = s
        elif not on and run_start is not None:
            if s - run_start <= 4:  # a thin line, not a filled area
                stations.append(round((run_start + s) / 2, 1))
            run_start = None
    # A tick stands alone; strokes in a cluster are lettering written across the street.
    return [s for i, s in enumerate(stations)
            if all(abs(s - o) >= TICK_ISOLATION_FT for j, o in enumerate(stations) if j != i)]


def save_crop(ink, box, path, rotate_deg: float = 0.0, pad: int = 14) -> None:
    patch = to_paper(crop(ink, tuple(box), pad=pad))
    if abs(rotate_deg) > 0.5:
        h, w = patch.shape
        m = cv2.getRotationMatrix2D((w / 2, h / 2), rotate_deg, 1.0)
        cos, sin = abs(m[0, 0]), abs(m[0, 1])
        nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
        m[0, 2] += nw / 2 - w / 2
        m[1, 2] += nh / 2 - h / 2
        patch = cv2.warpAffine(patch, m, (nw, nh), borderValue=255)
    save_png(path, patch)


def run(work: Work, sheet: str) -> str:
    georef = work.read_step(sheet, "georef")
    if georef["status"] != "ok":
        raise RuntimeError(f"georef status is {georef['status']}; add control points in overrides.yaml")
    affine = np.array(georef["affine"])
    inverse = np.array(georef["inverse"])
    ft_per_px = georef["ft_per_px"]
    ink = load_ink(work.sheet_dir(sheet) / "clean.tif")
    h, w = ink.shape
    network = load_network(work.cnn_dir / "streets.geojson")
    poly = sheet_polygon(work, sheet)
    candidates_segments = network.segments_in(poly, buffer_ft=400)

    # Keep segments that are drawn on this sheet (at least half inside the image).
    segments = []
    seg_info = []
    for seg in candidates_segments:
        px = segment_px(seg, inverse)
        inside = ((px[:, 0] >= 0) & (px[:, 0] < w) & (px[:, 1] >= 0) & (px[:, 1] < h)).mean()
        if inside >= 0.5:
            segments.append(seg)
            seg_info.append(
                {"cnn": seg.cnn, "name": seg.name, "from": seg.from_node, "to": seg.to_node,
                 "length_ft": round(seg.length_ft, 2), "px": px.round(1).tolist()}
            )

    crops_dir = work.sheet_dir(sheet) / "crops"
    candidates: list[dict] = []
    found = {"circle": 0, "box": 0, "text": 0}
    skipped = {"text_off_street": 0}

    def add(kind: str, box: list[int], center_px, extra: dict, rotate: float = 0.0) -> None:
        found[kind] += 1
        cid = f"{kind[0]}{len(candidates):04d}"
        xy = tuple(apply(affine, np.array([center_px]))[0])
        placed = assign(xy, segments)
        entry = {"id": cid, "kind": kind, "px_box": box, "center_px": [round(v, 1) for v in center_px],
                 "map_xy": [round(v, 2) for v in xy], **extra}
        if placed:
            seg, station, offset = placed
            entry.update(segment=seg.cnn, station_ft=round(station, 2), offset_ft=round(offset, 2))
            if kind == "text":
                rotate = _street_angle_px(seg, station, inverse)
        else:
            entry.update(segment=None, station_ft=None, offset_ft=None)
        entry["near_node"] = _near_node(network, xy, segments)
        if kind == "text" and not placed:
            skipped["text_off_street"] += 1
            return  # words off every street are names or notes about lots; not read
        entry["rotate_deg"] = round(rotate, 2)
        entry["crop"] = f"crops/{cid}.png"
        save_crop(ink, box, crops_dir / f"{cid}.png", rotate)
        candidates.append(entry)

    for c in georef["circles"]:
        inner = c["r"] * 0.78
        box = [int(c["x"] - inner), int(c["y"] - inner), int(c["x"] + inner), int(c["y"] + inner)]
        add("circle", box, (c["x"], c["y"]), {"node": c["node"], "r_px": c["r"]})
    boxes = find_boxes(ink, georef["circles"])
    for b in boxes:
        add("box", b, ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), {})
    for t in find_text(ink, georef["circles"], boxes):
        add("text", t, ((t[0] + t[2]) / 2, (t[1] + t[3]) / 2), {})

    ticks = []
    for seg in segments:
        for station in find_ticks(ink, seg, inverse, ft_per_px):
            p = point_at(seg.coords, station)
            ticks.append({"segment": seg.cnn, "station_ft": station,
                          "center_px": apply(inverse, np.array([p]))[0].round(1).tolist()})

    work.write_step(sheet, "detect", {"segments": seg_info, "candidates": candidates, "ticks": ticks,
                                      "found": found, "skipped": skipped})
    counts = {k: sum(1 for c in candidates if c["kind"] == k) for k in ("circle", "box", "text")}
    return (f"{len(segments)} segments, {counts['circle']} circles, {counts['box']} boxes, {counts['text']} text "
            f"({skipped['text_off_street']} more off every street, not read), {len(ticks)} ticks")


def _near_node(network, xy, segments) -> int | None:
    best = None
    for seg in segments:
        for node_id in (seg.from_node, seg.to_node):
            node = network.nodes[node_id]
            d = math.hypot(node.x - xy[0], node.y - xy[1])
            if d <= NEAR_NODE_FT and (best is None or d < best[1]):
                best = (node_id, d)
    return best[0] if best else None


def _street_angle_px(seg: Segment, station: float, inverse: np.ndarray) -> float:
    """Rotation (degrees, OpenCV sense) that makes the street run left to right in the crop."""
    a, b = _piece_at(seg.coords, station)
    pa, pb = apply(inverse, np.array([a, b]))
    angle = math.degrees(math.atan2(pb[1] - pa[1], pb[0] - pa[0]))
    # Fold into (-90, 90] so text is never rotated more than a quarter turn here.
    if angle > 90:
        angle -= 180
    elif angle <= -90:
        angle += 180
    return angle
