"""The city's street network (CNN): load the DataSF snapshot and derive intersections.

Segments come from DataSF "Streets - Active and Retired" as GeoJSON in lon/lat.
Coordinates are projected to CA State Plane zone III in US feet (EPSG:2227), the
same system as the keymap index, so sheet transforms are in feet.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .work import read_json

# DataSF field names vary between exports; accept the known spellings.
CNN_KEYS = ("cnn", "CNN")
FROM_KEYS = ("f_node_cnn", "from_cnn", "F_Node_CNN", "f_node")
TO_KEYS = ("t_node_cnn", "to_cnn", "T_NODE_CNN", "t_node")
NAME_KEYS = ("streetname", "street_name", "STREETNAME")
STREET_KEYS = ("street", "st_name", "ST_NAME")
TYPE_KEYS = ("st_type", "ST_TYPE")
ACTIVE_KEYS = ("active", "ACTIVE")


@dataclass
class Segment:
    cnn: int
    name: str
    from_node: int
    to_node: int
    coords: list[tuple[float, float]]  # EPSG:2227 feet
    lonlat: list[tuple[float, float]]

    @property
    def length_ft(self) -> float:
        return polyline_length(self.coords)


@dataclass
class Node:
    cnn: int
    x: float
    y: float
    segments: list[int] = field(default_factory=list)
    names: set[str] = field(default_factory=set)

    @property
    def is_intersection(self) -> bool:
        return len(self.names) >= 2 or len(self.segments) >= 3


@dataclass
class Network:
    segments: dict[int, Segment]
    nodes: dict[int, Node]

    def nodes_in(self, polygon_xy: list[tuple[float, float]], buffer_ft: float = 0.0) -> list[Node]:
        from shapely.geometry import Point, Polygon

        poly = Polygon(polygon_xy).buffer(buffer_ft)
        return [n for n in self.nodes.values() if poly.contains(Point(n.x, n.y))]

    def segments_in(self, polygon_xy: list[tuple[float, float]], buffer_ft: float = 0.0) -> list[Segment]:
        from shapely.geometry import LineString, Polygon

        poly = Polygon(polygon_xy).buffer(buffer_ft)
        return [s for s in self.segments.values() if poly.intersects(LineString(s.coords))]


def _first(props: dict, keys: tuple[str, ...]):
    for key in keys:
        if key in props and props[key] not in (None, ""):
            return props[key]
    return None


def _is_active(props: dict) -> bool:
    value = _first(props, ACTIVE_KEYS)
    if value is None:
        return True
    return str(value).strip().lower() in ("true", "1", "yes", "y", "t")


def segment_name(props: dict) -> str:
    name = _first(props, NAME_KEYS)
    if name:
        return str(name).strip().upper()
    street = _first(props, STREET_KEYS) or ""
    st_type = _first(props, TYPE_KEYS) or ""
    return f"{street} {st_type}".strip().upper()


def check_fields(geojson: dict) -> list[str]:
    """Return a list of problems with a CNN GeoJSON (empty if usable)."""
    feats = geojson.get("features") or []
    if not feats:
        return ["no features"]
    props = feats[0].get("properties") or {}
    problems = []
    for label, keys in (("cnn", CNN_KEYS), ("from node", FROM_KEYS), ("to node", TO_KEYS)):
        if _first(props, keys) is None:
            problems.append(f"missing {label} field (tried {', '.join(keys)})")
    if not segment_name(props):
        problems.append("missing street name field")
    if problems:
        problems.append(f"fields present: {', '.join(sorted(props))}")
    return problems


@lru_cache(maxsize=1)
def _to_2227():
    from pyproj import Transformer

    return Transformer.from_crs("EPSG:4326", "EPSG:2227", always_xy=True)


def project(lonlat: list[tuple[float, float]]) -> list[tuple[float, float]]:
    t = _to_2227()
    xs, ys = t.transform([p[0] for p in lonlat], [p[1] for p in lonlat])
    return list(zip(xs, ys))


def load_network(path: Path) -> Network:
    return network_from_geojson(read_json(path))


def network_from_geojson(geojson: dict) -> Network:
    problems = check_fields(geojson)
    if problems:
        raise ValueError("CNN snapshot is not usable: " + "; ".join(problems))
    segments: dict[int, Segment] = {}
    for feat in geojson["features"]:
        props = feat.get("properties") or {}
        geom = feat.get("geometry") or {}
        if not _is_active(props) or geom.get("type") not in ("LineString", "MultiLineString"):
            continue
        lines = geom["coordinates"] if geom["type"] == "MultiLineString" else [geom["coordinates"]]
        lonlat = [tuple(p[:2]) for line in lines for p in line]
        if len(lonlat) < 2:
            continue
        cnn = int(float(_first(props, CNN_KEYS)))
        segments[cnn] = Segment(
            cnn=cnn,
            name=segment_name(props),
            from_node=int(float(_first(props, FROM_KEYS))),
            to_node=int(float(_first(props, TO_KEYS))),
            coords=project(lonlat),
            lonlat=lonlat,
        )
    # A line may be drawn from its to-node to its from-node. A node's position is the
    # endpoint its segments share; then each line is turned to start at its from-node.
    ends: dict[int, list[tuple[float, float]]] = {}
    for seg in segments.values():
        for node_id in (seg.from_node, seg.to_node):
            ends.setdefault(node_id, []).extend([seg.coords[0], seg.coords[-1]])
    # Only a node shared by two or more segments has a position we can vote on.
    position = {n: _shared_point(pts) for n, pts in ends.items() if len(pts) >= 4}
    for seg in segments.values():
        if seg.from_node == seg.to_node:
            continue
        start_err = flip_err = 0.0
        for node_id, at_start in ((seg.from_node, True), (seg.to_node, False)):
            if node_id in position:
                own, other = (seg.coords[0], seg.coords[-1]) if at_start else (seg.coords[-1], seg.coords[0])
                start_err += math.dist(own, position[node_id])
                flip_err += math.dist(other, position[node_id])
        if flip_err < start_err:
            seg.coords.reverse()
            seg.lonlat.reverse()
    nodes: dict[int, Node] = {}
    for seg in segments.values():
        for node_id, end in ((seg.from_node, seg.coords[0]), (seg.to_node, seg.coords[-1])):
            xy = position.get(node_id, end)
            node = nodes.setdefault(node_id, Node(node_id, xy[0], xy[1]))
            node.segments.append(seg.cnn)
            node.names.add(seg.name)
    return Network(segments, nodes)


def _shared_point(points: list[tuple[float, float]], tol: float = 1.0) -> tuple[float, float]:
    """The point that occurs most often among a node's segment endpoints."""
    best, best_count = points[0], 0
    for p in points:
        count = sum(1 for q in points if math.dist(p, q) <= tol)
        if count > best_count:
            best, best_count = p, count
    return best


def polyline_length(coords: list[tuple[float, float]]) -> float:
    return sum(math.dist(a, b) for a, b in zip(coords, coords[1:]))


def locate_on_polyline(coords: list[tuple[float, float]], xy: tuple[float, float]) -> tuple[float, float]:
    """Return (station along the line from its start, perpendicular distance) for xy."""
    best = (0.0, math.inf)
    run = 0.0
    for a, b in zip(coords, coords[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        seg_len = math.hypot(dx, dy)
        if seg_len == 0:
            continue
        t = max(0.0, min(1.0, ((xy[0] - a[0]) * dx + (xy[1] - a[1]) * dy) / seg_len**2))
        px, py = a[0] + t * dx, a[1] + t * dy
        dist = math.hypot(xy[0] - px, xy[1] - py)
        if dist < best[1]:
            best = (run + t * seg_len, dist)
        run += seg_len
    return best
