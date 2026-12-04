"""check: test every value and turn it into a review item (pass, flag or missing).

Checks:
  - printed grade vs elevation change / property-line length, within GRADE_TOL points
  - the length a printed grade implies vs the length from printed widths, within LENGTH_TOL ft
  - the same node read alike on neighbouring sheets
  - node elevations within DEM_TOL_FT of the terrain model after the sheet's median offset
  - plausible elevations, grades and widths; printed break stations vs measured ones
Reviewer decisions (review.json) are applied first, so a correction re-checks its
neighbouring blocks.
"""

from __future__ import annotations

import math
import statistics

from .blocks import along_street, build_chains, cross_angle, make_profile, setback, span_index
from .cnn import Network, load_network
from .work import Work, read_json

GRADE_TOL = 0.02
LENGTH_TOL = 1.0
DEM_TOL_FT = 10.0
STATION_TOL_FT = 5.0
MEASURED_ERR_FT = 1.0
NODE_AGREE_FT = 0.05
SKEW_DEG = 10.0
WIDTH_REACH_FT = 1500.0  # how far along a cross street to look for its printed width


def load_review(work: Work, sheet: str) -> dict:
    path = work.sheet_dir(sheet) / "review.json"
    return read_json(path) if path.exists() else {}


def decided_value(decision: dict | None, read_value):
    """Value after review: accepted reading, typed correction, or None when marked missing."""
    if not decision:
        return read_value
    if decision["action"] == "correct":
        return decision.get("value")
    if decision["action"] == "missing":
        return None
    return read_value


def resolved_values(work: Work, sheet: str) -> dict:
    """Node elevations and widths a sheet contributes, after its own review."""
    if not work.has_step(sheet, "attach"):
        return {"nodes": {}, "widths": []}
    attach = work.read_step(sheet, "attach")
    decisions = load_review(work, sheet).get("decisions", {})
    nodes = {}
    for node, entry in attach["nodes"].items():
        value = decided_value(decisions.get(entry["cand"]), entry["value"])
        if value is not None:
            nodes[int(node)] = float(value)
    for entry in attach["unread"]:
        value = decided_value(decisions.get(entry["cand"]), None)
        if value is not None:
            nodes[int(entry["node"])] = float(value)
    widths = []
    for entry in attach["widths"]:
        value = decided_value(decisions.get(entry["cand"]), entry["value"])
        if value is not None:
            widths.append({**entry, "value": float(value), "sheet": sheet})
    return {"nodes": nodes, "widths": widths}


