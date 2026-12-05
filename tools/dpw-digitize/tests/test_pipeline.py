"""End to end on synthetic sheets: prep, georef, detect, (fake) read, attach, solve/check, export."""

import csv
from pathlib import Path

import numpy as np
import pytest

from dpw_digitize import attach, check, detect, export, georef, prep, read
from dpw_digitize.cnn import load_network
from dpw_digitize.read import FakeEngine

import synth

SHEET = "901"


@pytest.fixture(autouse=True)
def no_repo_overrides(tmp_path, monkeypatch):
    """Point overrides at an empty file in the test folder, not the repo's."""
    path = tmp_path / "overrides.yaml"
    path.write_text("{}\n")
    monkeypatch.setenv("DPW_OVERRIDES", str(path))
    return path


def run_until_check(tmp: Path, rotation: int = 0, table_edit=None, second_edit=None, run_check=True):
    """table_edit changes what both engines read; second_edit only the second engine."""
    s = synth.build(tmp, sheet=SHEET, rotation=rotation)
    w = s.work
    prep.run(w, SHEET)
    msg = georef.run(w, SHEET)
    assert msg.startswith("ok"), msg
    detect.run(w, SHEET)
    table = synth.fake_table(w, SHEET, s.truth)
    if table_edit:
        table_edit(table)
    second = dict(table)
    if second_edit:
        second_edit(second)
    read.run(w, SHEET, engines=[FakeEngine(table, "fake-a", conf=0.99), FakeEngine(second, "fake-b", conf=0.9)])
    attach.run(w, SHEET)
    if run_check:
        check.run(w, SHEET, dem=False)
    return s, w


def misread_155(table):
    for cid, (text, rot) in table.items():
        if text == "155":  # node (1, 1)
            table[cid] = ("185", rot)


def fix_155(table):
    for cid, (text, rot) in table.items():
        if text == "185":
            table[cid] = ("155", rot)


@pytest.mark.parametrize("rotation", [0, 90])
def test_georef_recovers_the_drawing_transform(tmp_path, rotation):
    s, w = run_until_check(tmp_path, rotation)
    g = w.read_step(SHEET, "georef")
    assert g["status"] == "ok"
    assert g["matches"] == 16
    assert g["rms_ft"] < 1.0
    fitted = np.array(g["affine"])
    probe = np.array([[1000.0, 1000.0], [5000.0, 4000.0]])
    want = probe @ s.affine[:, :2].T + s.affine[:, 2]
    got = probe @ fitted[:, :2].T + fitted[:, 2]
    assert np.abs(want - got).max() < 1.5  # feet


def test_every_value_is_accepted_on_a_clean_sheet(tmp_path):
    s, w = run_until_check(tmp_path)
    result = w.read_step(SHEET, "check")
    statuses = {it["id"]: it["status"] for it in result["items"]}
    assert set(statuses.values()) == {"pass"}, [i for i in result["items"] if i["status"] != "pass"]
    nodes = [i for i in result["items"] if i["kind"] == "node"]
    assert len(nodes) == 16
    assert all("grade" in n["evidence"] and "ocr2" in n["evidence"] for n in nodes)
    # The crest became a break, and the block across the split segment was checked.
    crest = [b for b in result["blocks"] if b["name"] == "CHARLIE ST" and len(b["spans"]) == 2]
    assert crest and crest[0]["status"] == "pass"
    split = [b for b in result["blocks"] if len(b["segments"]) == 2]
    assert split and split[0]["status"] == "pass"
    assert result["solver"]["changed"] == 0


def test_a_misread_both_engines_agree_on_stays_unresolved(tmp_path):
    s, w = run_until_check(tmp_path, table_edit=misread_155)
    result = w.read_step(SHEET, "check")
    bad = [i for i in result["items"] if i["kind"] == "node" and i["value"] == 185.0]
    assert bad and bad[0]["status"] == "flag"
    assert "ocr2" in bad[0]["evidence"] and "grade" not in bad[0]["evidence"]
    grades_flagged = [i for i in result["items"] if i["kind"] == "grade" and i["status"] == "flag"]
    assert len(grades_flagged) >= 3  # every block touching the node disagrees


def test_the_solver_picks_the_second_engines_reading(tmp_path):
    s, w = run_until_check(tmp_path, table_edit=misread_155, second_edit=fix_155)
    result = w.read_step(SHEET, "check")
    node = next(i for i in result["items"] if i["kind"] == "node" and i["read_value"] == 185.0)
    assert node["value"] == 155.0 and node["solver"] is True
    assert node["status"] == "pass" and "grade" in node["evidence"]
    assert result["solver"]["changed"] == 1
    assert {i["status"] for i in result["items"]} == {"pass"}


