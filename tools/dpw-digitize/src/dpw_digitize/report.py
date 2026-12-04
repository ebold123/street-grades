"""report: what each run found, per sheet, and an answer-key sheet to fill in by hand.

    dpw-digitize report 011 090          writes sheets/NNN/report.json and report.html,
                                         plus summary.md for all the sheets given
    dpw-digitize answer-key 011          writes sheets/011/answer_key.csv

report.json follows each sheet down the pipeline, so a sheet that ends with few
values shows where they were lost: circles found, georeferencing, candidates
detected (and text skipped because it sits off every street), crops read by each
engine, values attached to the network, and the check's pass/flag/missing counts.
It also lists every unresolved item (flagged or missing) with its reasons, its
candidates and its crop.

The answer key is a CSV with one row per value the check produced: what was read,
the value the solver used, how confident, the crop to look at, and an empty
correct_value column. Fill it in once for sheet 011 (and 090) in any spreadsheet app
(a number, "ok" when value_read is right, "missing" for a false detection), save it
as tests/answer_keys/011.csv, and later runs are scored against it (score.py).
"""

from __future__ import annotations

import csv
import html
import io
import re
from collections import Counter
from pathlib import Path

from .work import Work, now_iso, write_json

FUNNEL = ("circles", "georef", "candidates", "read", "attached", "checked")


def _safe_step(work: Work, sheet: str, step: str) -> dict | None:
    return work.read_step(sheet, step) if work.has_step(sheet, step) else None


def build(work: Work, sheet: str) -> dict:
    """Collect the per-step counts and the unresolved items for one sheet."""
    out: dict = {"sheet": sheet, "generated_at": now_iso(), "stopped_at": None}
    prep = _safe_step(work, sheet, "prep")
    georef = _safe_step(work, sheet, "georef")
    detect = _safe_step(work, sheet, "detect")
    read = _safe_step(work, sheet, "read")
    attach = _safe_step(work, sheet, "attach")
    check = _safe_step(work, sheet, "check")

    if prep is None:
        out["stopped_at"] = "prep"
        return out
    out["prep"] = {k: prep.get(k) for k in ("size", "specks_removed") if k in prep}

    if georef is None:
        out["stopped_at"] = "georef"
        return out
    out["georef"] = {
        "status": georef.get("status"), "method": "control_points" if georef.get("manual") else "circles",
        "circles": len(georef.get("circles", [])), "matches": georef.get("matches"),
        "rms_ft": georef.get("rms_ft"), "rotation_deg": georef.get("rotation_deg"),
        "candidate_nodes": georef.get("candidate_nodes"), "reason": georef.get("reason"),
    }
    if georef.get("status") != "ok" or detect is None:
        out["stopped_at"] = "georef" if georef.get("status") != "ok" else "detect"
        return out

    kinds = Counter(c["kind"] for c in detect["candidates"])
    out["detect"] = {
        "segments_on_sheet": len(detect.get("segments", [])),
        "candidates": dict(kinds),
        "found": detect.get("found"),
        "skipped": detect.get("skipped"),
        "ticks": len(detect.get("ticks", [])),
    }
    if read is None:
        out["stopped_at"] = "read"
        return out

    by_kind = {c["id"]: c["kind"] for c in detect["candidates"]}
    labels: dict[str, Counter] = {}
    agree = Counter()
    for r in read["results"]:
        labels.setdefault(by_kind.get(r["id"], "?"), Counter())[r["label"]] += 1
        if r["label"] != "none":
            agree[{True: "agree", False: "disagree", None: "one_engine"}[r.get("agree")]] += 1
    out["read"] = {
        "engines": read.get("engines"),
        "labels_by_kind": {k: dict(v) for k, v in labels.items()},
        "agreement": dict(agree),
    }
    if attach is None:
        out["stopped_at"] = "attach"
        return out

    out["attach"] = {"nodes": len(attach["nodes"]),
                     **{k: len(v) for k, v in attach.items() if isinstance(v, list)}}
    if check is None:
        out["stopped_at"] = "check"
        return out

    items = [i for i in check["items"] if i["id"] != "title"]
    status = Counter(i["status"] for i in items)
    out["check"] = {
        "items": len(items), "by_kind": dict(Counter(i["kind"] for i in items)),
        "pass": status.get("pass", 0), "flag": status.get("flag", 0), "missing": status.get("missing", 0),
        "blocks": len(check["blocks"]),
        "blocks_pass": sum(1 for b in check["blocks"] if b["status"] == "pass"),
        "evidence": dict(Counter(code for i in items if i["status"] == "pass" for code in i.get("evidence", []))),
        "solver": check.get("solver"),
        "overrides_applied": check.get("overrides_applied", []),
        "overrides_unused": check.get("overrides_unused", []),
        "width_sources": dict(Counter(e.get("source", "?") for b in check["blocks"] for e in b["ends"])),
    }
    reasons = Counter()
    for i in items:
        if i["status"] == "flag":
            for r in {reason_kind(r["text"]) for r in i.get("reasons", [])}:
                reasons[r] += 1
    out["check"]["flag_reasons"] = dict(reasons.most_common())
    out["unresolved"] = [
        {"id": i["id"], "kind": i["kind"], "status": i["status"], "value_read": i.get("read_value"),
         "value_used": i.get("value"), "solver": i.get("solver"),
         "node": i.get("node"), "segment": i.get("segment"), "station_ft": i.get("station_ft"),
         "confidence": i.get("confidence"), "agree": i.get("agree"),
         "reasons": [r["text"] for r in i.get("reasons", [])], "crop": i.get("crop")}
        for i in items if i["status"] != "pass"
    ]
    return out


