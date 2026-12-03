"""dpw-digitize command line. Each step reads the previous step's JSON and writes its own.

    dpw-digitize run 011 090       mirror, then prep through check, for those sheets
    dpw-digitize review 011        review one sheet in the browser
    dpw-digitize export            write data/sf-dpw/ for fully reviewed sheets
    dpw-digitize status            what has run, per sheet
"""

from __future__ import annotations

import getpass
from pathlib import Path
from typing import Annotated, Optional

import typer

from . import attach, check, detect, georef, prep, read
from . import export as export_step
from . import mirror as mirror_step
from . import review as review_step
from .work import STEPS, Work, default_work_dir, log, run_sheets, sheet_slug

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)

Sheets = Annotated[Optional[list[str]], typer.Argument(help="Sheet numbers, e.g. 011 090. Default: all done by the previous step.")]
Force = Annotated[bool, typer.Option("--force", help="Redo sheets that already have this step's output.")]
WorkOpt = Annotated[Path, typer.Option("--work", help="Working folder.", envvar="DPW_WORK")]
Jobs = Annotated[Optional[int], typer.Option("--jobs", help="Parallel processes (default: one per core).")]

STEP_FUNCS = {"prep": prep.run, "georef": georef.run, "detect": detect.run, "read": read.run,
              "attach": attach.run, "check": check.run}
PREVIOUS = {"prep": None, "georef": "prep", "detect": "georef", "read": "detect", "attach": "read", "check": "attach"}


def _work(path: Path) -> Work:
    return Work(path.expanduser())


def _sheets(work: Work, step: str, sheets: list[str] | None) -> list[str]:
    if sheets:
        return [sheet_slug(s) for s in sheets]
    prev = PREVIOUS.get(step)
    if prev is None:
        return sorted(p.name.replace("_gm.tif", "") for p in work.tif_dir.glob("*_gm.tif"))
    return work.sheets_with(prev)


def _report(step: str, results: dict[str, str]) -> None:
    for sheet, msg in sorted(results.items()):
        typer.echo(f"{step:7} {sheet}: {msg}")


def _step(step: str, work: Work, sheets: list[str] | None, force: bool, jobs: int | None) -> dict[str, str]:
    targets = _sheets(work, step, sheets)
    if not targets:
        typer.echo(f"{step}: no sheets to process")
        return {}
    # Vision runs in-process on macOS and the reader keeps no state worth sharing,
    # but OCR is the slow step, so it parallelises too.
    results = run_sheets(step, STEP_FUNCS[step], work, targets, force=force, jobs=jobs)
    _report(step, results)
    return results


@app.command()
def mirror(sheets: Sheets = None, force: Force = False, work: WorkOpt = default_work_dir(),
           delay: Annotated[float, typer.Option(help="Seconds between TIFF downloads.")] = 1.0):
    """Download the sheet index, the grade-sheet TIFFs (all of them unless sheets are given) and a CNN snapshot."""
    mirror_step.mirror(_work(work), force=force, sheets=sheets, delay=delay)


def _make(step: str):
    def command(sheets: Sheets = None, force: Force = False, work: WorkOpt = default_work_dir(), jobs: Jobs = None):
        _step(step, _work(work), sheets, force, jobs)

    command.__name__ = step
    command.__doc__ = STEP_HELP[step]
    return command


STEP_HELP = {
    "prep": "Decode, remove specks, find the frame and title block, save a 1:8 preview.",
    "georef": "Fit each sheet to State Plane feet from its intersection circles.",
    "detect": "Find circles, boxes, labels and break ticks; save crops.",
    "read": "OCR every crop with Apple's Vision framework (macOS only).",
    "attach": "Tie readings to CNN nodes and segments.",
    "check": "Check every value and build the review queue.",
}


for _name in STEP_FUNCS:
    app.command(name=_name)(_make(_name))


@app.command()
def run(sheets: Sheets = None, force: Force = False, work: WorkOpt = default_work_dir(), jobs: Jobs = None,
        skip_mirror: Annotated[bool, typer.Option("--skip-mirror", help="Use what is already mirrored.")] = False):
    """Run mirror through check. With sheets given, only those are processed (the index and CNN are still fetched)."""
    w = _work(work)
    if not skip_mirror:
        mirror_step.mirror(w, force=False, sheets=sheets)
    targets = [sheet_slug(s) for s in sheets] if sheets else None
    for step in STEPS[1:]:
        results = _step(step, w, targets, force, jobs)
        failed = [s for s, msg in results.items() if msg.startswith("error") or msg.startswith("georef_failed")]
        if failed:
            log(f"{step}: {', '.join(failed)} stopped here; the rest go on")
        targets = [s for s in (targets or results.keys()) if s not in failed]
        if not targets:
            break
    typer.echo("Next: dpw-digitize review <sheet>  (sheets that failed georef are reviewed too)")


@app.command()
def review(sheet: str, work: WorkOpt = default_work_dir(),
           port: Annotated[int, typer.Option(help="Local port.")] = 8765,
           reviewer: Annotated[str, typer.Option(help="Name saved with each decision.")] = getpass.getuser(),
           no_browser: Annotated[bool, typer.Option("--no-browser")] = False):
    """Review one sheet in a local page."""
    review_step.serve(_work(work), sheet_slug(sheet), port=port, reviewer=reviewer, open_browser=not no_browser)


@app.command()
def export(work: WorkOpt = default_work_dir(),
           out: Annotated[Optional[Path], typer.Option(help="Output folder (default: data/sf-dpw at the repo root).")] = None):
    """Write the curated CSVs and MANIFEST.json for fully reviewed sheets."""
    export_step.export(_work(work), out)


@app.command()
def status(work: WorkOpt = default_work_dir()):
    """Show which steps have run for each sheet, and review progress."""
    w = _work(work)
    sheets = sorted(set(w.sheets_with("prep")) | {p.name.replace("_gm.tif", "") for p in w.tif_dir.glob("*_gm.tif")})
    typer.echo(f"{'sheet':8}" + "".join(f"{s:8}" for s in STEPS[1:]) + "review")
    for s in sheets:
        cells = "".join(f"{('yes' if w.has_step(s, st) else '-'):8}" for st in STEPS[1:])
        rv = ""
        if w.has_step(s, "georef") and w.read_step(s, "georef")["status"] != "ok":
            rv = "georef_failed"
        elif w.has_step(s, "check"):
            st = review_step.stats(w, s)
            rv = "complete" if st["complete"] else f"{st['decided']} decided"
        typer.echo(f"{s:8}{cells}{rv}")


if __name__ == "__main__":
    app()
