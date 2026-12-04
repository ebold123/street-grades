"""score: compare a run's accepted values with a hand-checked answer key.

Answer keys live in tools/dpw-digitize/tests/answer_keys/NNN.csv. Start one from
'dpw-digitize answer-key NNN' and fill in correct_value for each row:

    a number   the value printed on the sheet
    ok         value_read is right
    missing    there is no such value on the sheet (a false detection)
    (blank)    not checked yet; the row is ignored

Rows are matched to a run by street-network keys, not item IDs, so a key keeps
working when detection changes: nodes by CNN node, grades, widths and breaks by CNN
segment and the nearest station within STATION_MATCH_FT.

Scores per sheet: accepted_correct, accepted_wrong (the number that matters: a wrong
value published as official), unresolved (a real value the run did not accept),
not_found (a real value the run has no item for), precision and recall.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from .work import Work, sheet_slug

STATION_MATCH_FT = 15.0
VALUE_TOL = 1e-6


def keys_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "tests" / "answer_keys"


def load_key(path: Path) -> list[dict]:
    rows = []
    for r in csv.DictReader(path.open()):
        cv = (r.get("correct_value") or "").strip().lower()
        if not cv:
            continue
        if cv == "ok":
            truth = float(r["value_read"]) if r.get("value_read") not in (None, "", "None") else None
        elif cv in ("missing", "none"):
            truth = None
        else:
            truth = float(cv)
        rows.append({"kind": r["kind"], "node": _int(r.get("node")), "segment": _int(r.get("segment")),
                     "station_ft": _float(r.get("station_ft")), "truth": truth, "item_id": r.get("item_id")})
    return rows


def _int(v):
    return int(float(v)) if v not in (None, "", "None") else None


def _float(v):
    return float(v) if v not in (None, "", "None") else None


def _match(row: dict, items: list[dict]) -> dict | None:
    if row["kind"] == "node":
        return next((i for i in items if i["kind"] == "node" and i.get("node") == row["node"]), None)
    same = [i for i in items if i["kind"] == row["kind"] and i.get("segment") == row["segment"]
            and i.get("station_ft") is not None and row["station_ft"] is not None]
    if not same:
        return None
    best = min(same, key=lambda i: abs(float(i["station_ft"]) - row["station_ft"]))
    return best if abs(float(best["station_ft"]) - row["station_ft"]) <= STATION_MATCH_FT else None


def score(work: Work, sheet: str, key_path: Path) -> dict:
    items = work.read_step(sheet, "check")["items"]
    rows = load_key(key_path)
    s = {"rows": len(rows), "accepted_correct": 0, "accepted_wrong": 0, "unresolved": 0, "not_found": 0,
         "false_detections_accepted": 0, "wrong": []}
    for row in rows:
        it = _match(row, items)
        accepted = it is not None and it["status"] == "pass" and it["value"] is not None
        if row["truth"] is None:
            if accepted:
                s["false_detections_accepted"] += 1
                s["wrong"].append({"kind": row["kind"], "node": row["node"], "segment": row["segment"],
                                   "accepted": it["value"], "truth": None})
            continue
        if it is None:
            s["not_found"] += 1
        elif not accepted:
            s["unresolved"] += 1
        elif abs(float(it["value"]) - row["truth"]) <= VALUE_TOL:
            s["accepted_correct"] += 1
        else:
            s["accepted_wrong"] += 1
            s["wrong"].append({"kind": row["kind"], "node": row["node"], "segment": row["segment"],
                               "accepted": it["value"], "truth": row["truth"]})
    real = sum(1 for r in rows if r["truth"] is not None)
    published = s["accepted_correct"] + s["accepted_wrong"] + s["false_detections_accepted"]
    s["precision"] = round(s["accepted_correct"] / published, 4) if published else None
    s["recall"] = round(s["accepted_correct"] / real, 4) if real else None
    return s


def score_all(work: Work, sheets: list[str] | None = None) -> dict:
    out = {}
    d = keys_dir()
    if not d.exists():
        return out
    for path in sorted(d.glob("*.csv")):
        sheet = sheet_slug(path.stem)
        if sheets and sheet not in sheets:
            continue
        if work.has_step(sheet, "check"):
            out[sheet] = score(work, sheet, path)
    return out


def one_line(s: dict) -> str:
    return (f"{s['rows']} checked rows: {s['accepted_correct']} accepted correctly, {s['accepted_wrong']} accepted "
            f"wrongly, {s['false_detections_accepted']} false detections accepted, {s['unresolved']} unresolved, "
            f"{s['not_found']} not found; precision {s['precision']}, recall {s['recall']}")


def markdown(scores: dict) -> str:
    if not scores:
        return ""
    lines = ["", "#### Answer keys", "", "| Sheet | Rows | Accepted correct | Accepted wrong | False detections accepted | Unresolved | Not found | Precision | Recall |",
             "|---|---|---|---|---|---|---|---|---|"]
    for sheet, s in scores.items():
        lines.append(f"| {sheet} | {s['rows']} | {s['accepted_correct']} | {s['accepted_wrong']} | "
                     f"{s['false_detections_accepted']} | {s['unresolved']} | {s['not_found']} | {s['precision']} | {s['recall']} |")
    for sheet, s in scores.items():
        for w in s["wrong"]:
            where = f"node {w['node']}" if w["node"] is not None else f"segment {w['segment']}"
            lines.append(f"- **{sheet}: accepted wrong {w['kind']}** at {where}: {w['accepted']} (key says {w['truth']})")
    return "\n".join(lines) + "\n"


def problems(scores: dict) -> list[str]:
    """Accepted wrong values, and recall below tests/answer_keys/thresholds.json."""
    path = keys_dir() / "thresholds.json"
    thresholds = json.loads(path.read_text()) if path.exists() else {}
    out = []
    for sheet, s in scores.items():
        if s["accepted_wrong"] or s["false_detections_accepted"]:
            out.append(f"{sheet}: {s['accepted_wrong'] + s['false_detections_accepted']} wrong values accepted")
        floor = thresholds.get(sheet, {}).get("min_recall")
        if floor is not None and (s["recall"] or 0) < floor:
            out.append(f"{sheet}: recall {s['recall']} below {floor}")
    return out
