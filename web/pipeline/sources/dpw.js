// Official grades from SF Public Works' grade-map sheets, as digitized by
// tools/dpw-digitize into data/sf-dpw/ (nodes, breaks, grades, widths, sheets).
// Only values the digitizer accepted are in the CSVs; each row lists the checks that
// confirmed it (evidence) and the reason when overrides.yaml set it (override).
//
// The city's grade is measured between property lines: each intersection is level at
// its printed elevation, and a block's graded length is its centreline length minus
// half the right-of-way width of the cross street at each end (corrected for skew).
// A block here is the chain of CNN segments along one street between two nodes with
// printed elevations, so a mid-block segment split does not break a block.

import { readFile } from "node:fs/promises";
import path from "node:path";
import { bearing, compass } from "../geo.js";

export const GRADE_TOL = 0.02; // percentage points, printed vs computed
const WIDTH_REACH_FT = 1500;
const M_PER_FT = 0.3048;
export const SHEET_URL = "https://bsm.sfdpw.org/subdmap/subd/Key_Maps/{sheet}_gm.tif";

const round = (v, d = 1) => Math.round(v * 10 ** d) / 10 ** d;

/** Minimal RFC 4180 CSV parser: quoted fields, doubled quotes, header row. */
export function parseCsv(text) {
  const rows = [];
  let row = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') {
        field += '"';
        i++;
      } else if (c === '"') quoted = false;
      else field += c;
    } else if (c === '"') quoted = true;
    else if (c === ",") {
      row.push(field);
      field = "";
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(field);
      field = "";
      if (row.length > 1 || row[0] !== "") rows.push(row);
      row = [];
    } else field += c;
  }
  if (field !== "" || row.length) {
    row.push(field);
    rows.push(row);
  }
  const [header, ...body] = rows;
  return body.map((r) => Object.fromEntries(header.map((h, i) => [h, r[i] ?? ""])));
}

const num = (v) => (v === "" || v === undefined || v === null ? null : Number(v));
const codes = (v) => (v ? String(v).split(";").filter(Boolean) : []);

/** Read data/sf-dpw/. Returns { nodes, breaks, grades, widths, sheets, manifest }. */
export async function loadDpw(dir) {
  const read = async (name) => parseCsv(await readFile(path.join(dir, name), "utf8"));
  const [nodes, breaks, grades, widths, sheets] = await Promise.all(
    ["nodes.csv", "breaks.csv", "grades.csv", "widths.csv", "sheets.csv"].map(read)
  );
  let manifest = null;
  try {
    manifest = JSON.parse(await readFile(path.join(dir, "MANIFEST.json"), "utf8"));
  } catch {
    // optional
  }
  return { nodes, breaks, grades, widths, sheets, manifest };
}

const median = (xs) => {
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};

/** Walk one street outward from a node. Yields { seg, start, forward } until limitFt. */
function* alongStreet(network, nodeId, firstId, limitFt) {
  const name = network.segments.get(firstId).name;
  const used = new Set();
  let node = nodeId;
  let segId = firstId;
  let dist = 0;
  while (segId !== undefined && dist <= limitFt) {
    const seg = network.segments.get(segId);
    const forward = seg.from === node;
    yield { seg, start: dist, forward };
    used.add(segId);
    dist += seg.lengthFt;
    node = forward ? seg.to : seg.from;
    const next = network.nodes
      .get(node)
      .segments.filter((s) => !used.has(s) && network.segments.get(s).name === name);
    segId = next.length === 1 ? next[0] : undefined;
  }
}

