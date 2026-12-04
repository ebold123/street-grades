"""overrides.yaml: hand corrections, keyed by sheet and CNN, applied on every run.

The file is committed (tools/dpw-digitize/overrides.yaml), so every correction is
visible in a pull request. Keys are street-network IDs, not candidate IDs, so an
override keeps working when the detector's numbering changes. Each entry needs a
reason. Shapes:

    "011":
      - node: 23450000          # intersection CNN
        elev_ft: 233
        reason: circled 233 reads as 283
      - segment: 9542000        # street segment CNN
        grade_pct: 31.52
        near_station_ft: 150    # only when the segment has several printed grades
        reason: decimal point lost
      - segment: 9542000
        width_ft: 68.75
        reason: width label overlaps a lot line
      - segment: 9542000
        break_elev_ft: 270
        near_station_ft: 206
        reason: crest circle smudged
      - node: 23450000
        drop: true              # the value on the sheet is not usable; leave it out
        reason: drawn over by a later revision
      - control_points:         # georeferencing, when the automatic fit fails
          - {px: [1520, 2210], cnn: 23450000}
          - {px: [6010, 2190], cnn: 23451000}
          - {px: [1540, 6630], cnn: 23460000}
          - {px: [5990, 6650], cnn: 23461000}
        reason: few circles on this hillside sheet

An override that matches nothing in a run is reported as unused and fails the run,
so stale overrides are caught when the code changes.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .work import sheet_slug

STATION_MATCH_FT = 40.0
VALUE_KEYS = {"elev_ft": "node", "grade_pct": "grade", "width_ft": "width", "break_elev_ft": "break"}


def default_path() -> Path:
    env = os.environ.get("DPW_OVERRIDES")
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parents[2] / "overrides.yaml"


@dataclass
class Override:
    sheet: str
    index: int
    kind: str  # node, grade, width, break, drop, control_points
    reason: str
    node: int | None = None
    segment: int | None = None
    value: float | None = None
    near_station_ft: float | None = None
    control_points: list[dict] = field(default_factory=list)

    @property
    def label(self) -> str:
        where = f"node {self.node}" if self.node is not None else f"segment {self.segment}" if self.segment else ""
        return f"{self.sheet} #{self.index + 1} {self.kind} {where}".strip()

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [])}


class OverrideError(ValueError):
    pass


def parse(data: dict | None) -> list[Override]:
    out: list[Override] = []
    for sheet, entries in (data or {}).items():
        slug = sheet_slug(str(sheet))
        for i, e in enumerate(entries or []):
            if not isinstance(e, dict):
                raise OverrideError(f"sheet {slug} entry {i + 1}: expected a mapping")
            reason = str(e.get("reason") or "").strip()
            if not reason:
                raise OverrideError(f"sheet {slug} entry {i + 1}: every override needs a reason")
            node = int(e["node"]) if e.get("node") is not None else None
            segment = int(e["segment"]) if e.get("segment") is not None else None
            near = float(e["near_station_ft"]) if e.get("near_station_ft") is not None else None
            if "control_points" in e:
                pts = e["control_points"] or []
                if len(pts) < 3 or not all("px" in p and "cnn" in p for p in pts):
                    raise OverrideError(f"sheet {slug} entry {i + 1}: control_points needs 3+ {{px, cnn}} items")
                out.append(Override(slug, i, "control_points", reason, control_points=pts))
                continue
            if e.get("drop"):
                if node is None and segment is None:
                    raise OverrideError(f"sheet {slug} entry {i + 1}: drop needs a node or a segment")
                out.append(Override(slug, i, "drop", reason, node=node, segment=segment, near_station_ft=near))
                continue
            keys = [k for k in VALUE_KEYS if k in e]
            if len(keys) != 1:
                raise OverrideError(f"sheet {slug} entry {i + 1}: give exactly one of {', '.join(VALUE_KEYS)}")
            kind = VALUE_KEYS[keys[0]]
            if kind == "node" and node is None:
                raise OverrideError(f"sheet {slug} entry {i + 1}: elev_ft needs a node")
            if kind != "node" and segment is None:
                raise OverrideError(f"sheet {slug} entry {i + 1}: {keys[0]} needs a segment")
            out.append(Override(slug, i, kind, reason, node=node, segment=segment,
                                value=float(e[keys[0]]), near_station_ft=near))
    return out


def load(path: Path | None = None) -> list[Override]:
    path = path or default_path()
    if not path.exists():
        return []
    return parse(yaml.safe_load(path.read_text()))


def file_sha256(path: Path | None = None) -> str | None:
    path = path or default_path()
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def for_sheet(overrides: list[Override], sheet: str) -> list[Override]:
    slug = sheet_slug(sheet)
    return [o for o in overrides if o.sheet == slug]


def control_points(overrides: list[Override], sheet: str) -> list[dict] | None:
    for o in for_sheet(overrides, sheet):
        if o.kind == "control_points":
            return o.control_points
    return None


def matches(o: Override, item: dict) -> bool:
    """Does override o apply to this check item?"""
    kind = item.get("kind")
    if o.kind in ("node", "drop") and o.node is not None:
        return kind == "node" and item.get("node") == o.node
    if o.kind == "drop" and o.segment is not None:
        if kind not in ("grade", "width", "break") or item.get("segment") != o.segment:
            return False
    elif o.kind in ("grade", "width", "break"):
        if kind != o.kind or item.get("segment") != o.segment:
            return False
    else:
        return False
    if o.near_station_ft is not None:
        st = item.get("station_ft")
        return st is not None and abs(float(st) - o.near_station_ft) <= STATION_MATCH_FT
    return True
