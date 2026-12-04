"""georef: fit each sheet's pixel grid to State Plane feet using intersection circles.

1. Detect circles (Hough on a 1:4 copy plus a closed-ring test).
2. Seed a similarity transform for each of the four 90-degree rotations: the frame
   centre goes to the index polygon's centroid, the scale is the sheet's nominal
   1 in = 100 ft at 400 dpi (other common scales are tried too), and the tilt is
   the polygon's edge angle.
3. For each seed, every circle votes for the offsets to CNN intersections near
   where it lands; the offset with the most votes wins. The seed with the most
   matched circles is kept.
4. Refine with a RANSAC affine fit to the matched nodes, re-match, and refit.

A residual over max_rms_ft, or fewer than min_matches matched circles, marks the
sheet georef_failed. Review can then supply four or more clicked circles with
their CNN nodes (review.json "manual_points"), which seed the same refinement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np
from scipy.spatial import cKDTree

from .cnn import Network, load_network
from .imaging import find_circles, load_ink
from .mirror import sheet_polygon
from .work import Work, read_json

NOMINAL_FT_PER_PX = 0.25
SCALES = (0.25, 0.125, 0.5, 0.2, 1 / 3)
MAX_RMS_FT = 6.0  # real sheets fit CNN to about 3.7 ft rms (011, 090); a wrong fit is tens of feet off
MIN_MATCHES = 15
SEARCH_FT = 450.0  # how far a seeded circle may be from its node
VOTE_TOL_FT = 12.0
MATCH_TOL_FT = 10.0


@dataclass
class Fit:
    affine: np.ndarray  # 2x3, pixel -> feet
    pairs: list[tuple[int, int, float]]  # (circle index, node cnn, residual ft)
    rms: float
    label: str


def apply(affine: np.ndarray, pts: np.ndarray) -> np.ndarray:
    pts = np.asarray(pts, dtype=float).reshape(-1, 2)
    return pts @ affine[:, :2].T + affine[:, 2]


def invert(affine: np.ndarray) -> np.ndarray:
    return cv2.invertAffineTransform(affine)


def polygon_tilt(poly: list[tuple[float, float]]) -> float:
    """Angle of the polygon's longest edge, folded into (-45, 45] degrees."""
    best = (0.0, 0.0)
    for a, b in zip(poly, poly[1:]):
        length = math.dist(a, b)
        if length > best[0]:
            best = (length, math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])))
    return ((best[1] + 45) % 90) - 45


def similarity(theta_deg: float, scale: float, px_center, map_center) -> np.ndarray:
    """Pixel -> map: rotate by theta after flipping y (pixel y points down)."""
    t = math.radians(theta_deg)
    c, s = math.cos(t), math.sin(t)
    m = np.array([[c * scale, s * scale], [s * scale, -c * scale]])
    offset = np.asarray(map_center) - m @ np.asarray(px_center)
    return np.hstack([m, offset.reshape(2, 1)])


def match(affine: np.ndarray, circles_px: np.ndarray, node_xy: np.ndarray, node_ids: list[int], tol: float):
    """Unique nearest-node matches within tol. Returns [(circle i, node cnn, residual)]."""
    if len(circles_px) == 0 or len(node_xy) == 0:
        return []
    mapped = apply(affine, circles_px)
    tree = cKDTree(node_xy)
    dist, idx = tree.query(mapped, distance_upper_bound=tol)
    best: dict[int, tuple[int, float]] = {}
    for i, (d, j) in enumerate(zip(dist, idx)):
        if math.isfinite(d) and (j not in best or d < best[j][1]):
            best[j] = (i, float(d))
    return sorted((i, node_ids[j], d) for j, (i, d) in best.items())


def vote_offset(affine, circles_px, node_xy) -> tuple[np.ndarray, int]:
    """Most common circle->node offset (feet) and its support."""
    mapped = apply(affine, circles_px)
    tree = cKDTree(node_xy)
    votes = []
    for p, near in zip(mapped, tree.query_ball_point(mapped, SEARCH_FT)):
        votes.extend(node_xy[j] - p for j in near)
    if not votes:
        return np.zeros(2), 0
    votes = np.array(votes)
    vt = cKDTree(votes)
    counts = np.array([len(c) for c in vt.query_ball_point(votes, VOTE_TOL_FT)])
    k = int(counts.argmax())
    support = vt.query_ball_point(votes[k], VOTE_TOL_FT)
    return votes[support].mean(axis=0), int(counts[k])


def refine(affine, circles_px, node_xy, node_ids, label: str) -> Fit | None:
    for tol in (40.0, 20.0, MATCH_TOL_FT, MATCH_TOL_FT):
        pairs = match(affine, circles_px, node_xy, node_ids, tol)
        if len(pairs) < 3:
            return None
        src = np.array([circles_px[i] for i, _, _ in pairs], dtype=np.float64)
        id_to_xy = dict(zip(node_ids, node_xy))
        dst = np.array([id_to_xy[n] for _, n, _ in pairs], dtype=np.float64)
        fitted, inliers = cv2.estimateAffine2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=5.0)
        if fitted is None:
            return None
        affine = fitted
    pairs = match(affine, circles_px, node_xy, node_ids, MATCH_TOL_FT)
    if not pairs:
        return None
    rms = math.sqrt(sum(d * d for _, _, d in pairs) / len(pairs))
    return Fit(affine, pairs, rms, label)


