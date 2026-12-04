import assert from "node:assert/strict";
import test from "node:test";
import { mergeFeatures, normalizeName } from "../pipeline/merge.js";
import { buildNetwork, ellipsoidalDistance } from "../pipeline/sources/cnn.js";
import { buildDpwFeatures, parseCsv } from "../pipeline/sources/dpw.js";

// Filbert St between Leavenworth and Hyde, with the real CNN IDs from sheet 011:
// segment 5510001 (106.184 ft) then 5510002 (375.066 ft), split at node 54162000.
// Leavenworth (205 ft) and Hyde (280 ft) are both 68.75 ft wide, so the block is
// 412.5 ft between property lines, with a centre-block crest at 270 ft.
const LAT = 37.8005;
const M_PER_FT = 0.3048;
// Degrees per foot on the WGS84 ellipsoid at this latitude, as cnn.js measures.
const PHI = (LAT * Math.PI) / 180;
const W = 1 - 0.00669437999014 * Math.sin(PHI) ** 2;
const latPerFt = M_PER_FT / (((6378137 * (1 - 0.00669437999014)) / W ** 1.5) * (Math.PI / 180));
const lonPerFt = M_PER_FT / ((6378137 / Math.sqrt(W)) * Math.cos(PHI) * (Math.PI / 180));
const at = (xFt, yFt = 0) => [-122.4185 + xFt * lonPerFt, LAT + yFt * latPerFt];

const LEAVENWORTH = 25493000;
const MID = 54162000;
const HYDE = 25517000;

function line(cnn, name, from, to, coords) {
  return {
    type: "Feature",
    properties: { cnn: String(cnn), streetname: name, f_node_cnn: String(from), t_node_cnn: String(to), active: "true" },
    geometry: { type: "LineString", coordinates: coords },
  };
}

function filbertNetwork({ reverseOne = false } = {}) {
  const mid = 106.184;
  const end = 481.25;
  const features = [
    line(5510001, "FILBERT ST", LEAVENWORTH, MID, [at(0), at(mid)]),
    line(5510002, "FILBERT ST", MID, HYDE, reverseOne ? [at(end), at(mid)] : [at(mid), at(end)]),
    // Cross streets, one block each way.
    line(9001, "LEAVENWORTH ST", 25494001, LEAVENWORTH, [at(0, -275), at(0)]),
    line(9002, "LEAVENWORTH ST", LEAVENWORTH, 25494002, [at(0), at(0, 275)]),
    line(9003, "HYDE ST", 25518001, HYDE, [at(end, -275), at(end)]),
    line(9004, "HYDE ST", HYDE, 25518002, [at(end), at(end, 275)]),
  ];
  return buildNetwork({ type: "FeatureCollection", features });
}

function filbertData({ printedSteep = "31.52" } = {}) {
  const network = filbertNetwork();
  // Crest at the middle of the graded length, measured from Leavenworth's centre:
  // 34.375 ft setback + 206.25 ft, less the first segment's length.
  const crestOnSecond = 34.375 + 206.25 - network.segments.get(5510001).lengthFt;
  const csv = (rows) => parseCsv(rows.join("\n") + "\n");
  return {
    network,
    dpw: {
      nodes: csv([
        "cnn,elev_ft,sheet,px_box,confidence,evidence,override",
        `${LEAVENWORTH},205,011,,1,grade;dem,`,
        `${HYDE},280,011,,1,grade;xsheet,`,
      ]),
      breaks: csv([
        "cnn,station_ft,from_node_cnn,elev_ft,kind,sheet,px_box,confidence,evidence,override",
        `5510002,${crestOnSecond},${MID},270,crest,011,,1,grade,`,
      ]),
      grades: csv([
        "cnn,span,grade_pct_printed,see_ref,sheet,px_box,grade_pct_computed,graded_length_ft,confidence,evidence,override",
        `5510002,0,${printedSteep},,011,,31.52,412.5,1,grade;ocr2,`,
        "5510002,1,4.85,,011,,4.85,412.5,1,grade,decimal point lost",
      ]),
      widths: csv([
        "cnn,row_width_ft,kind,sheet,px_box,printed_width_ft,row_polygon_id,confidence,evidence,override",
        "9001,68.75,row_polygon,011,,68.75,p1,,width,",
        "9003,68.75,row_polygon,011,,,p3,,,",
      ]),
      sheets: csv([
        "sheet,tif_url,last_modified,revised,transform,fit_rms_ft",
        '011,https://bsm.sfdpw.org/subdmap/subd/Key_Maps/011_gm.tif,,Aug 1983,"[[0.25, 0, 1], [0, -0.25, 2]]",0.8',
      ]),
    },
  };
}

test("ellipsoidal distance matches State Plane lengths where haversine does not", () => {
  // A 481.25 ft east-west block and a 343.75 ft north-south block at this latitude.
  const ew = ellipsoidalDistance(at(0), at(481.25)) / M_PER_FT;
  const ns = ellipsoidalDistance(at(0), at(0, 343.75)) / M_PER_FT;
  assert.ok(Math.abs(ew - 481.25) < 0.01, `east-west ${ew}`);
  assert.ok(Math.abs(ns - 343.75) < 0.01, `north-south ${ns}`);
});

