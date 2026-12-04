"""mirror: download the keymap index, the grade-sheet TIFFs, and a CNN snapshot.

Sources:
  - Sheet index: SF Public Works KeyMap MapServer, layer 0 ("keymapindex").
  - Sheets: https://bsm.sfdpw.org/subdmap/subd/Key_Maps/NNN_gm.tif
  - CNN: DataSF "Streets - Active and Retired" (3psu-pn9h), public domain (PDDL).
  - Right-of-way widths: DataSF "Right of Way Polygons" (h8n7-e4ns, PDDL); see rowpoly.

TIFFs are fetched at about one request per second. Existing files are kept unless
force is set. Nothing here is uploaded anywhere.
"""

from __future__ import annotations

import hashlib
import time
from urllib.parse import quote

import httpx

from . import rowpoly
from .cnn import check_fields
from .work import Work, log, now_iso, read_json, sheet_slug, write_json

INDEX_URL = "https://maps.sfdpw.org/ArcGIS/rest/services/Survey/KeyMap/MapServer/0/query"
TIF_URL = "https://bsm.sfdpw.org/subdmap/subd/Key_Maps/{name}_gm.tif"
CNN_URL = "https://data.sfgov.org/resource/3psu-pn9h.geojson"
USER_AGENT = "street-grades dpw-digitize (github.com/ebold123/street-grades)"
SHEET_FIELD = "GRADEMAP_"


def client() -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": USER_AGENT}, timeout=120, follow_redirects=True
    )


def fetch_index(work: Work, http: httpx.Client) -> list[str]:
    """Save the index in EPSG:2227 and 4326; return sheet names."""
    names: list[str] = []
    for srid in (2227, 4326):
        resp = http.get(
            INDEX_URL,
            params={
                "where": "1=1",
                "outFields": SHEET_FIELD,
                "returnGeometry": "true",
                "outSR": str(srid),
                "f": "geojson",
            },
        )
        resp.raise_for_status()
        data = resp.json()
        feats = data.get("features") or []
        if not feats:
            raise RuntimeError(f"keymap index returned no features: {str(data)[:300]}")
        write_json(work.index_dir / f"keymap_{srid}.geojson", data)
        names = sorted({str(f["properties"][SHEET_FIELD]).strip() for f in feats})
    write_json(work.index_dir / "snapshot.json", {"source": INDEX_URL, "date": now_iso(), "sheets": len(names)})
    log(f"index: {len(names)} sheets")
    return names


def fetch_sheet(work: Work, http: httpx.Client, sheet: str, *, force: bool) -> dict:
    path = work.tif_path(sheet)
    url = TIF_URL.format(name=quote(sheet))
    if path.exists() and not force:
        return {"url": url, "status": "kept", "bytes": path.stat().st_size}
    resp = http.get(url)
    if resp.status_code != 200:
        return {"url": url, "status": f"http {resp.status_code}"}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(resp.content)
    return {
        "url": url,
        "status": "downloaded",
        "bytes": len(resp.content),
        "last_modified": resp.headers.get("last-modified"),
        "fetched_at": now_iso(),
    }


def fetch_cnn(work: Work, http: httpx.Client) -> dict:
    resp = http.get(CNN_URL, params={"$limit": "100000"})
    resp.raise_for_status()
    data = resp.json()
    problems = check_fields(data)
    if problems:
        raise RuntimeError("CNN snapshot unusable: " + "; ".join(problems))
    write_json(work.cnn_dir / "streets.geojson", data)
    meta = {"source": str(resp.url), "dataset": "3psu-pn9h", "date": now_iso(), "features": len(data["features"]),
            "sha256": hashlib.sha256(resp.content).hexdigest()}
    write_json(work.cnn_dir / "snapshot.json", meta)
    log(f"cnn: {meta['features']} segments")
    return meta


def index_names(work: Work) -> list[str]:
    """Sheet names from an index already on disk."""
    data = read_json(work.index_dir / "keymap_2227.geojson")
    return sorted({str(f["properties"][SHEET_FIELD]).strip() for f in data["features"]})


def shared(work: Work, *, force: bool = False) -> list[str]:
    """Fetch the index, the CNN snapshot and the right-of-way widths once, for every shard to share."""
    with client() as http:
        names = fetch_index(work, http)
        if force or not (work.cnn_dir / "streets.geojson").exists():
            fetch_cnn(work, http)
        if force or not (work.root / "row" / "widths.json").exists():
            rowpoly.fetch(work, http)
    return names


def mirror(work: Work, *, force: bool = False, sheets: list[str] | None = None, delay: float = 1.0,
           tifs_only: bool = False) -> dict:
    """Mirror everything. With sheets given, only those TIFFs are fetched.

    tifs_only uses the index and CNN snapshot already in the work folder (fetched once
    by the run's plan job) so every shard of a run sees the same snapshot.
    """
    index_path = work.index_dir / "index.json"
    index = read_json(index_path) if index_path.exists() else {}
    with client() as http:
        if tifs_only:
            names = index_names(work)
        else:
            names = fetch_index(work, http)
            if force or not (work.cnn_dir / "streets.geojson").exists():
                fetch_cnn(work, http)
            if force or not (work.root / "row" / "widths.json").exists():
                rowpoly.fetch(work, http)
        wanted = [sheet_slug(s) for s in sheets] if sheets else names
        by_slug = {sheet_slug(n): n for n in names}
        for i, slug in enumerate(wanted):
            name = by_slug.get(slug)
            if name is None:
                log(f"sheet {slug}: not in the index")
                continue
            entry = fetch_sheet(work, http, name, force=force)
            if entry["status"] == "kept" and slug in index:
                entry = {**index[slug], "status": "kept"}
            index[slug] = {"name": name, **entry}
            log(f"sheet {slug}: {entry['status']} ({i + 1}/{len(wanted)})")
            write_json(index_path, index)
            if entry["status"] == "downloaded":
                time.sleep(delay)
    return index


def sheet_polygon(work: Work, sheet: str, srid: int = 2227) -> list[tuple[float, float]]:
    data = read_json(work.index_dir / f"keymap_{srid}.geojson")
    slug = sheet_slug(sheet)
    for feat in data["features"]:
        if sheet_slug(str(feat["properties"][SHEET_FIELD])) == slug:
            geom = feat["geometry"]
            ring = geom["coordinates"][0] if geom["type"] == "Polygon" else geom["coordinates"][0][0]
            return [tuple(p[:2]) for p in ring]
    raise KeyError(f"sheet {slug} not in the keymap index")