def compute(work: Work, sheet: str, *, network: Network | None = None, terrain=None) -> dict:
    detect = work.read_step(sheet, "detect")
    attach = work.read_step(sheet, "attach")
    review = load_review(work, sheet)
    decisions = review.get("decisions", {})
    network = network or load_network(work.cnn_dir / "streets.geojson")
    cands = {c["id"]: c for c in detect["candidates"]}
    items: dict[str, dict] = {}

    def item(iid, kind, value, read_value, cand=None, **extra):
        c = cands.get(cand) if cand else None
        items[iid] = {
            "id": iid, "kind": kind, "value": value, "read_value": read_value,
            "cand": cand, "crop": c["crop"] if c else None, "px_box": c["px_box"] if c else None,
            "confidence": extra.pop("confidence", None), "agree": extra.pop("agree", None),
            "decision": decisions.get(iid), "reasons": [], **extra,
        }
        return items[iid]

    def flag(iid, reason, severity):
        if iid in items:
            items[iid]["reasons"].append({"text": reason, "severity": round(severity, 2)})

    # --- items from attach, with decisions applied -----------------------
    node_item: dict[int, str] = {}
    for node, e in attach["nodes"].items():
        it = item(e["cand"], "node", decided_value(decisions.get(e["cand"]), e["value"]), e["value"],
                  e["cand"], node=int(node), source=e["source"], confidence=e["conf"], agree=e["agree"],
                  alternatives=e["alternatives"])
        node_item[int(node)] = it["id"]
    for e in attach["unread"]:
        it = item(e["cand"], "node", decided_value(decisions.get(e["cand"]), None), None, e["cand"],
                  node=int(e["node"]), source="circle", confidence=0.0)
        node_item.setdefault(int(e["node"]), it["id"])
    for e in attach["grades"]:
        item(e["cand"], "grade", decided_value(decisions.get(e["cand"]), e["value"]), e["value"], e["cand"],
             segment=e["segment"], station_ft=e["station_ft"], confidence=e["conf"], agree=e["agree"])
    for e in attach["widths"]:
        item(e["cand"], "width", decided_value(decisions.get(e["cand"]), e["value"]), e["value"], e["cand"],
             segment=e["segment"], station_ft=e["station_ft"], confidence=e["conf"], agree=e["agree"])
    for e in attach["breaks"]:
        station = e["tick_station"] if e.get("tick_station") is not None else e["station_ft"]
        item(e["cand"], "break", decided_value(decisions.get(e["cand"]), e["value"]), e["value"], e["cand"],
             segment=e["segment"], station_ft=station, printed_station=e.get("printed_station"),
             confidence=e["conf"], agree=e["agree"], source=e["source"])
    title = item("title", "title", (decisions.get("title") or {}).get("value"), None)
    title["hint"] = "Type the latest revision date from the title block"

    # --- elevations and widths, including neighbouring sheets -------------
    elevations = {it["node"]: float(it["value"]) for it in items.values()
                  if it["kind"] == "node" and it["value"] is not None}
    external: dict[int, dict[str, float]] = {}
    ext_widths = []
    for other in work.sheets_with("attach"):
        if other == sheet:
            continue
        vals = resolved_values(work, other)
        for node, z in vals["nodes"].items():
            external.setdefault(node, {})[other] = z
        ext_widths.extend(vals["widths"])
    all_elev = dict(elevations)
    for node, by_sheet in external.items():
        all_elev.setdefault(node, statistics.median(by_sheet.values()))

    widths_by_seg: dict[int, list[dict]] = {}
    for it in items.values():
        if it["kind"] == "width" and it["value"] is not None and it["segment"] is not None:
            widths_by_seg.setdefault(it["segment"], []).append(
                {"value": float(it["value"]), "station_ft": it["station_ft"], "item": it["id"]})
    for w in ext_widths:
        widths_by_seg.setdefault(w["segment"], []).append(
            {"value": w["value"], "station_ft": w["station_ft"], "item": None, "sheet": w["sheet"]})

    # --- blocks -----------------------------------------------------------
    segment_ids = {s["cnn"] for s in detect["segments"]}
    chains = build_chains(network, segment_ids, set(all_elev))
    blocks = []
    grade_items_used: set[str] = set()
    for chain in chains:
        blocks.append(_check_block(chain, network, items, all_elev, widths_by_seg, node_item,
                                   grade_items_used, flag, item, attach))

    # --- per-value checks -------------------------------------------------
    for it in items.values():
        v = it["value"]
        if v is None:
            continue
        if it["kind"] == "node" and not (0 <= float(v) <= 950):
            flag(it["id"], f"elevation {v} ft outside 0 to 950", 6)
        if it["kind"] == "grade" and not (0 <= float(v) <= 45):
            flag(it["id"], f"grade {v}% outside 0 to 45", 6)
        if it["kind"] == "width" and not (10 <= float(v) <= 150):
            flag(it["id"], f"width {v} ft outside 10 to 150", 4)
        if it["kind"] == "grade" and it["id"] not in grade_items_used:
            flag(it["id"], "not on a block with known elevations at both ends", 1)
    for node, iid in node_item.items():
        z = items[iid]["value"]
        for other, oz in external.get(node, {}).items():
            if z is not None and abs(float(z) - oz) > NODE_AGREE_FT:
                flag(iid, f"sheet {other} reads this node as {oz}", 8)
    _dem_check(items, node_item, network, terrain, flag)
    for it in items.values():
        if it["kind"] in ("node", "grade", "width", "break") and it["value"] is not None:
            if not it["decision"] and it.get("agree") is False:
                flag(it["id"], "the two OCR engines disagree", 2)

    for it in items.values():
        if it["value"] is None:
            it["status"] = "missing"
        elif any(r["severity"] > 0 for r in it["reasons"]):
            it["status"] = "flag"
        else:
            it["status"] = "pass"
        it["severity"] = max((r["severity"] for r in it["reasons"]), default=0)
    return {"items": list(items.values()), "blocks": blocks,
            "external_nodes": {str(k): v for k, v in external.items()}}


