"""A synthetic grade sheet with a matching CNN network and keymap index.

A 4 x 4 street grid at the real sheets' scale (400 dpi, 1 in = 100 ft), drawn with
intersection circles, block outlines, printed grades, right-of-way widths, and one
centre-block crest with its tick. One block is split into two CNN segments, like
Filbert St between Hyde and Leavenworth. Every printed value is computed from the
same property-line convention the sheets use, so a correct pipeline passes all
checks. `truth` maps pixel positions to the text drawn there, for a fake reader.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from pyproj import Transformer

from dpw_digitize.work import Work, write_json

FT_PER_PX = 0.25
X0, Y0 = 6_007_000.0, 2_119_000.0
DX, DY = 481.25, 343.75
E_W = ["ALPHA ST", "BRAVO ST", "CHARLIE ST", "DELTA ST"]
N_S = ["FIRST AVE", "SECOND AVE", "THIRD AVE", "FOURTH AVE"]
WIDTH_NS = {"FIRST AVE": 68.75, "SECOND AVE": 82.5, "THIRD AVE": 68.75, "FOURTH AVE": 68.75}
WIDTH_EW = 68.75
CREST = {"street": 2, "block": 1, "elev": None}  # CHARLIE ST between SECOND and THIRD


def elev(i: int, j: int) -> float:
    return round(100 + 20 * i + 35 * j + (7 if (i, j) == (2, 2) else 0), 2)


@dataclass
class Synth:
    work: Work
    rotation: int
    affine: np.ndarray  # pixel -> map
    truth: list[dict] = field(default_factory=list)  # {"px": (x, y), "text": str}
    nodes: dict = field(default_factory=dict)  # (i, j) -> cnn
    grades: dict = field(default_factory=dict)  # (segment cnn) -> printed grade


def node_id(i, j):
    return 25_000_000 + j * 100 + i


def build(root: Path, sheet: str = "901", rotation: int = 0, tilt_deg: float = 3.0, poly_shift=(40.0, -25.0)) -> Synth:
    work = Work(root)
    t = math.radians(tilt_deg)

    def to_map(i, j):  # grid position -> State Plane feet, grid tilted by tilt_deg
        x, y = i * DX, j * DY
        return (X0 + x * math.cos(t) - y * math.sin(t), Y0 + x * math.sin(t) + y * math.cos(t))

    # --- network ---------------------------------------------------------
    to_ll = Transformer.from_crs("EPSG:2227", "EPSG:4326", always_xy=True)
    features = []
    segs = []
    cnn = 1000
    mid_node = 26_000_001
    for j, name in enumerate(E_W):
        for i in range(3):
            a, b = to_map(i, j), to_map(i + 1, j)
            if (i, j) == (1, 1):  # split into two CNN segments at a quarter
                m = (a[0] + (b[0] - a[0]) * 0.25, a[1] + (b[1] - a[1]) * 0.25)
                segs.append((cnn, name, node_id(i, j), mid_node, [a, m])); cnn += 1
                segs.append((cnn, name, mid_node, node_id(i + 1, j), [m, b])); cnn += 1
            else:
                segs.append((cnn, name, node_id(i, j), node_id(i + 1, j), [a, b])); cnn += 1
    for i, name in enumerate(N_S):
        for j in range(3):
            # Draw one line backwards (to-node first) to exercise orientation repair.
            pts = [to_map(i, j), to_map(i, j + 1)]
            if (i, j) == (3, 0):
                pts = pts[::-1]
            segs.append((cnn, name, node_id(i, j), node_id(i, j + 1), pts)); cnn += 1
    for c, name, f, tn, pts in segs:
        lon, lat = to_ll.transform([p[0] for p in pts], [p[1] for p in pts])
        features.append({
            "type": "Feature",
            "properties": {"cnn": str(c), "streetname": name, "f_node_cnn": str(f), "t_node_cnn": str(tn),
                           "active": "true"},
            "geometry": {"type": "LineString", "coordinates": [list(p) for p in zip(lon, lat)]},
        })
    write_json(work.cnn_dir / "streets.geojson", {"type": "FeatureCollection", "features": features})
    write_json(work.cnn_dir / "snapshot.json", {"source": "synthetic", "date": "2026-12-02", "features": len(features)})

    # --- sheet geometry -------------------------------------------------
    corners = [to_map(-0.45, -0.6), to_map(3.45, -0.6), to_map(3.45, 3.6), to_map(-0.45, 3.6)]
    cx = sum(p[0] for p in corners) / 4
    cy = sum(p[1] for p in corners) / 4
    theta = math.radians(tilt_deg + rotation)
    c, s = math.cos(theta), math.sin(theta)
    m = np.array([[c * FT_PER_PX, s * FT_PER_PX], [s * FT_PER_PX, -c * FT_PER_PX]])
    # Choose the image size from the corners, then the offset that centres them.
    inv_m = np.linalg.inv(m)
    px = [inv_m @ (np.array(p) - [cx, cy]) for p in corners]
    half_w = max(abs(p[0]) for p in px) + 160
    half_h = max(abs(p[1]) for p in px) + 160
    w, h = int(2 * half_w), int(2 * half_h)
    offset = np.array([cx, cy]) - m @ np.array([w / 2, h / 2])
    affine = np.hstack([m, offset.reshape(2, 1)])
    inverse = cv2.invertAffineTransform(affine)

    def P(xy):
        v = inverse @ np.array([xy[0], xy[1], 1.0])
        return float(v[0]), float(v[1])

    img = np.full((h, w), 255, np.uint8)
    cv2.rectangle(img, (80, 80), (w - 80, h - 80), 0, 8)
    synth = Synth(work, rotation, affine)
    # Street direction angles in pixel space for text.
    ew_angle = math.degrees(math.atan2(*(np.subtract(P(to_map(1, 0)), P(to_map(0, 0)))[::-1])))
    ns_angle = math.degrees(math.atan2(*(np.subtract(P(to_map(0, 1)), P(to_map(0, 0)))[::-1])))

    # Block outlines (property lines).
    for i in range(-1, 4):
        for j in range(-1, 4):
            xl = i * DX + (WIDTH_NS[N_S[i]] / 2 if i >= 0 else -200)
            xr = (i + 1) * DX - (WIDTH_NS[N_S[i + 1]] / 2 if i + 1 < 4 else -200)
            yb = j * DY + WIDTH_EW / 2 if j >= 0 else -230
            yt = (j + 1) * DY - WIDTH_EW / 2 if j + 1 < 4 else (j + 1) * DY + 230
            gx = lambda u, v: to_map(u / DX, v / DY)
            quad = [P(gx(xl, yb)), P(gx(xr, yb)), P(gx(xr, yt)), P(gx(xl, yt))]
            cv2.polylines(img, [np.array(quad, np.int32)], True, 0, 6)

    def text(s_, center, angle):
        _draw_text(img, s_, center, angle)
        synth.truth.append({"px": center, "text": s_})

    # Intersection circles and elevations.
    for i in range(4):
        for j in range(4):
            p = P(to_map(i, j))
            cv2.circle(img, (int(p[0]), int(p[1])), 96, 255, -1)
            cv2.circle(img, (int(p[0]), int(p[1])), 96, 0, 7)
            text(_fmt(elev(i, j)), p, 0)
            synth.nodes[(i, j)] = node_id(i, j)

    # Crest on CHARLIE ST between SECOND and THIRD AVE, at the middle of the graded length.
    i, j = 1, 2
    sb_a, sb_b = WIDTH_NS[N_S[i]] / 2, WIDTH_NS[N_S[i + 1]] / 2
    graded = DX - sb_a - sb_b
    crest_cl = sb_a + graded / 2
    crest_z = max(elev(i, j), elev(i + 1, j)) + 6.0
    CREST["elev"] = crest_z
    tick_a, tick_b = P(to_map(i + crest_cl / DX, j - 22 / DY)), P(to_map(i + crest_cl / DX, j + 22 / DY))
    cv2.line(img, (int(tick_a[0]), int(tick_a[1])), (int(tick_b[0]), int(tick_b[1])), 0, 5)
    crest_center = P(to_map(i + (crest_cl + 0) / DX, j))
    cv2.circle(img, (int(crest_center[0]), int(crest_center[1])), 96, 255, -1)
    cv2.circle(img, (int(crest_center[0]), int(crest_center[1])), 96, 0, 7)
    text(_fmt(crest_z), crest_center, 0)
    synth.crest = {"elev": crest_z, "chain_station": crest_cl, "graded": graded}

    # Printed grades and widths.
    for j, name in enumerate(E_W):
        for i in range(3):
            sb_a, sb_b = WIDTH_NS[N_S[i]] / 2, WIDTH_NS[N_S[i + 1]] / 2
            graded = DX - sb_a - sb_b
            if (i, j) == (1, 2):
                for frac, z0, z1 in ((0.25, elev(1, 2), crest_z), (0.75, crest_z, elev(2, 2))):
                    g = round(100 * abs(z1 - z0) / (graded / 2), 2)
                    text(f"{g:.2f}%", P(to_map(i + (sb_a + graded * frac) / DX, j + 18 / DY)), ew_angle)
            else:
                g = round(100 * abs(elev(i + 1, j) - elev(i, j)) / graded, 2)
                text(f"{g:.2f}%", P(to_map(i + 0.5, j + 18 / DY)), ew_angle)
    for i, name in enumerate(N_S):
        for j in range(3):
            graded = DY - WIDTH_EW
            g = round(100 * abs(elev(i, j + 1) - elev(i, j)) / graded, 2)
            text(f"{g:.2f}%", P(to_map(i + 18 / DX, j + 0.5)), ns_angle)
        # This avenue's width, written across it near its first block's start.
        text(f"{WIDTH_NS[name]:.2f}'", P(to_map(i - 4 / DX, 0.3)), ns_angle + 90)
    for j, name in enumerate(E_W):
        text(f"{WIDTH_EW:.2f}'", P(to_map(0.22, j - 4 / DY)), ew_angle + 90)

    sheet_dir = work.tif_dir
    sheet_dir.mkdir(parents=True, exist_ok=True)
    from PIL import Image

    Image.fromarray(img > 127).save(work.tif_path(sheet), compression="group4")

    # Index polygon: the sheet's coverage, shifted a little as real ones are.
    poly = [(p[0] + poly_shift[0], p[1] + poly_shift[1]) for p in corners] + [corners[0]]
    poly[-1] = poly[0]
    ll = [to_ll.transform(*p) for p in poly]
    for srid, ring in ((2227, poly), (4326, ll)):
        write_json(work.index_dir / f"keymap_{srid}.geojson", {
            "type": "FeatureCollection",
            "features": [{"type": "Feature", "properties": {"GRADEMAP_": sheet},
                          "geometry": {"type": "Polygon", "coordinates": [[list(p) for p in ring]]}}],
        })
    write_json(work.index_dir / "index.json", {sheet: {"name": sheet, "url": f"synthetic://{sheet}",
                                                       "last_modified": "Mon, 01 Jan 2024 00:00:00 GMT"}})
    return synth


def _fmt(v: float) -> str:
    return f"{v:g}"


def _draw_text(img, s, center, angle, scale=2.0, thick=6):
    font = cv2.FONT_HERSHEY_SIMPLEX
    (tw, th), base = cv2.getTextSize(s, font, scale, thick)
    pad = 10
    patch = np.full((th + base + 2 * pad, tw + 2 * pad), 255, np.uint8)
    cv2.putText(patch, s, (pad, th + pad), font, scale, 0, thick, cv2.LINE_AA)
    ph, pw = patch.shape
    rot = cv2.getRotationMatrix2D((pw / 2, ph / 2), -angle, 1.0)
    cos, sin = abs(rot[0, 0]), abs(rot[0, 1])
    nw, nh = int(ph * sin + pw * cos), int(ph * cos + pw * sin)
    rot[0, 2] += nw / 2 - pw / 2
    rot[1, 2] += nh / 2 - ph / 2
    patch = cv2.warpAffine(patch, rot, (nw, nh), borderValue=255)
    x0, y0 = int(center[0] - nw / 2), int(center[1] - nh / 2)
    region = img[y0 : y0 + nh, x0 : x0 + nw]
    np.minimum(region, patch[: region.shape[0], : region.shape[1]], out=region)


def fake_table(work: Work, sheet: str, truth: list[dict], tol_px: float = 90) -> dict[str, str]:
    """Map each detected candidate to the truth text drawn nearest its centre."""
    from dpw_digitize.work import read_json

    detect = read_json(work.step_path(sheet, "detect"))
    table = {}
    for cand in detect["candidates"]:
        cx, cy = cand["center_px"]
        best = min(truth, key=lambda t: math.hypot(t["px"][0] - cx, t["px"][1] - cy))
        if math.hypot(best["px"][0] - cx, best["px"][1] - cy) <= tol_px:
            # Widths are written across the street, so a reader finds them a quarter turn round.
            rotation = 90 if best["text"].endswith("'") and cand["kind"] == "text" else 0
            table[cand["id"]] = (best["text"], rotation)
    return table
