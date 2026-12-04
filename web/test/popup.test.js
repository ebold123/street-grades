import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

// popup.js touches `document` only when called, so install one before use.
globalThis.document = new JSDOM("").window.document;
const { popupContent } = await import("../src/popup.js");

const base = {
  name: "Filbert St",
  highway: "residential",
  osm: 123,
  length_m: 100.4,
  grade: -12.3,
  grade_abs: 12.3,
  max_grade_abs: 18,
  z_start: 60,
  z_end: 47.7,
  uphill_dir: "NE",
};

test("renders grade, direction and elevation", () => {
  const text = popupContent(base).textContent;
  assert.match(text, /Filbert St/);
  assert.match(text, /12\.3%/);
  assert.match(text, /uphill heading NE/);
  assert.match(text, /Steepest 20 m: 18\.0%/);
  assert.match(text, /rises 12\.3 m/);
});

test("untrusted street names are rendered as text, never as markup", () => {
  const evil = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
  const node = popupContent({ ...base, name: evil });
  assert.equal(node.querySelector("img"), null);
  assert.equal(node.querySelector("script"), null);
  assert.ok(node.textContent.includes(evil));
});

test("links go to openstreetmap.org and a bad osm id produces no link", () => {
  const link = popupContent(base).querySelector("a");
  assert.equal(link.href, "https://www.openstreetmap.org/way/123");
  assert.equal(link.rel, "noopener noreferrer");
  assert.equal(popupContent({ ...base, osm: "1;javascript:alert(1)" }).querySelector("a"), null);
});

test("unnamed streets, flags and structures are explained", () => {
  assert.match(popupContent({ ...base, name: "" }).textContent, /Unnamed residential/);
  assert.match(popupContent({ ...base, flag: "short" }).textContent, /Under 20 m/);
  assert.match(popupContent({ ...base, flag: "extreme" }).textContent, /likely a data error/);
  assert.match(popupContent({ ...base, struct: "bridge" }).textContent, /bridge/);
  assert.match(
    popupContent({ ...base, flag: "no_elevation" }).textContent,
    /No elevation data/
  );
});

const official = {
  source: "dpw",
  name: "Filbert St",
  cnn: 5510001,
  grade_abs: 18.18,
  max_grade_abs: 31.52,
  grade_official: 31.52,
  grade_spans: "31.52 / 4.85",
  grade_dem: 14.2,
  max_grade_dem: 19.6,
  z_start: 62.48,
  z_end: 85.34,
  uphill_dir: "W",
  dpw_sheet: "011",
  dpw_revised: "Aug 1983",
  dpw_sheet_url: "https://bsm.sfdpw.org/subdmap/subd/Key_Maps/011_gm.tif",
};

test("official blocks lead with the Public Works grade, above the DEM estimate", () => {
  const root = popupContent(official);
  const text = root.textContent;
  assert.match(text, /Official grade 31\.52% \(SF Public Works sheet 011, revised Aug 1983\)/);
  assert.match(text, /31\.52%, 4\.85%/);
  assert.ok(text.indexOf("Official grade") < text.indexOf("DEM estimate: steepest 19.6%"));
  assert.match(text, /old City Datum/);
  assert.equal(root.querySelector("a").href, official.dpw_sheet_url);
  assert.doesNotMatch(text, /OpenStreetMap/);
});

test("official popups only link to the Public Works sheet host", () => {
  const root = popupContent({ ...official, dpw_sheet_url: "javascript:alert(1)" });
  assert.equal(root.querySelector("a"), null);
});

test("official popups note conflicts and missing spans", () => {
  const text = popupContent({ ...official, flag: "dpw_conflict", dpw_missing: true, dpw_see: "SEE Q-16-60" }).textContent;
  assert.match(text, /disagree/);
  assert.match(text, /no printed grade/);
  assert.match(text, /SEE Q-16-60/);
});
