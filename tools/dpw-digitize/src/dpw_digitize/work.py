"""Workspace layout, per-step JSON files, and running steps over sheets.

Everything lives under ~/dpw-work/ (override with --work or DPW_WORK):

    index/keymap_2227.geojson   sheet polygons in CA State Plane III, US ft
    index/keymap_4326.geojson   the same in lon/lat
    index/index.json            per sheet: TIFF url, Last-Modified, bytes
    tif/NNN_gm.tif              mirrored grade sheets
    cnn/streets.geojson         DataSF CNN snapshot (lon/lat)
    cnn/snapshot.json           snapshot date and counts
    ocr-cache/                  readings keyed by crop hash and engine version
    dem-cache/                  terrain tiles for the DEM check
    sheets/NNN/<step>.json      one JSON per step; crops/ holds detected crops
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

STEPS = ["mirror", "prep", "georef", "detect", "read", "attach", "check"]


def default_work_dir() -> Path:
    return Path(os.environ.get("DPW_WORK", "~/dpw-work")).expanduser()


@dataclass(frozen=True)
class Work:
    root: Path

    @property
    def index_dir(self) -> Path:
        return self.root / "index"

    @property
    def tif_dir(self) -> Path:
        return self.root / "tif"

    @property
    def cnn_dir(self) -> Path:
        return self.root / "cnn"

    @property
    def ocr_cache(self) -> Path:
        return self.root / "ocr-cache"

    @property
    def dem_cache(self) -> Path:
        return self.root / "dem-cache"

    def sheet_dir(self, sheet: str) -> Path:
        return self.root / "sheets" / sheet_slug(sheet)

    def tif_path(self, sheet: str) -> Path:
        return self.tif_dir / f"{sheet_slug(sheet)}_gm.tif"

    def step_path(self, sheet: str, step: str) -> Path:
        return self.sheet_dir(sheet) / f"{step}.json"

    def has_step(self, sheet: str, step: str) -> bool:
        return self.step_path(sheet, step).exists()

    def read_step(self, sheet: str, step: str) -> dict:
        path = self.step_path(sheet, step)
        if not path.exists():
            raise StepMissing(f"sheet {sheet}: run '{step}' first ({path} not found)")
        return json.loads(path.read_text())

    def write_step(self, sheet: str, step: str, data: dict) -> Path:
        data = {"step": step, "sheet": sheet, "written_at": now_iso(), **data}
        return write_json(self.step_path(sheet, step), data)

    def sheets_with(self, step: str) -> list[str]:
        root = self.root / "sheets"
        if not root.exists():
            return []
        return sorted(p.name for p in root.iterdir() if (p / f"{step}.json").exists())


class StepMissing(RuntimeError):
    pass


def sheet_slug(sheet: str) -> str:
    """'11' -> '011'; names such as 'Golden Gate Park' keep their words."""
    sheet = str(sheet).strip()
    if sheet.isdigit():
        return sheet.zfill(3)
    return re.sub(r"[^A-Za-z0-9]+", "_", sheet).strip("_")


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=_json_default))
    tmp.replace(path)
    return path


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text())


def _json_default(value: Any) -> Any:
    try:
        import numpy as np

        if isinstance(value, np.generic):
            return value.item()
        if isinstance(value, np.ndarray):
            return value.tolist()
    except ImportError:  # pragma: no cover
        pass
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"not JSON serializable: {type(value)}")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def run_sheets(
    step: str,
    func: Callable[[Work, str], str],
    work: Work,
    sheets: list[str],
    *,
    force: bool = False,
    jobs: int | None = None,
) -> dict[str, str]:
    """Run func(work, sheet) for each sheet, one process per core.

    Sheets whose step JSON already exists are skipped unless force is set.
    Returns sheet -> short status. A failing sheet is reported and the rest go on.
    """
    todo = [s for s in sheets if force or not work.has_step(s, step)]
    results = {s: "skipped (done; use --force)" for s in sheets if s not in todo}
    if not todo:
        return results
    jobs = jobs or os.cpu_count() or 1
    if jobs == 1 or len(todo) == 1:
        for sheet in todo:
            results[sheet] = _safe(func, work, sheet)
        return results
    with ProcessPoolExecutor(max_workers=min(jobs, len(todo))) as pool:
        futures = {pool.submit(_safe, func, work, s): s for s in todo}
        for future in as_completed(futures):
            results[futures[future]] = future.result()
    return results


def _safe(func: Callable[[Work, str], str], work: Work, sheet: str) -> str:
    try:
        return func(work, sheet) or "ok"
    except StepMissing as err:
        return f"error: {err}"
    except Exception as err:  # keep the batch going; the traceback goes to stderr
        traceback.print_exc()
        return f"error: {type(err).__name__}: {err}"