def _check_block(chain, network, items, elev, widths_by_seg, node_item, used, flag, item, attach) -> dict:
    z_a, z_b = elev[chain.start], elev[chain.end]
    ends = []
    for at_start in (True, False):
        node_id = chain.start if at_start else chain.end
        node = network.nodes[node_id]
        # The cross street's width printed closest to this intersection, searching
        # outward along the cross street in both directions.
        best = None
        for first in node.segments:
            if network.segments[first].name == chain.name:
                continue
            for seg_id, start, forward in along_street(network, node_id, first, WIDTH_REACH_FT):
                seg = network.segments[seg_id]
                for w in widths_by_seg.get(seg_id, []):
                    dist = start + (w["station_ft"] if forward else seg.length_ft - w["station_ft"])
                    if best is None or dist < best[0]:
                        best = (dist, w, first)
        if best:
            angle = cross_angle(network, chain, at_start, best[2])
            ends.append({"width": best[1]["value"], "item": best[1]["item"], "angle": angle,
                         "setback": setback(best[1]["value"], angle), "inferred": False})
        else:
            ends.append({"width": None, "item": None, "angle": None, "setback": None, "inferred": True})

    breaks = []
    for it in items.values():
        if it["kind"] == "break" and it["segment"] is not None and it["station_ft"] is not None:
            cs = chain.chain_station(it["segment"], it["station_ft"])
            if cs is not None:
                breaks.append((cs, it))
    grades = []
    for it in items.values():
        if it["kind"] == "grade" and it["segment"] is not None and it["station_ft"] is not None:
            cs = chain.chain_station(it["segment"], it["station_ft"])
            if cs is not None:
                grades.append((cs, it))
                used.add(it["id"])

    known_breaks = sorted((cs, float(it["value"])) for cs, it in breaks if it["value"] is not None)
    for cs, it in breaks:
        if it["value"] is None:
            flag(it["id"], "break elevation not read", 5)

    # Infer missing setbacks from a printed grade (never counted as an independent check).
    L = chain.length
    stations = [0.0] + [cs for cs, _ in known_breaks] + [L]
    zs = [z_a] + [z for _, z in known_breaks] + [z_b]

    def printed_near(lo, hi):
        vals = [it["value"] for cs, it in grades if lo <= cs <= hi and it["value"] is not None]
        return float(vals[0]) if vals else None

    if ends[0]["setback"] is None or ends[1]["setback"] is None:
        if len(stations) == 2:
            g = printed_near(0, L)
            if g and z_a != z_b:
                total = L - 100 * abs(z_b - z_a) / g
                known = next((e["setback"] for e in ends if e["setback"] is not None), None)
                for e in ends:
                    if e["setback"] is None:
                        e["setback"] = total - known if known is not None else total / 2
        else:
            g1, g2 = printed_near(0, stations[1]), printed_near(stations[-2], L)
            if ends[0]["setback"] is None and g1 and zs[1] != zs[0]:
                ends[0]["setback"] = stations[1] - 100 * abs(zs[1] - zs[0]) / g1
            if ends[1]["setback"] is None and g2 and zs[-1] != zs[-2]:
                ends[1]["setback"] = (L - stations[-2]) - 100 * abs(zs[-1] - zs[-2]) / g2
        for e in ends:
            if e["setback"] is not None and e["inferred"]:
                e["width"] = round(2 * e["setback"], 2)

    block = {"key": chain.key, "name": chain.name, "start": chain.start, "end": chain.end,
             "segments": [p[0] for p in chain.parts], "length_cl_ft": round(L, 2),
             "ends": ends, "spans": [], "status": "incomplete"}
    if ends[0]["setback"] is None or ends[1]["setback"] is None:
        for cs, it in grades:
            flag(it["id"], "block length unknown (no widths and no usable grade)", 3)
        return block

    # Breaks sit at exact places on the sheets: "center block" (the middle of the graded
    # length) or a printed distance from either corner. Snap a measured station to one
    # of those when it is within STATION_TOL_FT; otherwise keep it and widen the check.
    graded = L - ends[0]["setback"] - ends[1]["setback"]
    snapped, measured_spans = [], set()
    for cs, it in breaks:
        if it["value"] is None:
            continue
        s = cs - ends[0]["setback"]
        options = [(graded / 2, "center block")]
        if it.get("printed_station") is not None:
            p = float(it["printed_station"])
            options += [(p, "printed"), (graded - p, "printed")]
        best = min(options, key=lambda o: abs(o[0] - s))
        if abs(best[0] - s) <= STATION_TOL_FT:
            it["station_source"] = best[1]
            snapped.append((best[0] + ends[0]["setback"], float(it["value"])))
            seg_id, seg_station = chain.segment_station(best[0] + ends[0]["setback"])
            if seg_id == it["segment"]:
                it["snapped_station_ft"] = round(seg_station, 3)
        else:
            it["station_source"] = "measured"
            snapped.append((cs, float(it["value"])))
            measured_spans.add(round(s, 1))
            if it.get("printed_station") is not None:
                flag(it["id"], f"break measured {s:.0f} ft from a corner, printed {it['printed_station']:.0f} ft", 3)
    known_breaks = sorted(snapped)

    profile = make_profile(z_a, z_b, known_breaks, ends[0]["setback"], ends[1]["setback"], L)
    block["graded_length_ft"] = round(profile.graded_length, 2)
    block["points"] = [(round(s, 2), z) for s, z in profile.points]
    independent = not (ends[0]["inferred"] or ends[1]["inferred"])
    by_span: dict[int, list] = {}
    for cs, it in grades:
        by_span.setdefault(span_index(profile, cs - ends[0]["setback"]), []).append(it)
    involved_nodes = [node_item.get(chain.start), node_item.get(chain.end)]
    for i, (s0, s1, z0, z1) in enumerate(profile.spans()):
        length = s1 - s0
        computed = 100 * abs(z1 - z0) / length if length > 0 else None
        printed_items = by_span.get(i, [])
        span = {"index": i, "from_ft": round(s0, 2), "to_ft": round(s1, 2), "z0": z0, "z1": z1,
                "computed": round(computed, 3) if computed is not None else None,
                "printed": [it["value"] for it in printed_items], "items": [it["id"] for it in printed_items]}
        if not printed_items:
            sees = _sees_on(chain, attach)
            mid = (s0 + s1) / 2 + ends[0]["setback"]
            seg, seg_station = chain.segment_station(mid)
            miss = item(f"missing:{chain.key}:{i}", "grade", None, None, segment=seg,
                        station_ft=round(seg_station, 2), see_ref=sees[0] if sees else None,
                        block=chain.key, span=i)
            decision = miss["decision"]
            if decision and decision.get("action") == "correct":
                miss["value"] = decision.get("value")
            span["status"] = "missing"
        # A span that ends at a measured (not snapped) break carries the image's
        # position error, about MEASURED_ERR_FT; widen the tolerance by its effect.
        tol = GRADE_TOL
        if computed is not None and length > 0 and ({round(s0, 1), round(s1, 1)} & measured_spans):
            tol += computed * MEASURED_ERR_FT / length
        span["tolerance"] = round(tol, 3)
        for it in printed_items:
            if it["value"] is None or computed is None:
                continue
            diff = abs(float(it["value"]) - computed)
            span["diff"] = round(diff, 3)
            if not independent:
                flag(it["id"], "not independently checked: a cross-street width was inferred from this grade", 1)
                span["status"] = "unverified"
            elif diff > tol:
                flag(it["id"], f"printed {it['value']}% but elevations give {computed:.2f}%", min(10, 2 + diff * 20))
                for nid in involved_nodes:
                    if nid:
                        flag(nid, f"{chain.name} block {it['value']}% vs computed {computed:.2f}%", min(6, 1 + diff * 10))
                for e in ends:
                    if e["item"]:
                        flag(e["item"], f"{chain.name}: printed and computed grades disagree", 1)
                span["status"] = "flag"
            else:
                span["status"] = "pass"
        block["spans"].append(span)

    # Implied length vs widths, and skewed corners.
    if independent and len(profile.points) == 2 and block["spans"] and block["spans"][0]["printed"]:
        g = block["spans"][0]["printed"][0]
        if g and z_a != z_b:
            implied = 100 * abs(z_b - z_a) / float(g)
            block["implied_length_ft"] = round(implied, 2)
            if abs(implied - profile.graded_length) > LENGTH_TOL:
                for e in ends:
                    if e["item"]:
                        flag(e["item"], f"{chain.name}: grade implies {implied:.1f} ft, widths give "
                                        f"{profile.graded_length:.1f} ft", 3)
    for e in ends:
        if e["angle"] is not None and abs(90 - e["angle"]) > SKEW_DEG and e["item"]:
            flag(e["item"], f"skewed corner ({e['angle']:.0f} degrees); setback corrected", 1)
    statuses = {s.get("status") for s in block["spans"]}
    block["status"] = "flag" if "flag" in statuses else "missing" if "missing" in statuses else \
        "unverified" if "unverified" in statuses else "pass"
    return block


