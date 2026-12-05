"""attach: turn readings into values tied to the street network.

  circle at a node              -> that node's elevation
  circle on a street, no node   -> a grade break (crest, sag) at its station
  box near a node               -> that node's elevation when it has no circle (alley mouths)
  box on a street               -> a break elevation, snapped to the nearest tick
  text "4.85%"                  -> a printed grade at its station
  text "68.75'" across a street -> that street's right-of-way width (sidewalk widths are set aside)
  text "300'" along a street    -> a printed break station
  text "See Q-16-60"            -> a pointer to another drawing for that block
"""

from __future__ import annotations

from .read import results_by_id
from .work import Work

BREAK_OFFSET_FT = 30.0
TICK_SNAP_FT = 80.0
STATION_SNAP_FT = 160.0


def classify_feet(value: float, rotation: int | None, offset_ft: float | None) -> str:
    """Right-of-way width, sidewalk width, or a station along the street."""
    across = rotation in (90, 270)
    if not across:
        return "station"
    off = abs(offset_ft or 0.0)
    if value >= 30 or off <= 0.3 * value:
        return "width"
    return "sidewalk"


def run(work: Work, sheet: str) -> str:
    detect = work.read_step(sheet, "detect")
    readings = results_by_id(work, sheet)
    ticks_by_seg: dict[int, list[float]] = {}
    for t in detect["ticks"]:
        ticks_by_seg.setdefault(t["segment"], []).append(t["station_ft"])

    nodes: dict[str, dict] = {}
    out = {k: [] for k in ("grades", "sees", "widths", "sidewalks", "breaks", "stations", "unread", "unattached")}

    def node_value(node: int, cand: dict, r: dict, source: str) -> None:
        entry = {"value": r["value"], "cand": cand["id"], "source": source, "conf": r["confidence"],
                 "agree": r.get("agree")}
        key = str(node)
        if key not in nodes:
            nodes[key] = {**entry, "alternatives": []}
        elif source == "circle" and nodes[key]["source"] != "circle":
            nodes[key] = {**entry, "alternatives": [nodes[key]] + nodes[key]["alternatives"]}
        else:
            nodes[key]["alternatives"].append(entry)

    for cand in detect["candidates"]:
        r = readings.get(cand["id"], {"label": "none", "value": None, "confidence": 0.0})
        kind, seg, station, offset = cand["kind"], cand.get("segment"), cand.get("station_ft"), cand.get("offset_ft")
        base = {"cand": cand["id"], "segment": seg, "station_ft": station, "conf": r["confidence"],
                "agree": r.get("agree")}
        if kind == "circle":
            if cand.get("node") is not None:
                if r["label"] == "elevation":
                    node_value(cand["node"], cand, r, "circle")
                else:
                    out["unread"].append({**base, "node": cand["node"]})
                continue
            if seg is not None and abs(offset or 0) <= BREAK_OFFSET_FT:
                # A crest or break circle sits on the break itself, so its centre is the station.
                out["breaks"].append({**base, "value": r["value"] if r["label"] == "elevation" else None,
                                      "tick_station": None, "source": "circle"})
            else:
                out["unattached"].append({**base, "kind": kind, "value": r["value"]})
        elif kind == "box":
            if r["label"] != "elevation":
                out["unattached"].append({**base, "kind": kind, "value": None})
                continue
            if cand.get("near_node") is not None:
                node_value(cand["near_node"], cand, r, "box")
            elif seg is not None:
                out["breaks"].append({**base, "value": r["value"], "tick_station": None, "source": "box"})
            else:
                out["unattached"].append({**base, "kind": kind, "value": r["value"]})
        elif kind == "text":
            label = r["label"]
            if label == "grade":
                out["grades"].append({**base, "value": r["value"]})
            elif label == "see":
                out["sees"].append({**base, "text": r["value"]})
            elif label == "feet":
                cls = classify_feet(r["value"], r.get("rotation"), offset)
                target = {"width": "widths", "sidewalk": "sidewalks", "station": "stations"}[cls]
                out[target].append({**base, "value": r["value"], "offset_ft": offset})

    _assign_ticks(out["breaks"], ticks_by_seg)

    # Printed station dimensions go with the nearest break on the same street.
    for st in out["stations"]:
        best = None
        for br in out["breaks"]:
            if br["segment"] == st["segment"] and br["station_ft"] is not None and st["station_ft"] is not None:
                d = abs(br["station_ft"] - st["station_ft"])
                if d <= STATION_SNAP_FT and (best is None or d < best[0]):
                    best = (d, br)
        if best:
            best[1]["printed_station"] = st["value"]
            best[1]["printed_station_cand"] = st["cand"]

    work.write_step(sheet, "attach", {"nodes": nodes, **out})
    return (f"{len(nodes)} node elevations, {len(out['grades'])} grades, {len(out['widths'])} widths, "
            f"{len(out['breaks'])} breaks, {len(out['unread'])} unread circles")


def _assign_ticks(breaks: list[dict], ticks_by_seg: dict[int, list[float]]) -> None:
    """Snap boxed break elevations to break ticks, one box per tick, closest pairs first.

    A tick marks one break. Letting every box take its nearest tick put several boxes
    (some of them distance labels) on one tick, giving a block several breaks at one
    station. A box left without a tick keeps its own measured station.
    """
    pairs = []
    for i, br in enumerate(breaks):
        if br["source"] != "box" or br["station_ft"] is None:
            continue
        for t in ticks_by_seg.get(br["segment"], []):
            d = abs(t - br["station_ft"])
            if d <= TICK_SNAP_FT:
                pairs.append((d, i, t))
    used_breaks, used_ticks = set(), set()
    for d, i, t in sorted(pairs):
        key = (breaks[i]["segment"], t)
        if i in used_breaks or key in used_ticks:
            continue
        breaks[i]["tick_station"] = t
        used_breaks.add(i)
        used_ticks.add(key)