function buildChains(network, elevations) {
  const chains = new Map();
  for (const start of elevations.keys()) {
    const node = network.nodes.get(start);
    if (!node) continue;
    for (const first of node.segments) {
      const name = network.segments.get(first).name;
      const parts = [];
      const used = new Set();
      let cur = start;
      let segId = first;
      let ok = true;
      for (;;) {
        const seg = network.segments.get(segId);
        const forward = seg.from === cur;
        parts.push({ seg, forward });
        used.add(segId);
        cur = forward ? seg.to : seg.from;
        if (elevations.has(cur)) break;
        const next = network.nodes
          .get(cur)
          .segments.filter((s) => !used.has(s) && network.segments.get(s).name === name);
        if (next.length !== 1) {
          ok = false;
          break;
        }
        segId = next[0];
      }
      if (!ok || cur === start) continue;
      const key = parts
        .map((p) => p.seg.cnn)
        .sort((a, b) => a - b)
        .join("-");
      if (chains.has(key)) continue;
      const coords = [];
      let offset = 0;
      for (const p of parts) {
        p.offset = offset;
        offset += p.seg.lengthFt;
        const pts = p.forward ? p.seg.coords : [...p.seg.coords].reverse();
        coords.push(...(coords.length ? pts.slice(1) : pts));
      }
      chains.set(key, { key, name, start, end: cur, parts, coords, lengthFt: offset });
    }
  }
  return [...chains.values()];
}

const chainStation = (chain, segCnn, segStation) => {
  const p = chain.parts.find((q) => q.seg.cnn === segCnn);
  if (!p) return null;
  return p.offset + (p.forward ? segStation : p.seg.lengthFt - segStation);
};

/** Angle (degrees, <= 90) between the chain and a cross segment at one end. */
function crossAngle(network, chain, atStart, crossCnn) {
  const nodeId = atStart ? chain.start : chain.end;
  const origin = network.nodes.get(nodeId).coord;
  const a = atStart ? chain.coords[1] : chain.coords[chain.coords.length - 2];
  const cross = network.segments.get(crossCnn);
  const b = cross.from === nodeId ? cross.coords[1] : cross.coords[cross.coords.length - 2];
  const k = Math.cos((origin[1] * Math.PI) / 180);
  const v1 = [(a[0] - origin[0]) * k, a[1] - origin[1]];
  const v2 = [(b[0] - origin[0]) * k, b[1] - origin[1]];
  const cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (Math.hypot(...v1) * Math.hypot(...v2) || 1);
  const deg = (Math.acos(Math.max(-1, Math.min(1, cos))) * 180) / Math.PI;
  return deg <= 90 ? deg : 180 - deg;
}

const setback = (width, angle) => width / 2 / Math.sin((Math.max(angle, 20) * Math.PI) / 180);

/**
 * Turn the curated dataset into GeoJSON features, one per block, in the same
 * shape as the DEM pipeline's features plus official-grade fields.
 * @returns {{ features: object[], warnings: string[] }}
 */