def reason_kind(text: str) -> str:
    """'printed 4.85% but elevations give 5.10%' -> 'printed #% but elevations give #%'."""
    t = re.sub(r"^[A-Z0-9][A-Z0-9 .'-]*?(?= block |: )", "<street>", text)  # leading street names
    return re.sub(r"[-+]?\d+(?:\.\d+)?", "#", t)


def write(work: Work, sheet: str) -> dict:
    data = build(work, sheet)
    write_json(work.sheet_dir(sheet) / "report.json", data)
    (work.sheet_dir(sheet) / "report.html").write_text(_html(data))
    return data


def run(work: Work, sheet: str) -> str:
    data = write(work, sheet)
    return one_line(data)


def one_line(d: dict) -> str:
    if d.get("stopped_at") and "check" not in d:
        g = d.get("georef") or {}
        extra = f" (georef {g.get('status')}, {g.get('matches')} matches, rms {g.get('rms_ft')} ft)" if g else ""
        return f"stopped at {d['stopped_at']}{extra}"
    c = d["check"]
    return (f"{d['detect']['candidates'].get('circle', 0)} circles, {sum(d['detect']['candidates'].values())} "
            f"candidates -> {d['attach']['nodes']} nodes, {d['attach'].get('grades', 0)} grades, "
            f"{d['attach'].get('widths', 0)} widths -> {c['items']} items: {c['pass']} pass, {c['flag']} flag, "
            f"{c['missing']} missing (accepted / unresolved / missing)")


