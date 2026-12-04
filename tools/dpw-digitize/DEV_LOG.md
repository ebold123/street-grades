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
1. Make the workflow show what a pass needs to debug: append to the PR comment (or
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

## Passes
IN PROGRESS 2026-12-04T23:15Z
