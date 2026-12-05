import math

import pytest

from dpw_digitize.blocks import make_profile, setback
from dpw_digitize.read import combine, normalize, parse, Reading
from dpw_digitize.attach import _assign_ticks, classify_feet
from dpw_digitize.work import sheet_slug


@pytest.mark.parametrize(
    "text, kind, expected",
    [
        ("4.85%", "text", ("grade", 4.85)),
        ("31.52 %", "text", ("grade", 31.52)),
        ("4.85°/o", "text", ("grade", 4.85)),
        ("8%", "text", ("grade", 8.0)),
        ("12.61", "text", ("grade", 12.61)),
        ("68.75'", "text", ("feet", 68.75)),
        ("70’", "text", ("feet", 70.0)),
        ("300'", "text", ("feet", 300.0)),
        ("See Q-16-60", "text", ("see", "SEE Q-16-60")),
        ("CENTER", "text", ("center", None)),
        ("LOMBARD", "text", ("none", None)),
        ("280", "circle", ("elevation", 280.0)),
        ("2O5", "circle", ("elevation", 205.0)),
        ("(217.5)", "box", ("elevation", 217.5)),
        ("2175.5", "box", ("none", None)),
        ("4.85%", "circle", ("none", None)),
    ],
)
def test_parse(text, kind, expected):
    assert parse(text, kind) == expected


def test_normalize_fixes_confusions_only_in_numbers():
    assert normalize("l2.6l%") == "12.61%"
    assert normalize("SEE Q-9-1") == "SEE Q-9-1"


def test_filbert_profile_matches_sheet_011():
    """Filbert St, Hyde (280) to Leavenworth (205) with a centre-block crest at 270.

    Centreline 481.25 ft, both cross streets 68.75 ft wide: 412.5 ft between property
    lines, so each half is 206.25 ft and the printed grades are 4.85% and 31.52%.
    """
    sb = setback(68.75, 90)
    assert sb == pytest.approx(34.375)
    graded = 481.25 - 2 * sb
    profile = make_profile(280, 205, [(sb + graded / 2, 270)], sb, sb, 481.25)
    assert profile.graded_length == pytest.approx(412.5)
    grades = [100 * abs(z1 - z0) / (s1 - s0) for s0, s1, z0, z1 in profile.spans()]
    assert [round(g, 2) for g in grades] == [4.85, 31.52]


def test_setback_corrects_for_skew():
    assert setback(60, 90) == pytest.approx(30)
    assert setback(60, 60) == pytest.approx(30 / math.sin(math.radians(60)))


def test_classify_feet():
    assert classify_feet(68.75, 90, 3.0) == "width"
    assert classify_feet(15.0, 270, 30.0) == "sidewalk"
    assert classify_feet(300.0, 0, 0.0) == "station"
    assert classify_feet(20.0, 90, 2.0) == "width"  # a narrow alley, centred


def test_combine_lowers_confidence_on_disagreement():
    a = Reading("a", 0, "280", 0.9, "elevation", 280.0)
    b = Reading("b", 0, "230", 0.95, "elevation", 230.0)
    merged = combine([a, b])
    assert merged["agree"] is False
    assert merged["value"] == 230.0
    assert merged["confidence"] == pytest.approx(0.475)
    same = combine([a, Reading("b", 0, "280", 0.8, "elevation", 280.0)])
    assert same["agree"] is True and same["confidence"] == pytest.approx(0.9)
    alone = combine([a, None])  # the second engine read nothing
    assert alone["agree"] is None and alone["confidence"] == pytest.approx(0.72)


def test_sheet_slug():
    assert sheet_slug("11") == "011"
    assert sheet_slug("090") == "090"
    assert sheet_slug("Golden Gate Park") == "Golden_Gate_Park"


def test_combine_with_one_engine_has_nothing_to_compare():
    merged = combine([Reading("rapidocr", 0, "280", 0.9, "elevation", 280.0)])
    assert merged["agree"] is None
    assert merged["confidence"] == pytest.approx(0.9)