def _sees_on(chain, attach) -> list[str]:
    segs = {p[0] for p in chain.parts}
    return [s["text"] for s in attach["sees"] if s["segment"] in segs]


def _dem_check(items, node_item, network, terrain, flag) -> None:
    if terrain is None:
        return
    pairs = []
    for node, iid in node_item.items():
        z = items[iid]["value"]
        n = network.nodes.get(node)
        if z is None or n is None:
            continue
        lonlat = _node_lonlat(network, node)
        try:
            dem = terrain.elevation_ft(*lonlat)
        except Exception:  # offline or a missing tile: skip quietly
            return
        if dem is not None:
            pairs.append((iid, float(z), dem))
    if len(pairs) < 3:
        return
    offset = statistics.median(z - d for _, z, d in pairs)
    for iid, z, d in pairs:
        items[iid]["dem_ft"] = round(d + offset, 1)
        resid = z - d - offset
        if abs(resid) > DEM_TOL_FT:
            flag(iid, f"{resid:+.0f} ft from the terrain model (after a {offset:+.0f} ft datum offset)",
                 min(7, 2 + abs(resid) / 10))


def _node_lonlat(network: Network, node: int) -> tuple[float, float]:
    for seg_id in network.nodes[node].segments:
        seg = network.segments[seg_id]
        return seg.lonlat[0] if seg.from_node == node else seg.lonlat[-1]
    raise KeyError(node)


def run(work: Work, sheet: str, *, dem: bool = True) -> str:
    terrain = None
    if dem:
        from .dem import Terrain

        terrain = Terrain(work.dem_cache)
    result = compute(work, sheet, terrain=terrain)
    work.write_step(sheet, "check", result)
    counts = {s: sum(1 for i in result["items"] if i["status"] == s) for s in ("pass", "flag", "missing")}
    return f"{counts['pass']} pass, {counts['flag']} flag, {counts['missing']} missing; {len(result['blocks'])} blocks"


def summarize(result: dict) -> dict:
    counts = {s: sum(1 for i in result["items"] if i["status"] == s) for s in ("pass", "flag", "missing")}
    return {"items": len(result["items"]), **counts, "blocks": len(result["blocks"]),
            "blocks_pass": sum(1 for b in result["blocks"] if b["status"] == "pass")}


def isclose(a, b, tol=1e-9) -> bool:
    return math.isclose(a, b, abs_tol=tol)
