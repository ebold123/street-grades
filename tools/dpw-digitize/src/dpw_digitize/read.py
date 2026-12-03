"""read: OCR each candidate crop with two independent open-source engines.

OpenCV finds the numbers but can't read them. Two engines read each crop:

  - RapidOCR: PaddleOCR's recognition model on ONNX Runtime (CPU). It reads the
    hand lettering well and is the primary engine.
  - Tesseract (through pytesseract), single-line mode with a digits-and-symbols
    whitelist. Weaker on handwriting, but independent of RapidOCR, so when the two
    agree the reading is very likely right.

Each crop is tried in four orientations. A reading only counts if it matches the
pattern for its kind (elevations are 2-3 digits; grades need a % sign or two
decimals; dimensions need a foot mark or two decimals). Every engine's reading is
kept in read.json as a candidate; the combined result records whether they agree.

If Tesseract is missing or fails partway through a sheet, the step carries on with
RapidOCR alone and records why in read.json; those readings have nothing to be
compared against, so their "agree" is null. If RapidOCR fails, the step stops.

Results are cached in <work>/ocr-cache/ by crop hash, rotation and engine version,
so re-runs only read new crops.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import cv2
import numpy as np

from .work import Work, log, read_json, write_json

ROTATIONS = (0, 180, 90, 270)


class Engine(Protocol):
    name: str
    version: str

    def read(self, image: np.ndarray) -> list[tuple[str, float]]: ...


class RapidEngine:
    """RapidOCR recognition only (no text detection: each crop is one label)."""

    name = "rapidocr"

    def __init__(self):
        import importlib.metadata as md

        from rapidocr import RapidOCR  # imported here so tests need not load the model

        self._ocr = RapidOCR(params={"Global.log_level": "error"})
        self.version = f"rapidocr {md.version('rapidocr')} / onnxruntime {md.version('onnxruntime')}"
        self.language_correction = "n/a"

    def read(self, image: np.ndarray) -> list[tuple[str, float]]:
        result = self._ocr(image, use_det=False, use_cls=False, use_rec=True)
        return [(str(t), float(s)) for t, s in zip(result.txts or (), result.scores or ()) if str(t).strip()]


class TesseractEngine:
    """Tesseract in single-line mode, restricted to the characters labels use."""

    name = "tesseract"
    # No apostrophe here: pytesseract splits the config with shlex. Widths still parse
    # from their two decimals.
    CONFIG = "--psm 7 -c tessedit_char_whitelist=0123456789.%"

    def __init__(self):
        import pytesseract

        self._tess = pytesseract
        self.version = f"tesseract {pytesseract.get_tesseract_version()}"  # raises if not installed
        self.language_correction = "off (whitelist)"

    def read(self, image: np.ndarray) -> list[tuple[str, float]]:
        padded = cv2.copyMakeBorder(image, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
        data = self._tess.image_to_data(padded, config=self.CONFIG, output_type=self._tess.Output.DICT)
        words = [(w, float(c)) for w, c in zip(data["text"], data["conf"]) if str(w).strip() and float(c) >= 0]
        if not words:
            return []
        text = "".join(w for w, _ in words)
        return [(text, min(c for _, c in words) / 100.0)]


class FakeEngine:
    """Test engine: {crop id: text or (text, rotation)}; answers only at that rotation."""

    def __init__(self, table: dict, name: str = "fake", conf: float = 0.99):
        self.table = table
        self.name = name
        self.version = "test"
        self.conf = conf
        self.language_correction = "n/a"
        self.current_id: str | None = None
        self.current_rotation = 0

    def read(self, image: np.ndarray) -> list[tuple[str, float]]:
        entry = self.table.get(self.current_id)
        if entry is None:
            return []
        text, rotation = entry if isinstance(entry, tuple) else (entry, 0)
        return [(text, self.conf)] if self.current_rotation == rotation else []


# --- parsing -------------------------------------------------------------

ELEV_RE = re.compile(r"^\(?(\d{1,3}(?:\.\d{1,2})?)\)?$")
GRADE_RE = re.compile(r"^(\d{1,2}(?:\.\d{1,2})?)\s*%$|^(\d{1,2}\.\d{2})$")
MAX_GRADE_NO_SIGN = 40.0  # "68.75" with no % or foot mark is a width, not a grade
FEET_RE = re.compile(r"^(\d{1,3}(?:\.\d{1,2})?)\s*['’′]$|^(\d{2,3}\.\d{2})$")
SEE_RE = re.compile(r"\bSEE\b|\bQ\s*-\s*\d", re.I)
CENTER_RE = re.compile(r"CENTER|BLOCK", re.I)


def normalize(text: str) -> str:
    t = text.strip()
    t = re.sub(r"[°ºo0O]\s*/\s*[o0O°º]", "%", t)  # "%" often reads as "°/o" or "o/o"
    t = t.replace("‘", "'").replace("’", "'").replace("′", "'").replace("`", "'").replace('"', "'")
    t = t.replace(",", ".")
    if re.fullmatch(r"[\dOoIl|SB.\s%'()]+", t):  # looks numeric: fix common confusions
        t = t.translate(str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1", "S": "5", "B": "8"}))
        t = re.sub(r"(?<=\d)\s+(?=[\d.])|(?<=\.)\s+(?=\d)", "", t)
    return t


def parse(text: str, kind: str) -> tuple[str, float | str | None]:
    """Return (label kind, value). label kind: elevation, grade, feet, see, center, none."""
    t = normalize(text)
    if kind in ("circle", "box"):
        m = ELEV_RE.match(t)
        return ("elevation", float(m.group(1))) if m else ("none", None)
    if SEE_RE.search(t):
        return "see", re.sub(r"\s+", " ", t.upper()).strip()
    m = GRADE_RE.match(t)
    if m and (m.group(1) or float(m.group(2)) < MAX_GRADE_NO_SIGN):
        return "grade", float(m.group(1) or m.group(2))
    m = FEET_RE.match(t)
    if m:
        return "feet", float(m.group(1) or m.group(2))
    if CENTER_RE.search(t):
        return "center", None
    return "none", None


@dataclass
class Reading:
    engine: str
    rotation: int
    raw: str
    conf: float
    label: str
    value: float | str | None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def rotate(image: np.ndarray, rotation: int) -> np.ndarray:
    return {0: image, 90: cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE),
            180: cv2.rotate(image, cv2.ROTATE_180),
            270: cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)}[rotation]


def read_crop(image: np.ndarray, kind: str, engine, cache_dir: Path, crop_id: str | None = None) -> Reading | None:
    """Best pattern-matching reading over the four orientations for one engine."""
    digest = hashlib.sha256(image.tobytes() + str(image.shape).encode()).hexdigest()[:24]
    best: Reading | None = None
    for rotation in ROTATIONS:
        key = f"{digest}-{rotation}-{engine.name}-{_slug(engine.version)}"
        path = cache_dir / key[:2] / f"{key}.json"
        if path.exists():
            results = read_json(path)
        else:
            if isinstance(engine, FakeEngine):
                engine.current_id, engine.current_rotation = crop_id, rotation
            results = engine.read(rotate(image, rotation))
            write_json(path, results)
        for raw, conf in results:
            label, value = parse(raw, kind)
            if label == "none":
                continue
            reading = Reading(engine.name, rotation, raw, float(conf), label, value)
            if best is None or _rank(reading) > _rank(best):
                best = reading
        # Text runs along the street, so 0 or 180 usually wins; skip the quarter turns
        # once a confident reading is in hand.
        if best and best.conf >= 0.8 and rotation == 180 and kind == "text" and best.label != "feet":
            break
    return best


def _rank(r: Reading) -> tuple:
    strength = {"grade": 3, "elevation": 3, "feet": 3, "see": 2, "center": 1}.get(r.label, 0)
    return (strength, r.conf)


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9.]+", "_", text)


def combine(readings: list[Reading | None]) -> dict:
    """Merge the per-engine readings into one result with a confidence.

    agree is True when every engine that ran read the same value, False when two
    engines read different values, and None when only one engine produced a reading
    (or only one engine ran): then there is nothing to compare it against.
    """
    found = [r for r in readings if r is not None]
    if not found:
        return {"label": "none", "value": None, "confidence": 0.0, "agree": None, "readings": []}
    values = {(r.label, r.value) for r in found}
    best = max(found, key=_rank)
    if len(found) == 1:
        agree = None
        confidence = best.conf if len(readings) == 1 else best.conf * 0.8
    elif len(values) == 1:
        agree = True
        confidence = max(r.conf for r in found)
    else:
        agree = False
        confidence = best.conf * 0.5
    return {
        "label": best.label,
        "value": best.value,
        "rotation": best.rotation,
        "confidence": round(confidence, 3),
        "agree": agree,
        "readings": [r.as_dict() for r in found],
    }


def default_engines() -> tuple[list, dict[str, str]]:
    """RapidOCR, plus Tesseract when it is installed.

    Returns (engines, problems): problems maps an engine name to why it was left out.
    RapidOCR is required; without it the step cannot read anything.
    """
    engines = [RapidEngine()]
    problems: dict[str, str] = {}
    try:
        engines.append(TesseractEngine())
    except Exception as err:  # e.g. the tesseract binary is not installed
        problems["tesseract"] = f"unavailable: {type(err).__name__}: {err}"
        log(f"read: Tesseract unavailable ({err}); reading with RapidOCR only")
    return engines, problems


def run(work: Work, sheet: str, engines: list | None = None) -> str:
    detect = work.read_step(sheet, "detect")
    problems: dict[str, str] = {}
    if engines is None:
        engines, problems = default_engines()
    primary = engines[0]
    active = list(engines)
    out = []
    for cand in detect["candidates"]:
        image = cv2.imread(str(work.sheet_dir(sheet) / cand["crop"]), cv2.IMREAD_GRAYSCALE)
        if image is None:
            out.append({"id": cand["id"], "label": "none", "value": None, "confidence": 0.0, "readings": []})
            continue
        readings = []
        for engine in list(active):
            try:
                readings.append(read_crop(image, cand["kind"], engine, work.ocr_cache, cand["id"]))
            except Exception as err:
                if engine is primary:
                    raise  # nothing left to read with
                # A secondary engine failing mid-sheet: drop it and carry on with the rest.
                active.remove(engine)
                problems[engine.name] = f"failed at crop {cand['id']}: {type(err).__name__}: {err}"
                log(f"read {sheet}: {engine.name} failed ({err}); continuing without it")
        out.append({"id": cand["id"], **combine(readings)})
    engine_info = [
        {"name": e.name, "version": e.version,
         "language_correction": getattr(e, "language_correction", "unknown"),
         "status": problems.get(e.name, "ok")}
        for e in engines
    ]
    engine_info += [{"name": name, "status": why} for name, why in problems.items()
                    if name not in {e.name for e in engines}]
    work.write_step(sheet, "read", {"engines": engine_info, "results": out})
    n_read = sum(1 for r in out if r["label"] != "none")
    n_dis = sum(1 for r in out if r.get("agree") is False)
    note = f"; {', '.join(f'{k} {v}' for k, v in problems.items())}" if problems else ""
    return f"{n_read}/{len(out)} crops read, {n_dis} with disagreeing engines{note}"


def results_by_id(work: Work, sheet: str) -> dict[str, dict]:
    return {r["id"]: r for r in work.read_step(sheet, "read")["results"]}


def dumps(obj) -> str:  # small helper for debugging in a REPL
    return json.dumps(obj, indent=1)