def test_default_engines_drops_tesseract_but_requires_rapidocr(monkeypatch):
    from dpw_digitize import read as read_mod

    class Rapid:
        name, version = "rapidocr", "test"

    class NoTesseract:
        def __init__(self):
            raise RuntimeError("tesseract is not installed or it's not in your PATH")

    monkeypatch.setattr(read_mod, "RapidEngine", Rapid)
    monkeypatch.setattr(read_mod, "TesseractEngine", NoTesseract)
    engines, problems = read_mod.default_engines()
    assert [e.name for e in engines] == ["rapidocr"]
    assert problems["tesseract"].startswith("unavailable")

    class NoRapid:
        def __init__(self):
            raise RuntimeError("model missing")

    monkeypatch.setattr(read_mod, "RapidEngine", NoRapid)
    with pytest.raises(RuntimeError):
        read_mod.default_engines()


def test_unsigned_two_decimal_numbers_over_40_are_widths():
    assert parse("31.52", "text") == ("grade", 31.52)
    assert parse("69.17", "text") == ("feet", 69.17)
    assert parse("68.75%", "text") == ("grade", 68.75)  # a % sign is taken at its word

def test_reason_kind_groups_flag_reasons():
    from dpw_digitize.report import reason_kind

    assert reason_kind("printed 4.85% but elevations give 5.10%") == "printed #% but elevations give #%"
    assert reason_kind("FILBERT ST block 31.52% vs computed 30.10%") == "<street> block #% vs computed #%"
    assert reason_kind("FILBERT ST: printed and computed grades disagree") == "<street>: printed and computed grades disagree"
    assert reason_kind("+12 ft from the terrain model (after a -11 ft datum offset)") == "# ft from the terrain model (after a # ft datum offset)"


def test_right_of_way_width_from_polygon():
    from dpw_digitize.rowpoly import width_from_polygon

    # A 400 x 68.75 ft rectangle.
    w, aspect = width_from_polygon(400 * 68.75, 2 * (400 + 68.75))
    assert w == pytest.approx(68.75, abs=0.01) and aspect > 5
    # Real polygons from DataSF: an 82.5 ft street, and a nearly square one (skipped).
    assert width_from_polygon(13217.2995945, 485.42070171)[0] == pytest.approx(82.5, abs=0.5)
    assert width_from_polygon(4588.56532364, 270.981736284)[0] is None


def test_overrides_parse_and_match():
    from dpw_digitize import overrides as ov

    entries = ov.parse({"11": [
        {"node": 5, "elev_ft": 233, "reason": "misread"},
        {"segment": 7, "grade_pct": 31.52, "near_station_ft": 150, "reason": "decimal lost"},
        {"segment": 7, "drop": True, "reason": "revised"},
        {"control_points": [{"px": [1, 2], "cnn": 5}, {"px": [3, 4], "cnn": 6}, {"px": [5, 6], "cnn": 8}],
         "reason": "few circles"},
    ]})
    assert [e.kind for e in entries] == ["node", "grade", "drop", "control_points"]
    assert entries[0].sheet == "011"
    assert ov.matches(entries[0], {"kind": "node", "node": 5})
    assert not ov.matches(entries[0], {"kind": "node", "node": 6})
    assert ov.matches(entries[1], {"kind": "grade", "segment": 7, "station_ft": 170})
    assert not ov.matches(entries[1], {"kind": "grade", "segment": 7, "station_ft": 300})
    assert ov.matches(entries[2], {"kind": "width", "segment": 7, "station_ft": 10})
    assert ov.control_points(entries, "011")[0]["cnn"] == 5
    for bad in ({"node": 5, "elev_ft": 1},  # no reason
                {"segment": 7, "elev_ft": 1, "reason": "x"},  # elev_ft needs a node
                {"node": 5, "elev_ft": 1, "grade_pct": 2, "reason": "x"}):  # two values
        with pytest.raises(ov.OverrideError):
            ov.parse({"011": [bad]})


def test_each_tick_takes_one_boxed_break():
    breaks = [
        {"source": "box", "segment": 1, "station_ft": 100.0, "tick_station": None},
        {"source": "box", "segment": 1, "station_ft": 130.0, "tick_station": None},
        {"source": "box", "segment": 1, "station_ft": 190.0, "tick_station": None},
        {"source": "circle", "segment": 1, "station_ft": 101.0, "tick_station": None},
    ]
    _assign_ticks(breaks, {1: [105.0, 200.0]})
    assert [b["tick_station"] for b in breaks] == [105.0, None, 200.0, None]
