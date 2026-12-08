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
9. [TRIED pass 2, reverted: no change in recall or unresolved] Break items read as small integers (0, 14, 18, 20, 22, 23 on 011: SOUTHARD PL, MOORE PL,
   TAYLOR ST, COLUMBUS AVE, CHESTNUT ST, DELGADO PL) are almost certainly station/distance
   labels taken as break elevations. Reject a break elevation far (> ~30 ft) from the
   elevations at both ends of its block, or relabel those as feet.
10. [TRIED pass 3, reverted: no change in recall or unresolved] Several break items at the same station on one block (011: SOUTHARD PL @88 has four,
   VALPARAISO ST @151.5 three, ALLEN ST @216, RUSSELL ST @97 and CHESTNUT ST 3963000 @147.5
   two each). Every one goes into the profile, so the block gets zero-length spans and the
   printed grades land on the wrong spans. Keep one break per station (or let the solver
   choose which one, scoring by the grade checks) and treat the others as duplicates or
   labels. Worth re-applying pass 2's idea-9 filter (commit bf8b7b6, reverted in 6047ff5)
   in the same change, since alone it changed nothing.
11. CHESTNUT ST 3962000-3963000-3964000: with the bad 122/9 break out of the profile the
   block computes 0.53% for all four printed grades (0.87, 0.48, 1.45, 4.51), i.e. it has
   one span where the sheet has four. The breaks 220 / 218.9 / 219.2 / 220 on 3963000 and
   3964000 are not becoming span ends there: check chain_station / snapping for breaks on
   multi-segment chains (and whether those breaks belong to another chain).
12. The blocks with many breaks (ALLEN ST 2193000: 5 spans, all "missing") have no printed
   grade attached at all, so their breaks can never get grade evidence however the profile
   is built. Idea 7 (find where those printed grades went) is the real unlock for the 43
   "no independent check" breaks; do it before more profile work.
13. Dedupe/one-box-per-tick code from pass 3 is in commit 603b470 (reverted in 56b1e8f):
   attach._assign_ticks snaps boxes to ticks one per tick; check drops breaks within 2 ft of
   a more confident one. It separated the stations correctly (SOUTHARD 88 -> 47/69/88/159,
   VALPARAISO 151.5 -> 88/123/151.5) and is worth re-applying together with idea 7.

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

### Pass 2 (2026-12-05 00:16-00:40Z): idea 9, drop implausible break elevations - reverted

- Change (bf8b7b6): in check._check_block, a break elevation more than 30 ft outside the
  range of its block's two end elevations got a severity-4 reason ("... left out of the
  profile") and was not used as a profile point. Synthetic test added.
- It caught 5 breaks on 011 (ALLEN ST 0, CHESTNUT ST 122->9, MOORE PL 23, SOUTHARD PL 22
  and 14), none on 090. Not caught: TAYLOR ST 18, COLUMBUS AVE 20/19.09, CHESTNUT ST
  3960000 18, DELGADO PL 0 (probably on blocks without elevations at both ends, so they
  never reach a profile).
- Results, before -> after: 011 accepted 135 -> 135, unresolved 92 -> 92, missing 32 -> 31,
  answer key 135 correct / 0 wrong / 0 false detections both times, recall 0.5973 ->
  0.5973; 090 55 / 56 / 13 -> 55 / 56 / 13. Reverted (6047ff5): recall equal and
  unresolved not fewer. thresholds.json unchanged.
- Notes for the next pass: the solver switched CHESTNUT's 122 to tesseract's "9" just to
  get it out of the profile, which made CHESTNUT compute 0.53% for all four printed grades
  - the block has one span where the sheet has four (new idea 11). Removing bad breaks
  alone doesn't unlock spans because the same blocks also have duplicate breaks at one
  station (new idea 10). Next: idea 10 (with the idea-9 filter), or idea 0 if timing is
  cheap to measure. This pass kept nothing; if the next one keeps nothing too, stop.

### Pass 3 (2026-12-05 01:16-01:40Z): idea 10, one break per station - reverted

- Change (603b470): attach snapped boxed break elevations to ticks one box per tick
  (closest pairs first; a box left over keeps its measured station) instead of every box
  taking its nearest tick within 80 ft; check kept only the most confident of breaks
  within 2 ft on a block; and the pass-2 filter (bf8b7b6) was re-applied. Unit test added.
- The duplicates were caused by tick snapping: after the change no two breaks shared a
  station on 011 (SOUTHARD PL @88 x4 -> 47.3/68.7/88/159.5; VALPARAISO @151.5 x3 ->
  88/122.6/151.5; ALLEN, RUSSELL, CHESTNUT 3963000 split too), so the same-station rule
  never fired. The pass-2 filter caught the same 5 breaks as before.
- Results, before -> after: 011 accepted 135 -> 135, unresolved 92 -> 92, missing 32 -> 31,
  answer key 135 correct / 0 wrong / 0 false detections both times, recall 0.5973 ->
  0.5973, solver changed 2 -> 3; 090 55 / 56 / 13 -> 55 / 56 / 13. Reverted (56b1e8f):
  recall equal and unresolved not fewer. thresholds.json unchanged.
- Why nothing moved: those blocks have no printed grades attached (ALLEN ST's five spans
  are all "missing"; SOUTHARD, VALPARAISO, RUSSELL show no grade rows), so better profiles
  give their breaks no grade evidence. See new ideas 12-13: idea 7 first, then re-apply
  603b470 with it.
- Second pass in a row that kept nothing, so the run stops here per the rules.

STOPPED: passes 2 and 3 both kept nothing (2026-12-05 01:40Z). Suggested next step when
resumed: idea 7 (missing printed grades), then re-apply 603b470 (idea 13).
