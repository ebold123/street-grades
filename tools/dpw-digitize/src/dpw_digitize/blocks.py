"""Blocks: chains of CNN segments along one street between two elevation nodes.

The city's grade is measured between property lines: each intersection is level at
its printed elevation, and a block's graded length is its centreline length minus
half the right-of-way width of the cross street at each end (corrected for skew).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .cnn import Network


@dataclass
class Chain:
    name: str
    start: int
    end: int
    parts: list[tuple[int, bool]]  # (segment cnn, runs from its from-node)
    seg_offsets: list[float]  # chain station where each part starts
    seg_lengths: list[float]
    coords: list[tuple[float, float]] = field(default_factory=list)

    @property
    def key(self) -> str:
        return "-".join(str(c) for c in sorted(p[0] for p in self.parts))

    @property
    def length(self) -> float:
        return self.seg_offsets[-1] + self.seg_lengths[-1]

    def chain_station(self, segment: int, seg_station: float) -> float | None:
        for (cnn, forward), offset, length in zip(self.parts, self.seg_offsets, self.seg_lengths):
            if cnn == segment:
                return offset + (seg_station if forward else length - seg_station)
        return None

    def segment_station(self, chain_station: float) -> tuple[int, float]:
        for (cnn, forward), offset, length in zip(self.parts, self.seg_offsets, self.seg_lengths):
            if chain_station <= offset + length + 1e-6:
                local = chain_station - offset
                return cnn, (local if forward else length - local)
        cnn, forward = self.parts[-1]
        return cnn, (self.seg_lengths[-1] if forward else 0.0)


def build_chains(network: Network, segment_ids: set[int], elevation_nodes: set[int]) -> list[Chain]:
    chains: dict[str, Chain] = {}
    for start in sorted(elevation_nodes):
        node = network.nodes.get(start)
        if node is None:
            continue
        for first in node.segments:
            if first not in segment_ids:
                continue
            chain = _walk(network, segment_ids, elevation_nodes, start, first)
            if chain and chain.key not in chains:
                chains[chain.key] = chain
    return list(chains.values())


def _walk(network, segment_ids, elevation_nodes, start, first) -> Chain | None:
    name = network.segments[first].name
    parts, offsets, lengths, coords = [], [], [], []
    used = set()
    node, seg_id, run = start, first, 0.0
    while True:
        seg = network.segments[seg_id]
        forward = seg.from_node == node
        pts = seg.coords if forward else list(reversed(seg.coords))
        parts.append((seg_id, forward))
        offsets.append(run)
        lengths.append(seg.length_ft)
        coords.extend(pts if not coords else pts[1:])
        run += seg.length_ft
        used.add(seg_id)
        node = seg.to_node if forward else seg.from_node
        if node in elevation_nodes:
            break
        nxt = [s for s in network.nodes[node].segments
               if s in segment_ids and s not in used and network.segments[s].name == name]
        if len(nxt) != 1:
            return None  # a dead end or a junction without a printed elevation
        seg_id = nxt[0]
    if node == start:
        return None
    return Chain(name, start, node, parts, offsets, lengths, coords)


def along_street(network: Network, node_id: int, first: int, limit_ft: float):
    """Walk outward from node_id along one street, starting with segment first.

    Yields (segment cnn, distance from node_id to the segment's start along the walk,
    True if the walk enters at the segment's from-node). Stops at limit_ft, at a
    junction where the street forks, or where the name changes.
    """
    name = network.segments[first].name
    node, seg_id, dist, used = node_id, first, 0.0, set()
    while seg_id is not None and dist <= limit_ft:
        seg = network.segments[seg_id]
        forward = seg.from_node == node
        yield seg_id, dist, forward
        used.add(seg_id)
        dist += seg.length_ft
        node = seg.to_node if forward else seg.from_node
        nxt = [s for s in network.nodes[node].segments if s not in used and network.segments[s].name == name]
        seg_id = nxt[0] if len(nxt) == 1 else None


def cross_angle(network: Network, chain: Chain, at_start: bool, cross_segment: int) -> float:
    """Angle in degrees between the chain and a cross street at one end (90 = square)."""
    node_id = chain.start if at_start else chain.end
    node = network.nodes[node_id]
    a = chain.coords[1] if at_start else chain.coords[-2]
    cross = network.segments[cross_segment]
    b = cross.coords[1] if cross.from_node == node_id else cross.coords[-2]
    v1 = (a[0] - node.x, a[1] - node.y)
    v2 = (b[0] - node.x, b[1] - node.y)
    dot = v1[0] * v2[0] + v1[1] * v2[1]
    norm = math.hypot(*v1) * math.hypot(*v2) or 1.0
    angle = math.degrees(math.acos(max(-1.0, min(1.0, dot / norm))))
    return angle if angle <= 90 else 180 - angle


def setback(width: float, angle_deg: float) -> float:
    """Distance along the street from the node to the cross street's property line."""
    s = math.sin(math.radians(max(angle_deg, 20.0)))
    return width / 2 / s


@dataclass
class Profile:
    graded_length: float  # property line to property line, ft
    setback_start: float
    setback_end: float
    points: list[tuple[float, float]]  # (station from the start property line, elevation ft)

    def spans(self) -> list[tuple[float, float, float, float]]:
        """(s0, s1, z0, z1) for each graded span."""
        return [(a[0], b[0], a[1], b[1]) for a, b in zip(self.points, self.points[1:])]


def make_profile(z_start, z_end, breaks, setback_start, setback_end, centreline_length) -> Profile:
    """breaks: [(chain station along the centreline, elevation)]."""
    graded = centreline_length - setback_start - setback_end
    pts = [(0.0, z_start)]
    for station, z in sorted(breaks):
        s = station - setback_start
        if 0 < s < graded:
            pts.append((s, z))
    pts.append((graded, z_end))
    return Profile(graded, setback_start, setback_end, pts)


def span_index(profile: Profile, station_pl: float) -> int:
    for i, (s0, s1, _, _) in enumerate(profile.spans()):
        if station_pl <= s1:
            return i
    return len(profile.points) - 2