def search(circles_px, node_xy, node_ids, frame, poly) -> tuple[Fit | None, list[dict]]:
    px_center = ((frame[0] + frame[2]) / 2, (frame[1] + frame[3]) / 2)
    map_center = np.mean(np.array(poly[:-1] if poly[0] == poly[-1] else poly), axis=0)
    tilt = polygon_tilt(poly)
    tried = []
    best: Fit | None = None
    for k in range(4):
        for scale in SCALES:
            for base_tilt in sorted({round(tilt, 3), 0.0}):
                theta = base_tilt + 90 * k
                seed = similarity(theta, scale, px_center, map_center)
                offset, support = vote_offset(seed, circles_px, node_xy)
                seed[:, 2] += offset
                label = f"rot {90 * k} scale {scale:.3f} tilt {base_tilt:.2f}"
                fit = refine(seed, circles_px, node_xy, node_ids, label) if support >= 3 else None
                tried.append(
                    {"label": label, "votes": support, "matches": len(fit.pairs) if fit else 0,
                     "rms_ft": round(fit.rms, 2) if fit else None}
                )
                if fit and (best is None or (len(fit.pairs), -fit.rms) > (len(best.pairs), -best.rms)):
                    best = fit
    return best, tried


def from_manual(points: list[dict], circles_px, node_xy, node_ids, network: Network) -> Fit | None:
    """Fit from reviewer-clicked circles: [{"px": [x, y], "cnn": node}, ...]."""
    usable = [p for p in points if int(p["cnn"]) in network.nodes]
    if len(usable) < 3:
        return None
    src = np.array([p["px"] for p in usable], dtype=np.float64)
    dst = np.array([[network.nodes[int(p["cnn"])].x, network.nodes[int(p["cnn"])].y] for p in usable])
    affine, _ = cv2.estimateAffine2D(src, dst, method=cv2.LMEDS)
    if affine is None:
        return None
    return refine(affine, circles_px, node_xy, node_ids, "manual") or Fit(affine, [], math.inf, "manual")


def run(work: Work, sheet: str, *, max_rms_ft: float = MAX_RMS_FT, min_matches: int = MIN_MATCHES) -> str:
    prep = work.read_step(sheet, "prep")
    ink = load_ink(work.sheet_dir(sheet) / "clean.tif")
    circles = find_circles(ink)
    network = load_network(work.cnn_dir / "streets.geojson")
    poly = sheet_polygon(work, sheet)
    nodes = [n for n in network.nodes_in(poly, buffer_ft=600) if n.is_intersection]
    node_ids = [n.cnn for n in nodes]
    node_xy = np.array([[n.x, n.y] for n in nodes]) if nodes else np.zeros((0, 2))
    circles_px = np.array([[c.x, c.y] for c in circles]) if circles else np.zeros((0, 2))

    review_path = work.sheet_dir(sheet) / "review.json"
    manual = read_json(review_path).get("manual_points") if review_path.exists() else None
    tried: list[dict] = []
    if manual:
        fit = from_manual(manual, circles_px, node_xy, node_ids, network)
    else:
        fit, tried = search(circles_px, node_xy, node_ids, prep["frame"], poly)

    ok = fit is not None and fit.rms <= max_rms_ft and len(fit.pairs) >= min_matches
    if manual and fit is not None and fit.rms <= max_rms_ft:
        ok = True  # the reviewer vouched for the points; the match count gate is waived
    matched = {i: (n, d) for i, n, d in (fit.pairs if fit else [])}
    data = {
        "status": "ok" if ok else "georef_failed",
        "reason": None if ok else _reason(fit, max_rms_ft, min_matches, len(circles), len(nodes)),
        "affine": fit.affine.tolist() if fit else None,
        "inverse": invert(fit.affine).tolist() if fit else None,
        "fit": fit.label if fit else None,
        "rms_ft": round(fit.rms, 3) if fit and math.isfinite(fit.rms) else None,
        "matches": len(fit.pairs) if fit else 0,
        "ft_per_px": round(_scale(fit.affine), 5) if fit else None,
        "rotation_deg": round(_rotation(fit.affine), 3) if fit else None,
        "circles": [
            {**c.as_dict(), "node": matched.get(i, (None, None))[0],
             "residual_ft": round(matched[i][1], 3) if i in matched else None}
            for i, c in enumerate(circles)
        ],
        "candidate_nodes": len(nodes),
        "tried": tried,
        "manual": bool(manual),
    }
    work.write_step(sheet, "georef", data)
    if ok:
        return f"ok: {data['matches']} matches, rms {data['rms_ft']} ft ({data['fit']})"
    return f"georef_failed: {data['reason']}"


def _reason(fit, max_rms, min_matches, n_circles, n_nodes) -> str:
    if n_nodes == 0:
        return "no CNN intersections inside the sheet polygon"
    if n_circles < 3:
        return f"only {n_circles} circles detected"
    if fit is None:
        return "no transform matched at least 3 circles to CNN nodes"
    parts = []
    if fit.rms > max_rms:
        parts.append(f"residual {fit.rms:.2f} ft > {max_rms} ft")
    if len(fit.pairs) < min_matches:
        parts.append(f"{len(fit.pairs)} matches < {min_matches}")
    return "; ".join(parts) or "unknown"


def _scale(affine: np.ndarray) -> float:
    return math.sqrt(abs(np.linalg.det(affine[:, :2])))


def _rotation(affine: np.ndarray) -> float:
    return math.degrees(math.atan2(affine[1, 0], affine[0, 0]))
