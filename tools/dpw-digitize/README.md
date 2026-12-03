# dpw-digitize

Turns San Francisco Public Works' grade-map sheets into a dataset of official street
grades for street-grades. The sheets are 1-bit scans (400 dpi, drawn at
1 in = 100 ft) showing the elevation at every intersection, the percent grade of every
block, grade breaks and right-of-way widths. OpenCV finds the numbers, two open-source
OCR engines read them (RapidOCR and Tesseract), and a check ties every value to the
city's street network and tests it against the others.

It runs on Linux, in GitHub Actions ([`dpw-digitize.yml`](../../.github/workflows/dpw-digitize.yml)).
Nothing is committed: each run's reports, crops and answer keys are workflow artifacts,
and a run started with "publish" attaches the CSVs to a `dpw-<date>-r<n>` GitHub
Release.

## Run it in GitHub Actions

Actions tab > **DPW digitize** > **Run workflow**. Inputs:

- **sheets**: sheet numbers separated by spaces (default `011 090`), or `all`.
- **shard_size**: sheets per parallel job (default 12; a job may run 6 hours).
- **publish**: attach the CSVs and `MANIFEST.json` to a new GitHub Release.

Pull requests that touch the tool run sheets 011 and 090 and post the summary table
as a PR comment. The jobs:

1. **plan** fetches the keymap index and a CNN snapshot once, so every shard sees the
   same network, and splits the sheets into shards.
2. **digitize** (one job per shard, in parallel) mirrors its TIFFs and runs prep
   through check, then writes each sheet's `report.json`/`report.html` and
   `answer_key.csv`. TIFFs, OCR results and DEM tiles are kept in the Actions cache.
3. **publish** merges the shards, re-runs the check across all of them (intersections
   on a sheet edge appear on both neighbours), writes the summary and exports the
   values that passed the check (`export --auto`).

## Run it locally

