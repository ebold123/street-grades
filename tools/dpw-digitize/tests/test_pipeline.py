"""End to end on synthetic sheets: prep, georef, detect, (fake) read, attach, check, review, export."""

import csv
import json
import threading
import urllib.request
from pathlib import Path

import numpy as np
import pytest

from dpw_digitize import attach, check, detect, export, georef, prep, read, review
from dpw_digitize.cnn import load_network
from dpw_digitize.read import FakeEngine

import synth

SHEET = "901"


def run_until_check(tmp: Path, rotation: int = 0, table_edit=None):
    s = synth.build(tmp, sheet=SHEET, rotation=rotation)
    w = s.work
    prep.run(w, SHEET)
    msg = georef.run(w, SHEET)
    assert msg.startswith("ok"), msg
    detect.run(w, SHEET)
    table = synth.fake_table(w, SHEET, s.truth)
    if table_edit:
        table_edit(table)
    read.run(w, SHEET, engines=[FakeEngine(table, "fake-a"), FakeEngine(table, "fake-b")])
    attach.run(w, SHEET)
    check.run(w, SHEET, dem=False)
    return s, w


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


def test_every_value_passes_on_a_clean_sheet(tmp_path):
    s, w = run_until_check(tmp_path)
    result = w.read_step(SHEET, "check")
    statuses = {it["id"]: it["status"] for it in result["items"]}
    assert statuses.pop("title") == "missing"
    assert set(statuses.values()) == {"pass"}, [i for i in result["items"] if i["status"] != "pass"]
    nodes = [i for i in result["items"] if i["kind"] == "node"]
    assert len(nodes) == 16
    # The crest became a break, and the block across the split segment was checked.
    crest = [b for b in result["blocks"] if b["name"] == "CHARLIE ST" and len(b["spans"]) == 2]
    assert crest and crest[0]["status"] == "pass"
    split = [b for b in result["blocks"] if len(b["segments"]) == 2]
    assert split and split[0]["status"] == "pass"


def test_a_misread_elevation_is_flagged_then_fixed_in_review(tmp_path):
    def misread(table):
        for cid, (text, rot) in table.items():
            if text == "155":  # node (1, 1)
                table[cid] = ("185", rot)

    s, w = run_until_check(tmp_path, table_edit=misread)
    result = w.read_step(SHEET, "check")
    bad = [i for i in result["items"] if i["kind"] == "node" and i["value"] == 185.0]
    assert bad and bad[0]["status"] == "flag"
    grades_flagged = [i for i in result["items"] if i["kind"] == "grade" and i["status"] == "flag"]
    assert len(grades_flagged) >= 3  # every block touching the node disagrees

    state = review.State(w, SHEET, "tester")
    state.decide({"id": bad[0]["id"], "action": "correct", "value": 155, "ms": 4000})
    after = {i["id"]: i for i in state.result["items"]}
    assert after[bad[0]["id"]]["status"] == "pass"
    assert all(after[i["id"]]["status"] == "pass" for i in grades_flagged)
    st = review.stats(w, SHEET)
    assert st["corrections"] == 1 and st["corrections_on_passed"] == 0


def test_review_server_export_and_dataset(tmp_path):
    s, w = run_until_check(tmp_path)
    state = review.State(w, SHEET, "tester")
    server = review.ThreadingHTTPServer(("127.0.0.1", 0), review.make_handler(state))
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req).read())

    try:
        page = urllib.request.urlopen(base + "/").read().decode()
        assert "dpw-digitize review" in page
        payload = json.loads(urllib.request.urlopen(base + "/api/state").read())
        assert payload["queue"][0]["id"] == "title"
        assert payload["bulk_allowed"] is False  # sheet 901 before 011 and 090 are reviewed
        crop = payload["queue"][1]["crop"]
        assert urllib.request.urlopen(f"{base}/file?p={crop}").read()[:4] == b"\x89PNG"
        payload = post("/api/decide", {"id": "title", "action": "correct", "value": "Aug 1983", "ms": 3000})
        for it in payload["queue"]:
            if not it["decision"]:
                payload = post("/api/decide", {"id": it["id"], "action": "accept", "ms": 1500})
        assert payload["stats"]["complete"] is True
        assert payload["stats"]["minutes"] > 0
    finally:
        server.shutdown()

    out = tmp_path / "out"
    manifest = export.export(w, out)
    assert manifest["counts"]["nodes.csv"] == 16
    assert manifest["sheets"][SHEET]["review"]["complete"] is True
    rows = {name: list(csv.DictReader(open(out / name))) for name in export.FILES}
    assert len(rows["breaks.csv"]) == 1 and rows["breaks.csv"][0]["kind"] == "crest"
    assert float(rows["breaks.csv"][0]["elev_ft"]) == synth.CREST["elev"]
    assert rows["sheets.csv"][0]["revised"] == "Aug 1983"
    # Two printed grades on the crest block's segment, numbered by span.
    crest_seg = rows["breaks.csv"][0]["cnn"]
    spans = sorted(r["span"] for r in rows["grades.csv"] if r["cnn"] == crest_seg)
    assert spans == ["0", "1"]
    assert {r["kind"] for r in rows["widths.csv"]} == {"printed"}


def test_bulk_accept_rule(tmp_path):
    s, w = run_until_check(tmp_path)
    assert review.bulk_allowed(w, "011")[0] is False
    assert "not fully reviewed" in review.bulk_allowed(w, SHEET)[1]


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


def test_report_answer_key_and_auto_export(tmp_path):
    from dpw_digitize import report

    def misread(table):
        cid = next(k for k, v in table.items() if k.startswith("c"))
        table[cid] = "999"

    s, w = run_until_check(tmp_path, table_edit=misread)
    data = report.write(w, SHEET)
    assert data["stopped_at"] is None
    assert data["georef"]["status"] == "ok"
    assert data["detect"]["found"]["circle"] >= 16
    assert data["attach"]["nodes"] == 16
    assert data["check"]["flag"] >= 1 and data["check"]["pass"] > 0
    assert any(u["value_read"] == 999.0 for u in data["unresolved"])
    assert (w.sheet_dir(SHEET) / "report.html").exists()
    md = report.summary_markdown([data])
    assert f"| {SHEET} | ok" in md
    assert "Most common flag reasons" in md

    key = report.answer_key(w, SHEET)
    rows = list(csv.DictReader(key.open()))
    assert {r["correct_value"] for r in rows} == {""}
    assert any(r["value_read"] == "999.0" and r["status"] == "flag" for r in rows)

    out = tmp_path / "out"
    manifest = export.export(w, out, auto=True)
    assert manifest["mode"].startswith("auto")
    nodes = list(csv.DictReader((out / "nodes.csv").open()))
    assert nodes and all(n["reviewed_by"] == "auto-check" for n in nodes)
    assert "999.0" not in {n["elev_ft"] for n in nodes}  # the flagged misread is left out
    # Without --auto, an unreviewed sheet is not exported at all.
    assert export.export(w, tmp_path / "out2")["not_exported"] == [SHEET]
