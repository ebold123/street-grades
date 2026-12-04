"""Terrain elevations for the DEM check: Terrarium tiles from AWS Open Data, cached.

Only a coarse tripwire: a sheet elevation far from the terrain model after removing
the sheet's median offset (the datum difference) gets a second look in review.
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import httpx
import numpy as np
from PIL import Image
from io import BytesIO

URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
ZOOM = 14
FT_PER_M = 3.28084


class Terrain:
    def __init__(self, cache: Path, zoom: int = ZOOM):
        self.cache = cache
        self.zoom = zoom
        self.http = httpx.Client(timeout=30, headers={"User-Agent": "street-grades dpw-digitize"})

    @lru_cache(maxsize=256)
    def _tile(self, x: int, y: int) -> np.ndarray | None:
        path = self.cache / str(self.zoom) / str(x) / f"{y}.png"
        if path.exists():
            data = path.read_bytes()
        else:
            resp = self.http.get(URL.format(z=self.zoom, x=x, y=y))
            if resp.status_code != 200:
                return None
            data = resp.content
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        rgb = np.array(Image.open(BytesIO(data)).convert("RGB"), dtype=np.float64)
        return rgb[:, :, 0] * 256 + rgb[:, :, 1] + rgb[:, :, 2] / 256 - 32768

    def elevation_ft(self, lon: float, lat: float) -> float | None:
        n = 2**self.zoom * 256
        sin = math.sin(math.radians(lat))
        gx = (lon + 180) / 360 * n - 0.5
        gy = (0.5 - math.log((1 + sin) / (1 - sin)) / (4 * math.pi)) * n - 0.5
        x0, y0 = math.floor(gx), math.floor(gy)
        tx, ty = gx - x0, gy - y0
        vals = []
        for dy in (0, 1):
            for dx in (0, 1):
                px, py = x0 + dx, y0 + dy
                tile = self._tile(px // 256, py // 256)
                if tile is None:
                    return None
                vals.append(tile[py % 256, px % 256])
        a, b, c, d = vals
        meters = a * (1 - tx) * (1 - ty) + b * tx * (1 - ty) + c * (1 - tx) * ty + d * tx * ty
        return meters * FT_PER_M