def test_a_break_read_as_a_station_label_is_left_out_of_the_profile(tmp_path):
    crest_text = None

    def misread_crest(table):
        nonlocal crest_text
        crest_text = synth._fmt(synth.CREST["elev"])
        for cid, (text, rot) in table.items():
            if text == crest_text:
                table[cid] = ("18", rot)

    s, w = run_until_check(tmp_path, table_edit=misread_crest)
    result = w.read_step(SHEET, "check")
    bad = [i for i in result["items"] if i["kind"] == "break" and i["value"] == 18.0]
    assert bad and bad[0]["status"] == "flag"
    assert any("left out of the profile" in r["text"] for r in bad[0]["reasons"])
    ends = {s.nodes[(1, 2)], s.nodes[(2, 2)]}
    crest_block = next(b for b in result["blocks"] if {b["start"], b["end"]} == ends)
    assert len(crest_block["spans"]) == 1  # the misread break did not split the block
    assert all(z != 18.0 for _, z in crest_block["points"])


def test_an_override_fixes_a_misread(tmp_path, no_repo_overrides):
    s, w = run_until_check(tmp_path, table_edit=misread_155, run_check=False)
    node = synth.node_id(1, 1)
    no_repo_overrides.write_text(f'"{SHEET}":\n  - node: {node}\n    elev_ft: 155\n    reason: test misread\n')
    msg = check.run(w, SHEET, dem=False)
    assert "solver changed 0" in msg
    result = w.read_step(SHEET, "check")
    it = next(i for i in result["items"] if i["kind"] == "node" and i["node"] == node)
    assert it["value"] == 155.0 and it["override"] == "test misread" and it["evidence"] == ["override"]
    assert {i["status"] for i in result["items"]} == {"pass"}
    assert len(result["overrides_applied"]) == 1 and result["overrides_unused"] == []


def test_an_unused_override_fails_the_check(tmp_path, no_repo_overrides):
    s, w = run_until_check(tmp_path, run_check=False)
    no_repo_overrides.write_text(f'"{SHEET}":\n  - node: 1\n    elev_ft: 155\n    reason: stale\n')
    with pytest.raises(check.UnusedOverrides):
        check.run(w, SHEET, dem=False)
    assert w.read_step(SHEET, "check")["overrides_unused"][0]["node"] == 1


def test_right_of_way_widths_replace_printed_ones(tmp_path):
    s, w = run_until_check(tmp_path, run_check=False)
    from dpw_digitize.cnn import load_network
    from dpw_digitize.work import write_json

    net = load_network(w.cnn_dir / "streets.geojson")
    widths = {}
    for seg in net.segments.values():
        name = seg.name
        width = synth.WIDTH_NS.get(name, synth.WIDTH_EW)
        widths[str(seg.cnn)] = {"width_ft": width, "polygon_id": f"p{seg.cnn}", "aspect": 4.0}
    write_json(w.root / "row" / "widths.json", widths)
    check.run(w, SHEET, dem=False)
    result = w.read_step(SHEET, "check")
    assert {e["source"] for b in result["blocks"] for e in b["ends"]} == {"row_polygon"}
    printed = [i for i in result["items"] if i["kind"] == "width"]
    assert printed and all("width" in i["evidence"] for i in printed)
    assert {i["status"] for i in result["items"]} == {"pass"}
    out = tmp_path / "out"
    export.export(w, out)
    rows = list(csv.DictReader(open(out / "widths.csv")))
    assert {r["kind"] for r in rows} == {"row_polygon"}
    assert any(r["printed_width_ft"] and r["evidence"] == "width" for r in rows)


def test_export_writes_accepted_values_with_evidence(tmp_path):
    s, w = run_until_check(tmp_path)
    out = tmp_path / "out"
    manifest = export.export(w, out)
    assert manifest["counts"]["nodes.csv"] == 16
    assert manifest["sheets"][SHEET]["accepted"] == manifest["totals"]["accepted"]
    assert manifest["inputs"]["overrides"]["entries"] == 0
    rows = {name: list(csv.DictReader(open(out / name))) for name in export.FILES}
    assert all("grade" in r["evidence"].split(";") for r in rows["nodes.csv"])
    assert len(rows["breaks.csv"]) == 1 and rows["breaks.csv"][0]["kind"] == "crest"
    assert float(rows["breaks.csv"][0]["elev_ft"]) == synth.CREST["elev"]
    crest_seg = rows["breaks.csv"][0]["cnn"]
    spans = sorted(r["span"] for r in rows["grades.csv"] if r["cnn"] == crest_seg)
    assert spans == ["0", "1"]  # two printed grades on the crest block's segment
    g = rows["grades.csv"][0]
    assert abs(float(g["grade_pct_printed"]) - float(g["grade_pct_computed"])) <= check.GRADE_TOL
    assert {r["kind"] for r in rows["widths.csv"]} == {"printed"}
    assert rows["sheets.csv"][0]["georef_method"] == "circles"
    assert (out / "cnn_streets.geojson").exists()


