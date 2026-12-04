// Merge official (DPW) blocks over DEM-estimated blocks.
//
// A DEM block is replaced when most of its length lies along an official block of
// the same street. Each official block also gets the DEM estimate for the same
// geometry (grade_dem, max_grade_dem), and the comparison is summarised for the
// meta file: how far the terrain-model estimates were from the city's grades.

import { densify, haversine } from "./geo.js";
import { computeGrade } from "./grades.js";

const COVER_M = 15; // a DEM sample this close to an official block counts as covered
const COVER_SHARE = 0.8;
const CELL_DEG = 0.0002; // ~20 m grid for the spatial hash

const SUFFIX = {
  STREET: "ST", AVENUE: "AVE", BOULEVARD: "BLVD", PLACE: "PL", TERRACE: "TER", LANE: "LN",
  ALLEY: "ALY", DRIVE: "DR", COURT: "CT", ROAD: "RD", CIRCLE: "CIR", HIGHWAY: "HWY", WAY: "WAY",
};

/** "22nd Avenue" and "22ND AVE" (or "02ND AVE") -> "22ND AVE". */
export function normalizeName(name) {
  if (!name) return "";
  return String(name)
    .toUpperCase()
    .replace(/[.']/g, "")
    .split(/\s+/)
    .map((w) => SUFFIX[w] || w)
    .join(" ")
    .replace(/\b0+(\d)/g, "$1")
    .trim();
}

function hashPoints(features, stepM) {
  const grid = new Map();
  for (const f of features) {
    const key = normalizeName(f.properties.name);
    const { points } = densify(f.geometry.coordinates, stepM);
    for (const p of points) {
      const cell = `${Math.floor(p[0] / CELL_DEG)},${Math.floor(p[1] / CELL_DEG)}`;
      if (!grid.has(cell)) grid.set(cell, []);
      grid.get(cell).push({ p, key });
    }
  }
  return grid;
}

function covered(grid, p, key) {
  const cx = Math.floor(p[0] / CELL_DEG);
  const cy = Math.floor(p[1] / CELL_DEG);
  for (let dx = -1; dx <= 1; dx++) {
    for (let dy = -1; dy <= 1; dy++) {
      for (const q of grid.get(`${cx + dx},${cy + dy}`) || []) {
        if ((!key || !q.key || q.key === key) && haversine(p, q.p) <= COVER_M) return true;
      }
    }
  }
  return false;
}

const quantile = (sorted, q) => sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))];

/**
 * @param {object[]} demFeatures   features from computeFeatures (OSM + DEM)
 * @param {object[]} dpwFeatures   features from buildDpwFeatures
 * @param {{ dem: { sample: Function }, stepM?: number }} opts
 * @returns {{ features: object[], replaced: number, comparison: object }}
 */
export function mergeFeatures(demFeatures, dpwFeatures, { dem, stepM = 10 }) {
  const grid = hashPoints(dpwFeatures, 5);
  let replaced = 0;
  const kept = demFeatures.filter((f) => {
    const key = normalizeName(f.properties.name);
    const { points } = densify(f.geometry.coordinates, stepM);
    const share = points.filter((p) => covered(grid, p, key)).length / points.length;
    if (share >= COVER_SHARE) {
      replaced++;
      return false;
    }
    return true;
  });

  const diffs = [];
  for (const f of dpwFeatures) {
    const p = f.properties;
    const est = computeGrade({ id: p.cnn, osm: null, name: p.name, highway: "", coords: f.geometry.coordinates }, dem, {
      stepM,
    });
    if (est.flag === "no_elevation") continue;
    p.grade_dem = est.grade_abs;
    p.max_grade_dem = est.max_grade_abs;
    diffs.push({
      name: p.name,
      cnn: p.cnn,
      sheet: p.dpw_sheet,
      official: p.max_grade_abs,
      dem: est.max_grade_abs,
      diff: Math.round((est.max_grade_abs - p.max_grade_abs) * 100) / 100,
      net_diff: Math.round((est.grade_abs - p.grade_abs) * 100) / 100,
    });
  }

  const abs = diffs.map((d) => Math.abs(d.diff)).sort((a, b) => a - b);
  const r2 = (v) => Math.round(v * 100) / 100;
  const comparison = diffs.length
    ? {
        blocks: diffs.length,
        // Steepest-span grade: DEM steepest 20 m vs the official steepest span.
        mean_abs_diff: r2(abs.reduce((a, b) => a + b, 0) / abs.length),
        median_abs_diff: r2(quantile(abs, 0.5)),
        p90_abs_diff: r2(quantile(abs, 0.9)),
        mean_signed_diff: r2(diffs.reduce((a, d) => a + d.diff, 0) / diffs.length),
        net_mean_abs_diff: r2(diffs.reduce((a, d) => a + Math.abs(d.net_diff), 0) / diffs.length),
        worst: [...diffs].sort((a, b) => Math.abs(b.diff) - Math.abs(a.diff)).slice(0, 10),
      }
    : { blocks: 0 };
  return { features: [...kept, ...dpwFeatures], replaced, comparison };
}