def summary_markdown(reports: list[dict], title: str = "dpw-digitize run", top_reasons: int = 12) -> str:
    """A table for the Actions job summary and the PR comment."""
    rows = ["| Sheet | Georef | Circles | Candidates (text skipped) | Read: elev / grade / feet | Agree / one engine / disagree | Attached: nodes / grades / widths / breaks | Accepted / unresolved / missing | Solver changed | Widths: polygon / printed / inferred |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for d in reports:
        g = d.get("georef") or {}
        geo = f"{g.get('status', '-')} ({g.get('matches', '-')}, {g.get('rms_ft', '-')} ft)" if g else "-"
        det = d.get("detect") or {}
        cands = det.get("candidates") or {}
        skipped = (det.get("skipped") or {}).get("text_off_street", "-")
        rd = d.get("read") or {}
        lab = rd.get("labels_by_kind") or {}
        elev = sum(v.get("elevation", 0) for v in lab.values())
        grade = (lab.get("text") or {}).get("grade", 0)
        feet = (lab.get("text") or {}).get("feet", 0)
        ag = rd.get("agreement") or {}
        at = d.get("attach") or {}
        ck = d.get("check") or {}
        cell = lambda *xs: " / ".join(str(x) for x in xs)  # noqa: E731
        rows.append("| " + " | ".join([
            d["sheet"], geo, str(g.get("circles", "-")),
            f"{sum(cands.values()) if cands else '-'} ({skipped})",
            cell(elev, grade, feet) if rd else "-",
            cell(ag.get("agree", 0), ag.get("one_engine", 0), ag.get("disagree", 0)) if rd else "-",
            cell(at.get("nodes", 0), at.get("grades", 0), at.get("widths", 0), at.get("breaks", 0)) if at else "-",
            cell(ck.get("pass", 0), ck.get("flag", 0), ck.get("missing", 0)) if ck else f"stopped at {d.get('stopped_at')}",
            str((ck.get("solver") or {}).get("changed", "-")) if ck else "-",
            cell(*(ck.get("width_sources", {}).get(k, 0) for k in ("row_polygon", "printed", "inferred"))) if ck else "-",
        ]) + " |")
    engines = next((r["read"]["engines"] for r in reports if r.get("read")), [])
    eng = "; ".join(f"{e['name']} ({e.get('version', '?')}): {e.get('status')}" for e in engines) or "none ran"
    md = f"### {title}\n\n" + "\n".join(rows) + f"\n\nOCR engines: {eng}\n"
    unused = [f"{d['sheet']}: {u['label']}" for d in reports for u in (d.get("check") or {}).get("overrides_unused", [])]
    applied = sum(len((d.get("check") or {}).get("overrides_applied", [])) for d in reports)
    md += f"\nOverrides applied: {applied}" + (f"; **unused (fails the run): {', '.join(unused)}**" if unused else "") + "\n"
    ev = Counter()
    for d in reports:
        ev.update((d.get("check") or {}).get("evidence", {}))
    if ev:
        md += "\nEvidence behind accepted values (a value can have several): " + \
              ", ".join(f"{k} {v}" for k, v in ev.most_common()) + "\n"
    flagged = [d for d in reports if (d.get("check") or {}).get("flag_reasons")]
    if flagged:
        md += ("\n#### Most common flag reasons\n\nCount of flagged items giving each reason "
               "(an item can give several).\n\n| Reason | " + " | ".join(d["sheet"] for d in flagged)
               + " |\n|---|" + "---|" * len(flagged) + "\n")
        total = Counter()
        for d in flagged:
            total.update(d["check"]["flag_reasons"])
        for reason, _ in total.most_common(top_reasons):
            md += f"| {reason} | " + " | ".join(str(d["check"]["flag_reasons"].get(reason, 0)) for d in flagged) + " |\n"
    return md


ANSWER_KEY_COLUMNS = ["sheet", "item_id", "kind", "node", "segment", "station_ft", "value_read", "value_used",
                      "confidence", "engines_agree", "status", "evidence", "reasons", "crop", "correct_value", "notes"]


def answer_key(work: Work, sheet: str, out: Path | None = None) -> Path:
    """One row per value the check produced, with an empty correct_value column."""
    check = work.read_step(sheet, "check")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=ANSWER_KEY_COLUMNS, lineterminator="\n")
    writer.writeheader()
    order = {"node": 0, "break": 1, "grade": 2, "width": 3}
    items = sorted((i for i in check["items"] if i["id"] != "title"),
                   key=lambda i: (order.get(i["kind"], 9), i["id"]))
    for i in items:
        writer.writerow({
            "sheet": sheet, "item_id": i["id"], "kind": i["kind"], "node": i.get("node"),
            "segment": i.get("segment"), "station_ft": i.get("station_ft"), "value_read": i.get("read_value"),
            "value_used": i.get("value"),
            "confidence": i.get("confidence"), "engines_agree": i.get("agree"), "status": i["status"],
            "evidence": ";".join(i.get("evidence") or []),
            "reasons": "; ".join(r["text"] for r in i.get("reasons", [])),
            "crop": i.get("crop"), "correct_value": "", "notes": "",
        })
    path = out or work.sheet_dir(sheet) / "answer_key.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(buf.getvalue())
    return path


def _html(d: dict) -> str:
    esc = html.escape
    parts = [f"<!doctype html><meta charset='utf-8'><title>Sheet {esc(d['sheet'])} report</title>",
             "<style>body{font:14px system-ui;margin:2em;max-width:1100px}td,th{border:1px solid #ccc;"
             "padding:4px 8px;vertical-align:top}table{border-collapse:collapse}img{max-height:80px}</style>",
             f"<h1>Sheet {esc(d['sheet'])}</h1><p>{esc(one_line(d))}</p>"]
    for key in ("georef", "detect", "read", "attach", "check"):
        if key in d:
            parts.append(f"<h2>{key}</h2><pre>{esc(_pretty(d[key]))}</pre>")
    if d.get("unresolved"):
        parts.append(f"<h2>Unresolved ({len(d['unresolved'])})</h2><table><tr><th>Crop</th><th>Item</th>"
                     "<th>Read</th><th>Status</th><th>Reasons</th></tr>")
        for u in d["unresolved"]:
            img = f"<img src='{esc(u['crop'])}'>" if u.get("crop") else ""
            parts.append(f"<tr><td>{img}</td><td>{esc(u['id'])} {esc(u['kind'])}</td>"
                         f"<td>{esc(str(u['value_read']))} ({esc(str(u['confidence']))})</td>"
                         f"<td>{esc(u['status'])}</td><td>{esc('; '.join(u['reasons']))}</td></tr>")
        parts.append("</table>")
    return "\n".join(parts)


def _pretty(obj) -> str:
    import json

    return json.dumps(obj, indent=1)