def test_unread_circle_becomes_a_missing_node_item(tmp_path):
    def drop(table):
        for cid, (text, rot) in list(table.items()):
            if text == "100":  # node (0, 0)
                del table[cid]

    s, w = run_until_check(tmp_path, table_edit=drop)
    result = w.read_step(SHEET, "check")
    missing = [i for i in result["items"] if i["kind"] == "node" and i["status"] == "missing"]
    assert len(missing) == 1 and missing[0]["node"] == synth.node_id(0, 0)


def test_reversed_cnn_line_is_reoriented(tmp_path):
    synth.build(tmp_path, sheet=SHEET)
    from dpw_digitize.work import Work

    net = load_network(Work(tmp_path).cnn_dir / "streets.geojson")
    for seg in net.segments.values():
        a, b = net.nodes[seg.from_node], net.nodes[seg.to_node]
        assert np.hypot(seg.coords[0][0] - a.x, seg.coords[0][1] - a.y) < 0.5
        assert np.hypot(seg.coords[-1][0] - b.x, seg.coords[-1][1] - b.y) < 0.5


class FailingEngine(FakeEngine):
    """Stands in for the second engine breaking: reads correctly for a while, then raises."""

    def __init__(self, table=None, good_calls: int = 0):
        super().__init__(table or {}, name="fake-tesseract")
        self.calls = 0
        self.good_calls = good_calls

    def read(self, image):
        self.calls += 1
        if self.calls > self.good_calls:
            raise RuntimeError("tesseract crashed")
        return super().read(image)


def test_read_carries_on_when_the_second_engine_fails(tmp_path):
    s = synth.build(tmp_path, sheet=SHEET)
    w = s.work
    prep.run(w, SHEET)
    georef.run(w, SHEET)
    detect.run(w, SHEET)
    table = synth.fake_table(w, SHEET, s.truth)
    msg = read.run(w, SHEET, engines=[FakeEngine(table, "fake-rapidocr"), FailingEngine(table, good_calls=24)])
    assert "fake-tesseract failed" in msg
    data = w.read_step(SHEET, "read")
    status = {e["name"]: e["status"] for e in data["engines"]}
    assert status["fake-rapidocr"] == "ok"
    assert status["fake-tesseract"].startswith("failed at crop")
    assert all(r["agree"] is not False for r in data["results"])
    assert data["results"][0]["agree"] is True  # both engines read it
    assert data["results"][-1]["agree"] is None  # read after Tesseract dropped out
    attach.run(w, SHEET)
    check.run(w, SHEET, dem=False)
    items = w.read_step(SHEET, "check")["items"]
    assert {i["status"] for i in items if i["id"] != "title"} == {"pass"}


def test_read_stops_when_the_primary_engine_fails(tmp_path):
    s = synth.build(tmp_path, sheet=SHEET)
    w = s.work
    prep.run(w, SHEET)
    georef.run(w, SHEET)
    detect.run(w, SHEET)
    with pytest.raises(RuntimeError):
        read.run(w, SHEET, engines=[FailingEngine(), FakeEngine({}, "fake-tesseract")])


def test_report_answer_key_and_score(tmp_path, monkeypatch):
    from dpw_digitize import report, score

    s, w = run_until_check(tmp_path, table_edit=misread_155)
    data = report.write(w, SHEET)
    assert data["stopped_at"] is None
    assert data["georef"]["status"] == "ok"
    assert data["detect"]["found"]["circle"] >= 16
    assert data["attach"]["nodes"] == 16
    assert data["check"]["flag"] >= 1 and data["check"]["pass"] > 0
    assert data["check"]["width_sources"].get("printed")
    assert any(u["value_read"] == 185.0 for u in data["unresolved"])
    assert (w.sheet_dir(SHEET) / "report.html").exists()
    md = report.summary_markdown([data])
    assert f"| {SHEET} | ok" in md
    assert "Most common flag reasons" in md and "Evidence behind accepted values" in md
    u = next(u for u in data["unresolved"] if u["value_read"] == 185.0)
    assert u["readings"] and u["where"]
    um = report.unresolved_markdown([data])
    assert "<details>" in um and "185" in um and u["id"] in um
    assert len(report.unresolved_markdown([data], max_chars=600)) < 1000

    key = report.answer_key(w, SHEET)
    rows = list(csv.DictReader(key.open()))
    assert {r["correct_value"] for r in rows} == {""}
    assert any(r["value_read"] == "185.0" and r["status"] == "flag" for r in rows)

    # Fill it in: everything "ok" except the misread, which is really 155.
    for r in rows:
        r["correct_value"] = "155" if r["value_read"] == "185.0" else "ok"
    keys = tmp_path / "keys"
    keys.mkdir()
    with (keys / f"{SHEET}.csv").open("w") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    monkeypatch.setattr(score, "keys_dir", lambda: keys)
    result = score.score_all(w)[SHEET]
    assert result["accepted_wrong"] == 0
    assert result["unresolved"] >= 1  # the misread node, and the grades it spoiled
    assert result["accepted_correct"] > 0 and result["precision"] == 1.0
