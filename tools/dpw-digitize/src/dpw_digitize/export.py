"""export: write the curated dataset.

By default only fully reviewed sheets are written. With auto=True (--auto), every
checked sheet is written, keeping only the values that passed the check (plus any
review decisions); reviewed_by is "auto-check" for those rows. The Actions workflow
publishes this as a GitHub Release until the solver replaces it.

Files (in data/sf-dpw/ at the repo root unless --out says otherwise):

  nodes.csv     cnn, elev_ft, sheet, px_box, confidence, reviewed_by, reviewed_at
  breaks.csv    cnn, station_ft, from_node_cnn, elev_ft, kind, sheet, px_box
  grades.csv    cnn, span, grade_pct_printed, see_ref, sheet, px_box
  widths.csv    cnn, row_width_ft, kind, sheet, px_box
  sheets.csv    sheet, tif_url, last_modified, revised, transform, fit_rms_ft
  MANIFEST.json CNN snapshot, tool and OCR versions, counts, check results, review stats

Stations are centreline feet from the segment's from-node (from_node_cnn), snapped
to "center block" or the printed station when the check found one within 5 ft. A
segment's spans are numbered from its from-node, split at its breaks. Elevations are
feet on the sheets' datum. Only reviewed values are written: accepted readings and
typed corrections. Items marked missing appear only as see_ref rows in grades.csv.
"""

from __future__ import annotations

import csv
import io
import json
import subprocess
from pathlib import Path

from . import __version__
from .check import compute, summarize
from .cnn import load_network
from .review import is_complete, load, stats
from .work import Work, log, now_iso, read_json, write_json

FILES = {
    "nodes.csv": ["cnn", "elev_ft", "sheet", "px_box", "confidence", "reviewed_by", "reviewed_at"],
    "breaks.csv": ["cnn", "station_ft", "from_node_cnn", "elev_ft", "kind", "sheet", "px_box"],
    "grades.csv": ["cnn", "span", "grade_pct_printed", "see_ref", "sheet", "px_box"],
    "widths.csv": ["cnn", "row_width_ft", "kind", "sheet", "px_box"],
    "sheets.csv": ["sheet", "tif_url", "last_modified", "revised", "transform", "fit_rms_ft"],
}


def default_out() -> Path:
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
        return Path(root.stdout.strip()) / "data" / "sf-dpw"
    except (subprocess.CalledProcessError, FileNotFoundError):
        return Path.cwd() / "data" / "sf-dpw"


def _box(it: dict) -> str:
    return " ".join(str(int(v)) for v in it["px_box"]) if it.get("px_box") else ""


