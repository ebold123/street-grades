// San Francisco's street network (CNN): segments and intersection nodes with the
// city's own IDs. Used to draw and key Public Works' official grades.
//
// Prefer the snapshot dpw-digitize took when it mirrored the sheets
// (~/dpw-work/cnn/streets.geojson) so segment IDs match the curated dataset. With no
// snapshot, the network is fetched from DataSF ("Streets - Active and Retired",
// public domain) and cached.

import { mkdir, readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { haversine } from "../geo.js";

export const DATASF_URL = "https://data.sfgov.org/resource/3psu-pn9h.geojson?$limit=100000";
export const FT_PER_M = 3.28084;

const pick = (props, keys) => {
  for (const key of keys) {
    const v = props[key];
    if (v !== undefined && v !== null && v !== "") return v;
  }
  return undefined;
};

function streetName(props) {
  const name = pick(props, ["streetname", "street_name", "STREETNAME"]);
  if (name) return String(name).trim().toUpperCase();
  const street = pick(props, ["street", "st_name", "ST_NAME"]) || "";
  const type = pick(props, ["st_type", "ST_TYPE"]) || "";
  return `${street} ${type}`.trim().toUpperCase();
}

function isActive(props) {
  const v = pick(props, ["active", "ACTIVE"]);
  return v === undefined || ["true", "1", "yes", "y", "t"].includes(String(v).trim().toLowerCase());
}

// WGS84 ellipsoid. The spherical haversine in geo.js is about 0.2% off at San
// Francisco's latitude (short east-west, long north-south): harmless for DEM
// estimates, but more than the 0.02-point tolerance official grades are checked to.
const WGS84_A = 6378137;
const WGS84_E2 = 0.00669437999014;

/** Distance in meters between two nearby lng/lat points on the WGS84 ellipsoid. */
export function ellipsoidalDistance([lng1, lat1], [lng2, lat2]) {
  const phi = (((lat1 + lat2) / 2) * Math.PI) / 180;
  const w = 1 - WGS84_E2 * Math.sin(phi) ** 2;
  const meridian = (WGS84_A * (1 - WGS84_E2)) / w ** 1.5; // north-south radius of curvature
  const normal = WGS84_A / Math.sqrt(w); // east-west radius of curvature
  const dy = (((lat2 - lat1) * Math.PI) / 180) * meridian;
  const dx = (((lng2 - lng1) * Math.PI) / 180) * normal * Math.cos(phi);
  return Math.hypot(dx, dy);
}

const lengthM = (coords) => {
  let total = 0;
  for (let i = 1; i < coords.length; i++) total += ellipsoidalDistance(coords[i - 1], coords[i]);
  return total;
};

const close = (a, b, m = 0.3) => haversine(a, b) <= m;

/** The point that occurs most often among a node's segment endpoints. */
function sharedPoint(points) {
  let best = points[0];
  let bestCount = 0;
  for (const p of points) {
    const count = points.filter((q) => close(p, q)).length;
    if (count > bestCount) {
      best = p;
      bestCount = count;
    }
  }
  return best;
}

/**
 * Build { segments: Map<cnn, seg>, nodes: Map<cnn, node> } from DataSF GeoJSON.
 * seg: { cnn, name, from, to, coords: [[lng, lat]], lengthFt }, coords running from -> to.
 * node: { cnn, coord: [lng, lat], segments: [cnn], names: Set }.
 */
export function buildNetwork(geojson) {
  const segments = new Map();
  for (const f of geojson.features || []) {
    const p = f.properties || {};
    const g = f.geometry;
    if (!g || !isActive(p)) continue;
    const coords =
      g.type === "LineString" ? g.coordinates : g.type === "MultiLineString" ? g.coordinates.flat() : null;
    const cnn = Number(pick(p, ["cnn", "CNN"]));
    const from = Number(pick(p, ["f_node_cnn", "from_cnn", "F_Node_CNN", "f_node"]));
    const to = Number(pick(p, ["t_node_cnn", "to_cnn", "T_NODE_CNN", "t_node"]));
    if (!coords || coords.length < 2 || !Number.isFinite(cnn) || !Number.isFinite(from) || !Number.isFinite(to)) continue;
    segments.set(cnn, { cnn, name: streetName(p), from, to, coords: coords.map((c) => [c[0], c[1]]) });
  }
  if (segments.size === 0) throw new Error("CNN GeoJSON has no usable segments (check its field names)");

  // A line may run from its to-node; nodes shared by 2+ segments fix the orientation.
  const ends = new Map();
  for (const s of segments.values()) {
    for (const n of [s.from, s.to]) {
      if (!ends.has(n)) ends.set(n, []);
      ends.get(n).push(s.coords[0], s.coords[s.coords.length - 1]);
    }
  }
  const position = new Map();
  for (const [n, pts] of ends) if (pts.length >= 4) position.set(n, sharedPoint(pts));
  for (const s of segments.values()) {
    if (s.from === s.to) continue;
    const first = s.coords[0];
    const last = s.coords[s.coords.length - 1];
    let keep = 0;
    let flip = 0;
    if (position.has(s.from)) {
      keep += haversine(first, position.get(s.from));
      flip += haversine(last, position.get(s.from));
    }
    if (position.has(s.to)) {
      keep += haversine(last, position.get(s.to));
      flip += haversine(first, position.get(s.to));
    }
    if (flip < keep) s.coords.reverse();
  }

  const nodes = new Map();
  for (const s of segments.values()) {
    s.lengthFt = lengthM(s.coords) * FT_PER_M;
    for (const [n, end] of [
      [s.from, s.coords[0]],
      [s.to, s.coords[s.coords.length - 1]],
    ]) {
      if (!nodes.has(n)) nodes.set(n, { cnn: n, coord: position.get(n) || end, segments: [], names: new Set() });
      const node = nodes.get(n);
      node.segments.push(s.cnn);
      node.names.add(s.name);
    }
  }
  return { segments, nodes };
}

/**
 * Load the network from a local GeoJSON path, or fetch DataSF into cacheFile.
 * @param {{ file?: string, cacheFile?: string, url?: string, log?: (m: string) => void }} opts
 */
export async function loadCnn({ file, cacheFile, url = DATASF_URL, log = () => {} } = {}) {
  if (file) return buildNetwork(JSON.parse(await readFile(file, "utf8")));
  if (cacheFile) {
    try {
      return buildNetwork(JSON.parse(await readFile(cacheFile, "utf8")));
    } catch {
      // not cached yet
    }
  }
  log(`Fetching CNN streets from ${url}`);
  const res = await fetch(url, {
    headers: { "User-Agent": "street-grades (github.com/ebold123/street-grades)" },
    signal: AbortSignal.timeout(5 * 60 * 1000),
  });
  if (!res.ok) throw new Error(`DataSF returned HTTP ${res.status}`);
  const text = await res.text();
  const network = buildNetwork(JSON.parse(text));
  if (cacheFile) {
    await mkdir(path.dirname(cacheFile), { recursive: true });
    await writeFile(cacheFile, text);
  }
  return network;
}
