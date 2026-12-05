# dpw-digitize development passes

Unattended passes, about hourly, from 2026-12-04 13:15 PT. Each pass is a fresh
session; this file is its memory. Read it all before starting, append to it before
finishing.

## Goal

Raise sheet 011's recall against `tests/answer_keys/011.csv` (accepted correct ÷ real
values) without ever accepting a wrong value, and reduce unresolved values on 090.

## Rules

- Work only on branch `dpw-dev-passes` and its one draft PR. Never merge to main,
  never run the workflow with publish, never create releases.
- Never edit `tests/answer_keys/011.csv`, and never use its values in code or in
  `overrides.yaml`. It is the test, not training data. Never lower
  `tests/answer_keys/thresholds.json`; raise `min_recall` to just below a new best.
- One idea per pass. Keep it only if the PR's workflow run shows 011 with 0 accepted
  wrong and 0 false detections accepted, and recall higher (or equal with fewer
  unresolved on 011 + 090). Otherwise revert the commit (git revert) and record why.
- Tests (`uv run pytest` in tools/dpw-digitize, `npm test` in web) must pass before
  pushing.
- Stop after 10 passes, or after two passes in a row that keep nothing, or if the
  workflow is broken in a way a pass can't fix. Then write "STOPPED" below.
- Before starting work, write "IN PROGRESS <UTC time>" as the last line and push; a
  pass that finds an IN PROGRESS line less than 90 minutes old exits without changes.
  Replace it with the pass entry when done.

## Baseline (PR #10 merged, 2026-12-04)

| Sheet | Accepted | Unresolved | Missing | Accepted correct | Wrong | Recall |
|---|---|---|---|---|---|---|
| 011 | 135 | 92 | 32 | 135 | 0 | 0.5973 |
| 090 | 55 | 56 | 13 | - | - | - |

Top unresolved reasons on 011: no independent check (55), grade vs computed on
nodes (17) and printed grades (18), OCR engines disagree (21).

## Ideas (take the first not yet tried; add new ones)

0. Speed. The owner's 7-sheet run on main (started 2026-12-04 20:20Z, sha 35cc349) was
   still in the digitize job after 2 hours; two sheets took 15-40 minutes. Suspect the
   solver: each trial calls check.compute in full (all items, blocks, neighbours, DEM
   lookups). Time it per sheet (log solver trials and seconds in check.json and the
   report), then make trials cheap: recompute only the blocks that touch the changed
   item, cache DEM elevations per node, cap trials per sheet. Do this before idea 2 if
   the timing confirms it; keep results identical on 011/090.
1. [TRIED pass 1, kept] Make the workflow show what a pass needs to debug: append to the PR comment (or
   the job summary) a collapsible list of every unresolved value on 011 and 090 with
   kind, node/segment, station, value read, all engine readings, evidence and reasons.
   Workflow artifacts can't be downloaded from these sessions.
2. Breaks with no independent check: a break gets `grade` evidence only when a span
   next to it passes. Find why those spans fail (printed grades assigned to the wrong
   span, break station measured vs printed, missing printed grade) and fix the cause.
3. Tesseract disagreement is mostly noise (RapidOCR is right). Consider not flagging
   disagreement when RapidOCR's confidence is high, or weighting it lower.
4. Right-of-way widths from the perimeter/area rectangle formula fail on irregular
   polygons (68.5 printed vs 62.37; 68.91 vs 32.52). Fetch the polygon geometry and
   measure the width across the segment (e.g. area ÷ length along the CNN segment, or
   the minimum rotated rectangle), or skip polygons whose estimate disagrees with
   their neighbours.
5. Nodes on only one complete block, and nodes at sheet edges: look for evidence they
   are missing (neighbouring sheets, DEM tolerance appropriate to the slope).
6. Hyde St block on 011: printed 10.91% vs computed 11.41% with correct elevations;
   likely a missed break or a wrong span split.
7. Spans with no printed grade ("missing" grade items, 32 on 011, e.g. ALLEN ST 6 spans,
   CHESTNUT ST 3962000-3964000 4 spans, VALLEJO/UNION/EASTMAN 3 each). Look at the text
   candidates near those spans: are grades read but attached to another span/segment,
   skipped as off-street, or labelled "feet"/"none"? (The unresolved table now lists them.)
8. Huge grade mismatches point to wrong spans, not misreads: CHESTNUT ST printed 0.87/0.48%
   vs computed 60.78% and 1.45/4.51% vs 44.22%; JONES ST 14.51% vs 0.72% (the same 14.51%
   is also attached on GREENWICH ST 6507002, so one label may sit on two streets);
   VALLEJO 11.15% vs 2.71%, UNION 11.88% vs 22.29%. Probably break elevations not used as
   span ends, or a grade attached to the wrong segment near an intersection.
9. Break items read as small integers (0, 14, 18, 20, 22, 23 on 011: SOUTHARD PL, MOORE PL,
   TAYLOR ST, COLUMBUS AVE, CHESTNUT ST, DELGADO PL) are almost certainly station/distance
   labels taken as break elevations. Reject a break elevation far (> ~30 ft) from the
   elevations at both ends of its block, or relabel those as feet.

## Passes

### Pass 1 (2026-12-04 23:15-23:30Z): idea 1, unresolved details in the PR comment - kept

- Opened draft PR #11. The owner's 7-sheet run on main (35cc349) had finished (publish
  23:14Z), so nothing was in progress.
- Change: `report --unresolved FILE` writes collapsible per-sheet markdown tables of every
  unresolved value (item, kind, status, street names, node or segment @ station, printed
  station for breaks, value read and used, node alternatives, each engine's raw reading
  and confidence, evidence codes, reasons), capped at 40k characters. The publish job
  appends it to the summary and PR comment. report.json's `unresolved` entries gained
  `where`, `readings`, `alternatives`, `evidence`, `printed_station`. Test added.
- Results identical (a reporting change): 011 135 accepted / 92 unresolved / 32 missing,
  answer key 135 correct, 0 wrong, 0 false detections, recall 0.5973 (before and after);
  090 55 / 56 / 13 (before and after). Kept although recall did not rise: it changes no
  values and the pass prompt asks for it first. thresholds.json unchanged.
- Notes for the next pass: the PR run (commit e35973e) took only ~3 minutes end to end
  for 011 + 090 (OCR/DEM caches warm), so speed (idea 0) is not visible on these two
  sheets; it matters for the full 7-sheet runs. The PR comment table is now the place to
  look: on 011 the "no independent check" items are 43 breaks, 7 widths and a few grades
  on blocks without elevations; 32 "missing" are spans with no printed grade found (new
  idea 7); several grade mismatches are far too large to be misreads (new idea 8); some
  break elevations are clearly misread station labels (new idea 9). Next: idea 0 only if
  timing can be measured cheaply, otherwise idea 2 (with ideas 8/9, which look like its
  causes).

IN PROGRESS 2026-12-05 00:16Z