def export(work: Work, out: Path | None = None, *, auto: bool = False) -> dict:
    out = out or default_out()
    network = load_network(work.cnn_dir / "streets.geojson")
    index = read_json(work.index_dir / "index.json") if (work.index_dir / "index.json").exists() else {}
    rows = {name: [] for name in FILES}
    manifest_sheets = {}
    engines = {}
    skipped = []
    for sheet in work.sheets_with("check"):
        result = compute(work, sheet, network=network)
        complete = is_complete(work, sheet, result)
        if not complete and not auto:
            skipped.append(sheet)
            continue
        review = load(work, sheet)
        decisions = review["decisions"]
        georef = work.read_step(sheet, "georef")
        engines.update({e["name"]: e for e in work.read_step(sheet, "read")["engines"]})
        items = result["items"]
        breaks_by_seg: dict[int, list[float]] = {}
        for it in items:
            if it["kind"] == "break" and it["value"] is not None and it["segment"] is not None:
                breaks_by_seg.setdefault(it["segment"], []).append(float(it["station_ft"]))
        for it in items:
            d = decisions.get(it["id"], {})
            if not (complete or d or it["status"] == "pass"):
                continue  # auto mode: unreviewed values that did not pass are left out
            if it["kind"] == "node" and it["value"] is not None:
                rows["nodes.csv"].append({
                    "cnn": it["node"], "elev_ft": it["value"], "sheet": sheet, "px_box": _box(it),
                    "confidence": 1.0 if d.get("action") == "correct" else it.get("confidence"),
                    "reviewed_by": d.get("reviewer") or ("" if complete else "auto-check"), "reviewed_at": d.get("at"),
                })
            elif it["kind"] == "break" and it["value"] is not None and it["segment"] is not None:
                seg = network.segments[it["segment"]]
                station = it.get("snapped_station_ft", it["station_ft"])
                rows["breaks.csv"].append({
                    "cnn": it["segment"], "station_ft": station, "from_node_cnn": seg.from_node,
                    "elev_ft": it["value"], "kind": _break_kind(result, it), "sheet": sheet, "px_box": _box(it),
                })
            elif it["kind"] == "grade" and it["segment"] is not None:
                if it["value"] is None and not (d.get("see_ref") or it.get("see_ref")):
                    continue
                stations = sorted(breaks_by_seg.get(it["segment"], []))
                span = sum(1 for s in stations if s < (it["station_ft"] or 0))
                rows["grades.csv"].append({
                    "cnn": it["segment"], "span": span, "grade_pct_printed": it["value"],
                    "see_ref": d.get("see_ref") or it.get("see_ref"), "sheet": sheet, "px_box": _box(it),
                })
            elif it["kind"] == "width" and it["value"] is not None and it["segment"] is not None:
                rows["widths.csv"].append({"cnn": it["segment"], "row_width_ft": it["value"], "kind": "printed",
                                           "sheet": sheet, "px_box": _box(it)})
        printed = {r["cnn"] for r in rows["widths.csv"] if r["sheet"] == sheet}
        for b in result["blocks"]:
            for e, node in zip(b["ends"], (b["start"], b["end"])):
                if e["inferred"] and e["width"] is not None:
                    cross = [s for s in network.nodes[node].segments if network.segments[s].name != b["name"]]
                    for seg_id in cross[:1]:
                        if seg_id not in printed:
                            rows["widths.csv"].append({"cnn": seg_id, "row_width_ft": e["width"],
                                                       "kind": "inferred", "sheet": sheet, "px_box": ""})
                            printed.add(seg_id)
        title = decisions.get("title", {})
        rows["sheets.csv"].append({
            "sheet": sheet, "tif_url": index.get(sheet, {}).get("url"),
            "last_modified": index.get(sheet, {}).get("last_modified"), "revised": title.get("value"),
            "transform": json.dumps(georef["affine"]), "fit_rms_ft": georef["rms_ft"],
        })
        manifest_sheets[sheet] = {"check": summarize(result), "review": stats(work, sheet, result),
                                  "georef": {"rms_ft": georef["rms_ft"], "matches": georef["matches"],
                                             "manual": georef.get("manual", False)}}
    out.mkdir(parents=True, exist_ok=True)
    for name, cols in FILES.items():
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        writer.writeheader()
        for row in sorted(rows[name], key=lambda r: [str(r[c]) for c in cols[:2]]):
            writer.writerow(row)
        (out / name).write_text(buf.getvalue())
    snapshot = work.cnn_dir / "snapshot.json"
    manifest = {
        "generated_at": now_iso(), "tool": f"dpw-digitize {__version__}",
        "cnn_snapshot": read_json(snapshot) if snapshot.exists() else None,
        "ocr_engines": list(engines.values()),
        "counts": {name: len(r) for name, r in rows.items()},
        "mode": "auto (values that passed the check)" if auto else "reviewed",
        "sheets": manifest_sheets, "not_exported": skipped,
        "units": {"elevation": "ft, the sheets' old City Datum (NAVD88 - 11.35 ft)",
                  "station": "ft along the centreline from from_node_cnn", "width": "ft"},
    }
    write_json(out / "MANIFEST.json", manifest)
    log(f"export: {len(manifest_sheets)} sheets to {out}; not reviewed yet: {', '.join(skipped) or 'none'}")
    return manifest


def _break_kind(result: dict, it: dict) -> str:
    for b in result["blocks"]:
        if it["segment"] not in b["segments"] or "points" not in b:
            continue
        pts = b["points"]
        for i in range(1, len(pts) - 1):
            if abs(pts[i][1] - float(it["value"])) < 1e-6:
                before, z, after = pts[i - 1][1], pts[i][1], pts[i + 1][1]
                if z > before and z > after:
                    return "crest"
                if z < before and z < after:
                    return "sag"
                return "break"
    return "break"