test("parseCsv handles quoted fields with commas and doubled quotes", () => {
  const rows = parseCsv('a,b,c\n1,"x, y","say ""hi"""\n2,,\n');
  assert.deepEqual(rows, [
    { a: "1", b: "x, y", c: 'say "hi"' },
    { a: "2", b: "", c: "" },
  ]);
});

test("buildNetwork turns a line drawn backwards to start at its from-node", () => {
  const net = filbertNetwork({ reverseOne: true });
  const seg = net.segments.get(5510002);
  const mid = net.nodes.get(MID).coord;
  assert.ok(Math.abs(seg.coords[0][0] - mid[0]) < 1e-9, "second segment should start at the mid node");
  assert.ok(Math.abs(seg.lengthFt - 375.066) < 0.05, `length ${seg.lengthFt}`);
});

test("Filbert St reproduces sheet 011: 31.52% and 4.85% either side of the crest", () => {
  const { features, warnings } = buildDpwFeatures(filbertData());
  assert.deepEqual(warnings, []);
  assert.equal(features.length, 1, "the split segment is one block");
  const p = features[0].properties;
  assert.equal(p.source, "dpw");
  assert.equal(p.grade_official, 31.52);
  assert.ok(Math.abs(p.max_grade_abs - 31.52) < 0.01, `max ${p.max_grade_abs}`);
  assert.ok(["31.52 / 4.85", "4.85 / 31.52"].includes(p.grade_spans), p.grade_spans);
  assert.ok(Math.abs(p.grade_abs - (100 * 75) / 412.5) < 0.01, `net ${p.grade_abs}`);
  assert.ok(Math.abs(p.graded_length_m - 412.5 * 0.3048) < 0.1);
  assert.equal(p.cnns, "5510001,5510002");
  assert.equal(p.flag, undefined);
  assert.equal(p.dpw_sheet, "011");
  assert.equal(p.dpw_revised, "Aug 1983");
  assert.equal(p.name, "Filbert St");
});

test("a printed grade that disagrees with the elevations flags the block", () => {
  const { features } = buildDpwFeatures(filbertData({ printedSteep: "30.00" }));
  assert.equal(features[0].properties.flag, "dpw_conflict");
});

test("normalizeName matches OSM and CNN spellings", () => {
  assert.equal(normalizeName("Filbert Street"), "FILBERT ST");
  assert.equal(normalizeName("FILBERT ST"), "FILBERT ST");
  assert.equal(normalizeName("22nd Avenue"), "22ND AVE");
  assert.equal(normalizeName("02ND AVE"), "2ND AVE");
  assert.equal(normalizeName("2nd Avenue"), "2ND AVE");
});

test("mergeFeatures replaces the DEM block on the same street and keeps the rest", () => {
  const { features: official } = buildDpwFeatures(filbertData());
  const demBlock = (name, coords, id) => ({
    type: "Feature",
    id,
    properties: { name, osm: id, grade: 1, grade_abs: 1, max_grade_abs: 1 },
    geometry: { type: "LineString", coordinates: coords },
  });
  const dem = [
    // OSM's Filbert sits a few feet off the CNN centreline.
    demBlock("Filbert Street", [at(2, 6), at(480, 6)], 1),
    // A parallel street 275 ft away is not covered.
    demBlock("Greenwich Street", [at(0, 275), at(481, 275)], 2),
    // The cross street overlaps only at the corner.
    demBlock("Hyde Street", [at(481.25, 0), at(481.25, 275)], 3),
  ];
  // A terrain model rising 25 ft per 100 ft going east: a flat estimate of the block.
  const plane = { sample: (lng) => 50 + ((lng - -122.4185) / lonPerFt) * 0.25 * M_PER_FT };
  const { features, replaced, comparison } = mergeFeatures(dem, official, { dem: plane });
  assert.equal(replaced, 1);
  assert.deepEqual(
    features.filter((f) => f.properties.source !== "dpw").map((f) => f.properties.name),
    ["Greenwich Street", "Hyde Street"]
  );
  const merged = features.find((f) => f.properties.source === "dpw").properties;
  assert.ok(Math.abs(merged.grade_dem - 25) < 0.5, `DEM estimate ${merged.grade_dem}`);
  assert.equal(comparison.blocks, 1);
  assert.ok(comparison.mean_abs_diff > 5, "a smooth DEM misses the crest");
});


test("official blocks carry the evidence behind them and whether an override set a value", () => {
  const { network, dpw } = filbertData();
  const { features } = buildDpwFeatures({ network, dpw });
  assert.equal(features.length, 1);
  const p = features[0].properties;
  assert.equal(p.dpw_evidence, "dem, grade, ocr2, xsheet");
  assert.equal(p.dpw_override, true);
});