export function buildDpwFeatures({ network, dpw }) {
  const warnings = [];
  const sheetInfo = new Map(dpw.sheets.map((s) => [s.sheet, s]));

  const byNode = new Map();
  for (const r of dpw.nodes) {
    const cnn = Number(r.cnn);
    if (!byNode.has(cnn)) byNode.set(cnn, []);
    byNode.get(cnn).push({ z: Number(r.elev_ft), sheet: r.sheet, evidence: codes(r.evidence), override: !!r.override });
  }
  const elevations = new Map();
  for (const [cnn, list] of byNode) {
    if (!network.nodes.has(cnn)) {
      warnings.push(`node ${cnn} is not in the CNN network (renumbered?)`);
      continue;
    }
    const zs = list.map((e) => e.z);
    if (Math.max(...zs) - Math.min(...zs) > 0.05) warnings.push(`node ${cnn} differs between sheets: ${zs.join(", ")}`);
    elevations.set(cnn, {
      z: median(zs),
      sheet: list[0].sheet,
      evidence: list.flatMap((e) => e.evidence),
      override: list.some((e) => e.override),
    });
  }

  const widthsBySeg = new Map();
  for (const r of dpw.widths) {
    const cnn = Number(r.cnn);
    if (!widthsBySeg.has(cnn)) widthsBySeg.set(cnn, []);
    widthsBySeg.get(cnn).push({ width: Number(r.row_width_ft), kind: r.kind });
  }
  const breaksBySeg = new Map();
  for (const r of dpw.breaks) {
    const cnn = Number(r.cnn);
    const seg = network.segments.get(cnn);
    if (!seg) {
      warnings.push(`break on segment ${cnn}, which is not in the CNN network`);
      continue;
    }
    let station = Number(r.station_ft);
    if (Number(r.from_node_cnn) !== seg.from) station = seg.lengthFt - station; // recorded from the other end
    if (!breaksBySeg.has(cnn)) breaksBySeg.set(cnn, []);
    breaksBySeg.get(cnn).push({ station, z: Number(r.elev_ft), kind: r.kind, sheet: r.sheet });
  }
  for (const list of breaksBySeg.values()) list.sort((a, b) => a.station - b.station);
  const gradesBySeg = new Map();
  for (const r of dpw.grades) {
    const cnn = Number(r.cnn);
    if (!gradesBySeg.has(cnn)) gradesBySeg.set(cnn, []);
    gradesBySeg.get(cnn).push({
      span: Number(r.span),
      grade: num(r.grade_pct_printed),
      see: r.see_ref || null,
      sheet: r.sheet,
      evidence: codes(r.evidence),
      override: !!r.override,
    });
  }

  const features = [];
  for (const chain of buildChains(network, elevations)) {
    // Setbacks: the cross street's width printed closest to each end.
    const ends = [true, false].map((atStart) => {
      const nodeId = atStart ? chain.start : chain.end;
      let best = null;
      for (const first of network.nodes.get(nodeId).segments) {
        if (network.segments.get(first).name === chain.name) continue;
        for (const { seg, start } of alongStreet(network, nodeId, first, WIDTH_REACH_FT)) {
          for (const w of widthsBySeg.get(seg.cnn) || []) {
            if (!best || start < best.dist) best = { dist: start, width: w.width, kind: w.kind, cross: first };
          }
        }
      }
      if (!best) return null;
      const angle = crossAngle(network, chain, atStart, best.cross);
      return { ...best, angle, setback: setback(best.width, angle) };
    });
    if (!ends[0] || !ends[1]) {
      warnings.push(`${chain.name} ${chain.start}-${chain.end}: no width for a cross street; block skipped`);
      continue;
    }
    const L = chain.lengthFt;
    const graded = L - ends[0].setback - ends[1].setback;
    const zA = elevations.get(chain.start).z;
    const zB = elevations.get(chain.end).z;

    // Profile points along the graded length (feet from the start property line).
    const pts = [{ s: 0, z: zA }];
    for (const p of chain.parts) {
      for (const b of breaksBySeg.get(p.seg.cnn) || []) {
        const s = chainStation(chain, p.seg.cnn, b.station) - ends[0].setback;
        if (s > 0 && s < graded) pts.push({ s, z: b.z });
      }
    }
    pts.push({ s: graded, z: zB });
    pts.sort((a, b) => a.s - b.s);

    // Printed grades: a segment's span k maps to the chain span holding its middle.
    const printed = new Map();
    const sees = [];
    const evidence = new Set([...elevations.get(chain.start).evidence, ...elevations.get(chain.end).evidence]);
    let overridden = elevations.get(chain.start).override || elevations.get(chain.end).override;
    for (const p of chain.parts) {
      const segBreaks = (breaksBySeg.get(p.seg.cnn) || []).map((b) => b.station);
      const cuts = [0, ...segBreaks, p.seg.lengthFt];
      for (const g of gradesBySeg.get(p.seg.cnn) || []) {
        if (g.grade === null) {
          if (g.see) sees.push(g.see);
          continue;
        }
        const mid = (cuts[g.span] + cuts[Math.min(g.span + 1, cuts.length - 1)]) / 2;
        const s = chainStation(chain, p.seg.cnn, mid) - ends[0].setback;
        const k = pts.findIndex((q, j) => j > 0 && s <= q.s);
        printed.set(k < 0 ? pts.length - 2 : k - 1, g.grade);
        for (const c of g.evidence) evidence.add(c);
        overridden = overridden || g.override;
      }
    }

    const spans = [];
    let conflict = false;
    for (let i = 0; i < pts.length - 1; i++) {
      const len = pts[i + 1].s - pts[i].s;
      const signed = len > 0 ? (100 * (pts[i + 1].z - pts[i].z)) / len : 0;
      const official = printed.has(i) ? printed.get(i) : null;
      if (official !== null && Math.abs(official - Math.abs(signed)) > GRADE_TOL) conflict = true;
      spans.push({ signed, official });
    }
    const steepest = spans.reduce((a, b) => (Math.abs(b.signed) > Math.abs(a.signed) ? b : a), spans[0]);
    const officials = spans.map((s) => s.official).filter((v) => v !== null);
    const net = (100 * (zB - zA)) / graded;
    let ascent = 0;
    let descent = 0;
    for (let i = 1; i < pts.length; i++) {
      const dz = pts[i].z - pts[i - 1].z;
      if (dz > 0) ascent += dz;
      else descent -= dz;
    }
    const a = chain.coords[net >= 0 ? 0 : chain.coords.length - 1];
    const b = chain.coords[net >= 0 ? chain.coords.length - 1 : 0];
    const sheet = elevations.get(chain.start).sheet;
    const info = sheetInfo.get(sheet) || {};
    const props = {
      source: "dpw",
      cnn: chain.parts[0].seg.cnn,
      cnns: chain.parts.map((p) => p.seg.cnn).join(","),
      name: titleCase(chain.name),
      length_m: round(L * M_PER_FT, 1),
      grade: round(net, 2),
      grade_abs: round(Math.abs(net), 2),
      max_grade: round(steepest.signed, 2),
      max_grade_abs: round(Math.abs(steepest.signed), 2),
      grade_official: officials.length ? Math.max(...officials) : null,
      grade_spans: spans.map((s) => (s.official ?? round(Math.abs(s.signed), 2)).toFixed(2)).join(" / "),
      grade_cat: Math.min(7, Math.floor(Math.abs(steepest.signed) / 5)),
      z_start: round(zA * M_PER_FT, 2),
      z_end: round(zB * M_PER_FT, 2),
      ascent_m: round(ascent * M_PER_FT, 2),
      descent_m: round(descent * M_PER_FT, 2),
      graded_length_m: round(graded * M_PER_FT, 1),
      uphill_dir: Math.abs(net) < 0.5 ? "" : compass(bearing(a, b)),
      dpw_sheet: sheet,
      dpw_revised: info.revised || "",
      dpw_sheet_url: info.tif_url || SHEET_URL.replace("{sheet}", sheet),
      dpw_evidence: [...evidence].sort().join(", "),
      dpw_override: overridden,
    };
    // A conflict means the accepted values disagree with each other: drawn as unreliable.
    // A span with no printed grade still has a grade from its elevations: just noted.
    if (conflict) props.flag = "dpw_conflict";
    if (officials.length < spans.length) props.dpw_missing = true;
    if (sees.length) props.dpw_see = sees.join("; ");
    features.push({
      type: "Feature",
      properties: props,
      geometry: { type: "LineString", coordinates: chain.coords.map(([x, y]) => [round(x, 6), round(y, 6)]) },
    });
  }
  return { features, warnings };
}

const SMALL = new Set(["OF", "THE", "AND"]);
function titleCase(name) {
  return name
    .toLowerCase()
    .split(" ")
    .map((w, i) => (i > 0 && SMALL.has(w.toUpperCase()) ? w : w.replace(/^(\d*)([a-z])/, (m, d, c) => d + c.toUpperCase())))
    .join(" ")
    .replace(/\b0(\d)(st|nd|rd|th)\b/gi, "$1$2");
}
