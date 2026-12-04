"""dpw-digitize command line. Each step reads the previous step's JSON and writes its own.

    dpw-digitize run 011 090       mirror, then prep through check, for those sheets
    dpw-digitize report 011 090    per-sheet report.json/html and summary.md
    dpw-digitize answer-key 011    CSV to fill in by hand as the answer key
    dpw-digitize export --auto     write data/sf-dpw/ from values that passed the check
    dpw-digitize status            what has run, per sheet

In GitHub Actions (.github/workflows/dpw-digitize.yml) a plan job runs 'shared' and
'plan', each shard runs 'run --tifs-only' and 'report', and a publish job merges the
shards, re-runs 'check' across them and runs 'export --auto'.
"""

from __future__ import annotations

import getpass
import json
from pathlib import Path
from typing import Annotated, Optional

import typer

from . import attach, check, detect, georef, prep, read
from . import report as report_step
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
    # OCR is the slow step; each process loads its own OCR model, so it parallelises too.
    results = run_sheets(step, STEP_FUNCS[step], work, targets, force=force, jobs=jobs)
    _report(step, results)
    return results


TifsOnly = Annotated[bool, typer.Option("--tifs-only", help="Use the index and CNN snapshot already in the work folder.")]


@app.command()
def mirror(sheets: Sheets = None, force: Force = False, work: WorkOpt = default_work_dir(),
           delay: Annotated[float, typer.Option(help="Seconds between TIFF downloads.")] = 1.0,
           tifs_only: TifsOnly = False):
    """Download the sheet index, the grade-sheet TIFFs (all of them unless sheets are given) and a CNN snapshot."""
    mirror_step.mirror(_work(work), force=force, sheets=sheets, delay=delay, tifs_only=tifs_only)


@app.command()
def shared(work: WorkOpt = default_work_dir(), force: Force = False):
    """Fetch the sheet index and the CNN snapshot that every shard of a run shares."""
    names = mirror_step.shared(_work(work), force=force)
    typer.echo(f"{len(names)} sheets in the index")


@app.command()
def plan(sheets: Annotated[str, typer.Argument(help="Sheet numbers separated by spaces or commas, or 'all'.")],
         shard_size: Annotated[int, typer.Option(help="Sheets per shard (one Actions job each).")] = 12,
         work: WorkOpt = default_work_dir()):
    """Print the shards for a run as JSON, for the Actions matrix."""
    w = _work(work)
    if sheets.strip().lower() == "all":
        targets = [sheet_slug(n) for n in mirror_step.index_names(w)]
    else:
        targets = [sheet_slug(s) for s in sheets.replace(",", " ").split()]
    shards = [targets[i:i + shard_size] for i in range(0, len(targets), shard_size)]
    typer.echo(json.dumps([{"id": f"shard-{n + 1:02d}", "sheets": " ".join(sh)} for n, sh in enumerate(shards)]))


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
    "read": "OCR every crop with RapidOCR and Tesseract.",
    "attach": "Tie readings to CNN nodes and segments.",
    "check": "Check every value and build the review queue.",
}


for _name in STEP_FUNCS:
    app.command(name=_name)(_make(_name))


@app.command()
def run(sheets: Sheets = None, force: Force = False, work: WorkOpt = default_work_dir(), jobs: Jobs = None,
        skip_mirror: Annotated[bool, typer.Option("--skip-mirror", help="Use what is already mirrored.")] = False,
        tifs_only: TifsOnly = False):
    """Run mirror through check. With sheets given, only those are processed (the index and CNN are still fetched)."""
    w = _work(work)
    if not skip_mirror:
        mirror_step.mirror(w, force=False, sheets=sheets, tifs_only=tifs_only)
    targets = [sheet_slug(s) for s in sheets] if sheets else None
    for step in STEPS[1:]:
        results = _step(step, w, targets, force, jobs)
        failed = [s for s, msg in results.items() if msg.startswith("error") or msg.startswith("georef_failed")]
        if failed:
            log(f"{step}: {', '.join(failed)} stopped here; the rest go on")
        targets = [s for s in (targets or results.keys()) if s not in failed]
        if not targets:
            break
    typer.echo("Next: dpw-digitize report <sheets>")


@app.command()
def report(sheets: Sheets = None, work: WorkOpt = default_work_dir(),
           summary: Annotated[Optional[Path], typer.Option(help="Also write the markdown summary here.")] = None,
           title: Annotated[str, typer.Option(help="Heading for the summary.")] = "dpw-digitize run"):
    """Write report.json and report.html per sheet, showing where values were found and lost."""
    w = _work(work)
    targets = [sheet_slug(s) for s in sheets] if sheets else w.sheets_with("prep")
    reports = []
    for s in targets:
        data = report_step.write(w, s)
        reports.append(data)
        typer.echo(f"report  {s}: {report_step.one_line(data)}")
    md = report_step.summary_markdown(reports, title)
    (w.root / "summary.md").write_text(md)
    if summary:
        summary.write_text(md)


@app.command("answer-key")
def answer_key(sheets: Sheets = None, work: WorkOpt = default_work_dir()):
    """Write sheets/NNN/answer_key.csv: one row per value, with an empty correct_value column."""
    w = _work(work)
    for s in ([sheet_slug(x) for x in sheets] if sheets else w.sheets_with("check")):
        if not w.has_step(s, "check"):
            typer.echo(f"answer-key {s}: skipped (no check output)")
            continue
        typer.echo(f"answer-key {s}: {report_step.answer_key(w, s)}")


@app.command()
def review(sheet: str, work: WorkOpt = default_work_dir(),
           port: Annotated[int, typer.Option(help="Local port.")] = 8765,
           reviewer: Annotated[str, typer.Option(help="Name saved with each decision.")] = getpass.getuser(),
           no_browser: Annotated[bool, typer.Option("--no-browser")] = False):
    """Review one sheet in a local page."""
    review_step.serve(_work(work), sheet_slug(sheet), port=port, reviewer=reviewer, open_browser=not no_browser)


@app.command()
def export(work: WorkOpt = default_work_dir(),
           out: Annotated[Optional[Path], typer.Option(help="Output folder (default: data/sf-dpw at the repo root).")] = None,
           auto: Annotated[bool, typer.Option("--auto", help="Every checked sheet, values that passed the check.")] = False):
    """Write the curated CSVs and MANIFEST.json (fully reviewed sheets, or with --auto every checked sheet)."""
    export_step.export(_work(work), out, auto=auto)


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
