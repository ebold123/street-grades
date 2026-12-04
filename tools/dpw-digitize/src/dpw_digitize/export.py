"""export: write the dataset from every checked sheet's accepted values.

Files (in data/sf-dpw/ at the repo root unless --out says otherwise):

  nodes.csv     cnn, elev_ft, sheet, px_box, confidence, evidence, override
  breaks.csv    cnn, station_ft, from_node_cnn, elev_ft, kind, sheet, px_box, confidence, evidence, override
  grades.csv    cnn, span, grade_pct_printed, see_ref, sheet, px_box, grade_pct_computed,
                graded_length_ft, confidence, evidence, override
  widths.csv    cnn, row_width_ft, kind, sheet, px_box, printed_width_ft, row_polygon_id,
                confidence, evidence, override
  sheets.csv    sheet, tif_url, last_modified, revised, transform, fit_rms_ft, georef_method
  MANIFEST.json every input pinned (dataset IDs, dates, SHA-256), tool commit, engine
                versions, per-sheet counts, evidence counts, answer-key scores
  cnn_streets.geojson  the CNN snapshot the values are keyed to (the map build uses it)

Only accepted values are written (check status "pass": independent evidence, or an
override). evidence lists the check codes separated by semicolons; override holds
the reason from overrides.yaml. widths.csv kind is row_polygon (DataSF right-of-way
polygon, the default), printed (read off the sheet where there is no polygon),
inferred (from a printed grade; never an independent check) or override.

Stations are centreline feet from the segment's from-node (from_node_cnn), snapped
to "center block" or the printed station when the check found one within 5 ft.
Elevations are feet on the sheets' old City Datum (NAVD88 - 11.35 ft).
"""

from __future__ import annotations

import csv
import io
import json
import os
import platform
import shutil
import subprocess
from collections import Counter
from pathlib import Path

from . import __version__
from . import overrides as ov_mod
from .check import summarize
from .cnn import load_network
from .dem import URL as DEM_URL
from .work import Work, log, now_iso, read_json, write_json

FILES = {
    "nodes.csv": ["cnn", "elev_ft", "sheet", "px_box", "confidence", "evidence", "override"],
    "breaks.csv": ["cnn", "station_ft", "from_node_cnn", "elev_ft", "kind", "sheet", "px_box",
                   "confidence", "evidence", "override"],
    "grades.csv": ["cnn", "span", "grade_pct_printed", "see_ref", "sheet", "px_box", "grade_pct_computed",
                   "graded_length_ft", "confidence", "evidence", "override"],
    "widths.csv": ["cnn", "row_width_ft", "kind", "sheet", "px_box", "printed_width_ft", "row_polygon_id",
                   "confidence", "evidence", "override"],
    "sheets.csv": ["sheet", "tif_url", "last_modified", "revised", "transform", "fit_rms_ft", "georef_method"],
}


def default_out() -> Path:
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
        return Path(root.stdout.strip()) / "data" / "sf-dpw"
    except (subprocess.CalledProcessError, FileNotFoundError):
        return Path.cwd() / "data" / "sf-dpw"


def tool_commit() -> str | None:
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True,
                              cwd=Path(__file__).parent).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def _box(it: dict) -> str:
    return " ".join(str(int(v)) for v in it["px_box"]) if it.get("px_box") else ""


def _prov(it: dict) -> dict:
    return {"confidence": it.get("confidence"), "evidence": ";".join(it.get("evidence") or []),
            "override": it.get("override") or ""}


