"""read: OCR each candidate crop with Apple's Vision framework (through ocrmac).

OpenCV finds the numbers but can't read them. Vision reads each crop on-device in
two modes, "accurate" and LiveText, with language correction off where the
installed ocrmac allows it. Each crop is tried in four orientations. A reading only
counts if it matches the pattern for its kind (elevations are 2-3 digits; grades
need a % sign or two decimals; dimensions need a foot mark or two decimals).
When the two modes disagree, both are kept and the confidence drops.

If LiveText can't start (it needs macOS 14) or fails partway through a sheet, the
step carries on with the accurate mode alone and records why in read.json; those
readings have nothing to be compared against, so their "agree" is null. If the
accurate mode fails, the step stops.

Results are cached in ~/dpw-work/ocr-cache/ by crop hash, rotation and engine
version, so re-runs only read new crops.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import platform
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


class VisionEngine:
    """Apple Vision via ocrmac. mode: 'accurate' (Vision framework) or 'livetext'."""

    def __init__(self, mode: str):
        if platform.system() != "Darwin":
            raise RuntimeError("the read step needs macOS (Apple's Vision framework)")
        try:
            from ocrmac import ocrmac  # type: ignore
        except ImportError as err:  # pragma: no cover - macOS only
            raise RuntimeError("ocrmac is not installed; run 'uv sync' on macOS") from err
        import importlib.metadata as md

        self._ocrmac = ocrmac
        self.mode = mode
        self.name = f"vision-{mode}"
        self.version = f"ocrmac {md.version('ocrmac')} / macOS {platform.mac_ver()[0]}"
        params = inspect.signature(ocrmac.OCR.__init__).parameters
        self._kwargs: dict = {"language_preference": ["en-US"]}
        if mode == "livetext":
            self._kwargs["framework"] = "livetext"
        else:
            self._kwargs["recognition_level"] = "accurate"
            if "framework" in params:
                self._kwargs["framework"] = "vision"
        self.language_correction = "on (not configurable in this ocrmac version)"
        for key in ("use_language_correction", "language_correction", "uses_language_correction"):
            if key in params:
                self._kwargs[key] = False
                self.language_correction = "off"
                break
        self._kwargs = {k: v for k, v in self._kwargs.items() if k in params}

    def read(self, image: np.ndarray) -> list[tuple[str, float]]:  # pragma: no cover - macOS only
        from PIL import Image

        pil = Image.fromarray(image).convert("RGB")
        results = self._ocrmac.OCR(pil, **self._kwargs).recognize()
        return [(str(r[0]), float(r[1])) for r in results]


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
    if m:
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


def combine(readings: list[Reading]) -> dict:
    """Merge the per-engine readings into one result with a confidence."""
    found = [r for r in readings if r is not None]
    if not found:
        return {"label": "none", "value": None, "confidence": 0.0, "agree": None, "readings": []}
    values = {(r.label, r.value) for r in found}
    best = max(found, key=_rank)
    if len(readings) == 1:
        # Only one engine ran (LiveText unavailable): nothing to compare against.
        agree = None
        confidence = best.conf
    else:
        agree = len(values) == 1 and len(found) == len(readings)
        confidence = min(r.conf for r in found) if agree else best.conf * 0.5
    return {
        "label": best.label,
        "value": best.value,
        "rotation": best.rotation,
        "confidence": round(confidence, 3),
        "agree": agree,
        "readings": [r.as_dict() for r in found],
    }


def default_engines() -> tuple[list, dict[str, str]]:
    """Vision's accurate mode, plus LiveText when it can start.

    Returns (engines, problems): problems maps an engine name to why it was left out.
    The accurate mode is required; without it the step cannot read anything.
    """
    engines = [VisionEngine("accurate")]
    problems: dict[str, str] = {}
    try:
        engines.append(VisionEngine("livetext"))
    except Exception as err:  # e.g. macOS older than 14, or an ocrmac without LiveText
        problems["vision-livetext"] = f"unavailable: {type(err).__name__}: {err}"
        log(f"read: LiveText unavailable ({err}); reading with Vision's accurate mode only")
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
