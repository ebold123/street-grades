# dpw-digitize

Turns San Francisco Public Works' grade-map sheets into a reviewed dataset of official
street grades for street-grades. The sheets are 1-bit scans (400 dpi, drawn at
1 in = 100 ft) showing the elevation at every intersection, the percent grade of every
block, grade breaks and right-of-way widths. OpenCV finds the numbers, Apple's Vision
framework reads them, and a person reviews every value before it is exported.

It runs by hand on a Mac. Nothing runs in CI, and nothing derived from the sheets is
published: `data/sf-dpw/` is git-ignored and the map build only uses it when asked.

## Setup

Needs macOS 15 or newer (OpenCV's macOS wheels require it; the LiveText mode needs
macOS 14 Sonoma or newer) and a recent [uv](https://docs.astral.sh/uv/), which
installs Python 3.15 itself.

The tool runs on the newest Python release for which every dependency publishes
prebuilt macOS wheels, so nothing compiles from source: 3.15 as of December 2026.
To check a newer release before switching, set `requires-python` in `pyproject.toml`
and `.python-version` to it, run `uv lock`, then
`python3 scripts/check_wheels.py uv.lock 3.NN`.

```sh
cd tools/dpw-digitize
uv sync
uv run dpw-digitize --help
```

## Run the spike: sheets 011 and 090

```sh
uv run dpw-digitize run 011 090      # mirror, then prep -> georef -> detect -> read -> attach -> check
uv run dpw-digitize review 011       # opens a local page; repeat for 090
uv run dpw-digitize status           # steps done and review progress per sheet
uv run dpw-digitize export           # writes data/sf-dpw/ at the repo root, reviewed sheets only
```

`run` with sheet numbers fetches the keymap index, the CNN street network and just
those TIFFs. `uv run dpw-digitize mirror` with no sheets mirrors all 317 TIFFs at
about one request per second.

Then build the map locally with official grades on those sheets and DEM estimates
everywhere else:

```sh
cd ../../web
npm run data -- sf --dpw ../data/sf-dpw --cnn ~/dpw-work/cnn/streets.geojson
npm run dev
```

Pass `--cnn` with the digitizer's snapshot so segment IDs match the dataset. The
build log and `public/data/sf.meta.json` (`dpw.comparison`) give the DEM-vs-official
comparison. The review page shows each sheet's correction rate and minutes when it
is done; `data/sf-dpw/MANIFEST.json` records both.

## Steps

Each step is `dpw-digitize <step> [sheets...]`. It reads the previous step's JSON
from `~/dpw-work/sheets/<NNN>/`, writes its own, and skips finished sheets unless
given `--force`. Sheets run in parallel, one process per core (`--jobs` to change).

| Step | What it does |
| --- | --- |
| `mirror` | Downloads the keymap index (GeoJSON, EPSG:2227 and 4326), the `_gm.tif` sheets and a DataSF CNN snapshot, recording `Last-Modified` |
| `prep` | Decodes the TIFF, removes specks, finds the drawing frame and title block, saves a 1:8 preview |
| `georef` | Detects intersection circles (Hough plus a closed-ring test), seeds a transform from the index polygon at the nominal scale for each 90° rotation, votes for the offset to CNN nodes, refines with a RANSAC affine fit. Over 3 ft residual or under 15 matches: `georef_failed` |
| `detect` | Finds circles, boxed and oval elevations, word blobs and break ticks; assigns each to a CNN segment with a station and offset; saves crops rotated along the street |
| `read` | Vision through `ocrmac`, in accurate and LiveText modes, four orientations each; keeps readings that match a digits pattern; caches by crop hash and engine version. If LiveText can't start or fails mid-sheet, carries on with the accurate mode alone and notes it in `read.json` |
| `attach` | Circles to nodes, unmatched circles and ovals to grade breaks, grades and widths to segments, printed stations to breaks |
| `check` | Builds blocks (CNN chains between elevation nodes), computes each span's grade from elevation change ÷ property-line length, and checks printed vs computed (±0.02), implied vs measured length (±1 ft), neighbouring sheets, the DEM (±10 ft after the datum offset) and plausible ranges |
| `review` | Local page: failed georef first (click four circles, pick their nodes), then the title block, flagged items worst first, missing, passed. Enter accepts, a typed number corrects, `m` marks missing or "See Q-…", Backspace goes back |
| `export` | Writes the CSVs and `MANIFEST.json` for fully reviewed sheets |

Bulk accept of passed items is off for 011 and 090, and only offered on later sheets
if no passed item on those two needed a correction.

## Conventions

- **Grades** are measured between property lines: each intersection is level at its
  circled elevation, and a block's graded length is its centreline length minus half
  the right-of-way width of each cross street (corrected for skew). The width used is
  the one printed closest to the intersection along the cross street.
- **Break stations** are snapped to "center block" or to a printed distance from a
  corner when the measured position is within 5 ft; otherwise the check widens its
  tolerance for that span by the position's effect.
- **Elevations** are feet on the sheets' datum, which the sheets don't state (most
  likely the old City Datum). It doesn't affect grades.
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
network, and run every step with a fake reader in place of Vision.

## Not yet tried against the live services

Developed without network access to Public Works or DataSF, so these are untested
until the first run on a Mac:

- The DataSF field names. `mirror` stops with a list of the fields it found if
  `cnn`, `f_node_cnn`, `t_node_cnn` or the street name are missing.
- Georeferencing against the real CNN network. It worked on synthetic sheets; circle
  detection finds every intersection on the real 011 and 090.
- Vision itself: `ocrmac`'s options are passed only where the installed version
  accepts them, and `read.json` records whether language correction could be turned off.