Any Linux machine (or Docker on a Mac) with Tesseract and a recent
[uv](https://docs.astral.sh/uv/), which installs Python 3.14 itself:

```sh
sudo apt-get install tesseract-ocr
cd tools/dpw-digitize
uv sync
uv run dpw-digitize run 011 090      # mirror, then prep -> georef -> detect -> read -> attach -> check
uv run dpw-digitize report 011 090   # sheets/NNN/report.html and summary.md
uv run dpw-digitize answer-key 011   # sheets/011/answer_key.csv
uv run dpw-digitize export --auto    # data/sf-dpw/ (git-ignored) from values that passed
```

The tool runs on the newest Python release for which every dependency publishes
prebuilt manylinux x86_64 wheels, so nothing compiles from source: 3.14 as of
December 2026 (onnxruntime and pyclipper have no 3.15 wheels yet). To check a newer
release, set `requires-python` in `pyproject.toml` and `.python-version` to it, run
`uv lock`, then `python3 scripts/check_wheels.py uv.lock 3.NN`.

To build the map locally with official grades where the dataset has them:

```sh
cd ../../web
npm run data -- sf --dpw ../data/sf-dpw --cnn ~/dpw-work/cnn/streets.geojson
npm run dev
```

Pass `--cnn` with the digitizer's snapshot so segment IDs match the dataset.

## The answer key

`answer-key 011` writes one row per value the check produced: what was read, the
confidence, whether the engines agreed, the check's status and reasons, and the crop
to look at, with an empty `correct_value` column. Fill it in once for sheet 011 (and
090) in any spreadsheet app. It becomes the fixed answer key that later runs are
scored against, instead of reviewing sheets item by item.

## Steps

Each step is `dpw-digitize <step> [sheets...]`. It reads the previous step's JSON
from `~/dpw-work/sheets/<NNN>/`, writes its own, and skips finished sheets unless
given `--force`. Sheets run in parallel, one process per core (`--jobs` to change).

| Step | What it does |
| --- | --- |
| `mirror` | Downloads the keymap index (GeoJSON, EPSG:2227 and 4326), the `_gm.tif` sheets and a DataSF CNN snapshot, recording `Last-Modified` |
| `prep` | Decodes the TIFF, removes specks, finds the drawing frame and title block, saves a 1:8 preview |
| `georef` | Detects intersection circles (Hough plus a closed-ring test), seeds a transform from the index polygon at the nominal scale for each 90° rotation, votes for the offset to CNN nodes, refines with a RANSAC affine fit. Over 6 ft rms residual or under 15 matches: `georef_failed` (sheets 011 and 090 fit the CNN network to about 3.7 ft) |
| `detect` | Finds circles, boxed and oval elevations, word blobs and break ticks; assigns each to a CNN segment with a station and offset; saves crops rotated along the street |
| `read` | RapidOCR (recognition only, PaddleOCR's model on ONNX Runtime) and Tesseract (single line, digits whitelist), four orientations each; keeps readings that match a digits pattern; records every engine's reading and whether they agree; caches by crop hash and engine version. If Tesseract is missing or fails mid-sheet, carries on with RapidOCR alone and notes it in `read.json` |
| `attach` | Circles to nodes, unmatched circles and ovals to grade breaks, grades and widths to segments, printed stations to breaks |
| `check` | Builds blocks (CNN chains between elevation nodes), computes each span's grade from elevation change ÷ property-line length, and checks printed vs computed (±0.02), implied vs measured length (±1 ft), neighbouring sheets, the DEM (±10 ft after the datum offset) and plausible ranges |
| `report` | Per sheet, the counts at every step (circles, georef, candidates and text skipped off-street, readings by label, agreement, values attached, check results) and every unresolved item with its crop |
| `answer-key` | The CSV above |
| `export` | Writes the CSVs and `MANIFEST.json`: with `--auto`, every checked sheet's values that passed; without it, fully reviewed sheets only |

The old `review` page still works but is on its way out: the plan replaces item-by-item
review with automatic acceptance, an overrides file and the answer key.

## Conventions

- **Grades** are measured between property lines: each intersection is level at its
  circled elevation, and a block's graded length is its centreline length minus half
  the right-of-way width of each cross street (corrected for skew). The width used is
  the one printed closest to the intersection along the cross street.
- **Break stations** are snapped to "center block" or to a printed distance from a
  corner when the measured position is within 5 ft; otherwise the check widens its
  tolerance for that span by the position's effect.
- **Elevations** are feet on the sheets' old City Datum, NAVD88 − 11.35 ft (on sheet
  011, Filbert St reads 10.8 to 12.0 ft below USGS lidar). It doesn't affect grades.
- **Stations** in the CSVs are centreline feet from the segment's `from_node_cnn`.

## Output (`data/sf-dpw/`)

| File | Key | Columns |
| --- | --- | --- |
| `nodes.csv` | `cnn` | `elev_ft`, `sheet`, `px_box`, `confidence`, `reviewed_by`, `reviewed_at` |
| `breaks.csv` | `cnn`, `station_ft` | `from_node_cnn`, `elev_ft`, `kind` (crest, sag, break), `sheet`, `px_box` |
| `grades.csv` | `cnn`, `span` | `grade_pct_printed`, `see_ref`, `sheet`, `px_box` |
| `widths.csv` | `cnn` | `row_width_ft`, `kind` (printed or inferred), `sheet`, `px_box` |
| `sheets.csv` | `sheet` | `tif_url`, `last_modified`, `revised`, `transform`, `fit_rms_ft` |
| `MANIFEST.json` | | CNN snapshot, tool and OCR versions, counts, check results, review stats |

## Tests

```sh
uv run --group dev pytest
DPW_TEST_TIFS=~/dpw-work/tif uv run --group dev pytest   # also smoke-test real sheets 011 and 090
```

The tests draw synthetic sheets at the real scale (circles, grades, widths, a crest,
a CNN segment split mid-block, rotations of 0, 90 and 270 degrees) with a matching CNN
network, and run every step with a fake reader in place of the OCR engines. With
`DPW_TEST_TIFS` set, RapidOCR also reads sheet 011's circles (Filbert St: 280, 270, 205).

## Not yet tried against the live services

The first runs in GitHub Actions will show:

- The DataSF field names. `mirror` stops with a list of the fields it found if
  `cnn`, `f_node_cnn`, `t_node_cnn` or the street name are missing.
- Georeferencing against the real CNN network. It worked on synthetic sheets; circle
  detection finds every intersection on the real 011 and 090.
- How many values survive each step on real sheets. On a Mac, the old Vision reader
  left sheet 011 with only 29 review items; `report` shows where values are lost.