def export(work: Work, out: Path | None = None, *, scores: dict | None = None) -> dict:
    out = out or default_out()
    network = load_network(work.cnn_dir / "streets.geojson")
    index = read_json(work.index_dir / "index.json") if (work.index_dir / "index.json").exists() else {}
    rows = {name: [] for name in FILES}
    manifest_sheets = {}
    engines = {}
    for sheet in work.sheets_with("check"):
        result = work.read_step(sheet, "check")
        georef = work.read_step(sheet, "georef")
        engines.update({e["name"]: e for e in work.read_step(sheet, "read")["engines"]})
        items = result["items"]
        accepted = [i for i in items if i["status"] == "pass"]
        span_of = {}
        for b in result["blocks"]:
            for sp in b["spans"]:
                for iid in sp.get("items", []):
                    span_of[iid] = (sp, b)
        breaks_by_seg: dict[int, list[float]] = {}
        for it in accepted:
            if it["kind"] == "break" and it["segment"] is not None:
                breaks_by_seg.setdefault(it["segment"], []).append(float(it["station_ft"]))
        for it in items:
            kind = it["kind"]
            if kind == "grade" and it["status"] == "missing" and it.get("see_ref") and it.get("segment") is not None:
                rows["grades.csv"].append({"cnn": it["segment"], "span": it.get("span", 0), "see_ref": it["see_ref"],
                                           "sheet": sheet, "px_box": ""})
            if it["status"] != "pass":
                continue
            if kind == "node":
                rows["nodes.csv"].append({"cnn": it["node"], "elev_ft": it["value"], "sheet": sheet,
                                          "px_box": _box(it), **_prov(it)})
            elif kind == "break" and it["segment"] is not None:
                seg = network.segments[it["segment"]]
                rows["breaks.csv"].append({
                    "cnn": it["segment"], "station_ft": it.get("snapped_station_ft", it["station_ft"]),
                    "from_node_cnn": seg.from_node, "elev_ft": it["value"], "kind": _break_kind(result, it),
                    "sheet": sheet, "px_box": _box(it), **_prov(it)})
            elif kind == "grade" and it["segment"] is not None:
                stations = sorted(breaks_by_seg.get(it["segment"], []))
                sp, b = span_of.get(it["id"], (None, None))
                rows["grades.csv"].append({
                    "cnn": it["segment"], "span": sum(1 for s in stations if s < (it["station_ft"] or 0)),
                    "grade_pct_printed": it["value"], "see_ref": it.get("see_ref"), "sheet": sheet,
                    "px_box": _box(it), "grade_pct_computed": sp.get("computed") if sp else None,
                    "graded_length_ft": b.get("graded_length_ft") if b else None, **_prov(it)})
        rows["widths.csv"].extend(_widths(result, sheet))
        rows["sheets.csv"].append({
            "sheet": sheet, "tif_url": index.get(sheet, {}).get("url"),
            "last_modified": index.get(sheet, {}).get("last_modified"), "revised": None,
            "transform": json.dumps(georef["affine"]), "fit_rms_ft": georef["rms_ft"],
            "georef_method": "control_points" if georef.get("manual") else "circles",
        })
        evidence = Counter(code for i in accepted for code in i.get("evidence", []))
        manifest_sheets[sheet] = {
            "check": summarize(result),
            "accepted": len(accepted),
            "unresolved": sum(1 for i in items if i["status"] == "flag"),
            "missing": sum(1 for i in items if i["status"] == "missing"),
            "overridden": sum(1 for i in items if i.get("override")),
            "solver": result.get("solver"),
            "evidence": dict(evidence),
            "georef": {"rms_ft": georef["rms_ft"], "matches": georef["matches"],
                       "method": "control_points" if georef.get("manual") else "circles"},
        }
    out.mkdir(parents=True, exist_ok=True)
    for name, cols in FILES.items():
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        for row in sorted(rows[name], key=lambda r: [str(r.get(c)) for c in cols[:2]]):
            writer.writerow(row)
        (out / name).write_text(buf.getvalue())
    shutil.copyfile(work.cnn_dir / "streets.geojson", out / "cnn_streets.geojson")

    def snap(path: Path):
        return read_json(path) if path.exists() else None

    total = Counter()
    for m in manifest_sheets.values():
        total.update({k: m[k] for k in ("accepted", "unresolved", "missing", "overridden")})
    manifest = {
        "generated_at": now_iso(),
        "tool": f"dpw-digitize {__version__}", "tool_commit": tool_commit(),
        "python": platform.python_version(),
        "inputs": {
            "keymap_index": snap(work.index_dir / "snapshot.json"),
            "cnn": snap(work.cnn_dir / "snapshot.json"),
            "right_of_way": snap(work.root / "row" / "snapshot.json"),
            "dem": {"source": DEM_URL, "fetched_by": now_iso()[:10]},
            "overrides": {"sha256": ov_mod.file_sha256(), "entries": len(ov_mod.load())},
        },
        "ocr_engines": list(engines.values()),
        "counts": {name: len(r) for name, r in rows.items()},
        "totals": dict(total),
        "sheets": manifest_sheets,
        "answer_key_scores": scores or {},
        "units": {"elevation": "ft, the sheets' old City Datum (NAVD88 - 11.35 ft)",
                  "station": "ft along the centreline from from_node_cnn", "width": "ft"},
    }
    write_json(out / "MANIFEST.json", manifest)
    log(f"export: {len(manifest_sheets)} sheets to {out}: {dict(total)}")
    return manifest


def _widths(result: dict, sheet: str) -> list[dict]:
    """One row per cross street used at a block end, plus accepted printed widths."""
    printed = {}
    for it in result["items"]:
        if it["kind"] == "width" and it["value"] is not None and it["segment"] is not None:
            printed.setdefault(it["segment"], it)
    out: dict[int, dict] = {}
    for b in result["blocks"]:
        for e in b["ends"]:
            seg = e.get("segment")
            if seg is None or e.get("width") is None or seg in out:
                continue
            p = printed.get(seg)
            row = {"cnn": seg, "row_width_ft": e["width"], "kind": e.get("source", "printed"), "sheet": sheet,
                   "px_box": "", "printed_width_ft": p["value"] if p else None,
                   "row_polygon_id": e.get("polygon_id"), "confidence": None, "evidence": "", "override": ""}
            if e.get("source") == "printed" and p is not None:
                if p["status"] != "pass":
                    continue
                row.update(px_box=_box(p), kind="override" if p.get("override") else "printed", **_prov(p))
            elif e.get("source") == "row_polygon" and p is not None and "width" in (p.get("evidence") or []):
                row["evidence"] = "width"
            out[seg] = row
    for seg, p in printed.items():
        if seg not in out and p["status"] == "pass":
            out[seg] = {"cnn": seg, "row_width_ft": p["value"], "kind": "override" if p.get("override") else "printed",
                        "sheet": sheet, "px_box": _box(p), "printed_width_ft": p["value"],
                        "row_polygon_id": None, **_prov(p)}
    return list(out.values())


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
