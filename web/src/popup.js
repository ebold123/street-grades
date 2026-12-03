// Popup content for a clicked block. Built with DOM APIs and textContent only:
// street names come from OpenStreetMap or local data and must be treated as untrusted text.

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function link(text, href) {
  const a = el("a", text);
  a.href = href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  const wrap = el("p");
  wrap.appendChild(a);
  return wrap;
}

const FT_PER_M = 3.28084;
const SHEET_HOST = "https://bsm.sfdpw.org/";

function officialContent(root, p) {
  const official = p.grade_official ?? p.max_grade_abs;
  const revised = p.dpw_revised ? `, revised ${p.dpw_revised}` : "";
  root.appendChild(
    el("p", `Official grade ${Number(official).toFixed(2)}% (SF Public Works sheet ${p.dpw_sheet}${revised})`, "official")
  );
  if (p.grade_spans && String(p.grade_spans).includes("/")) {
    root.appendChild(el("p", `Spans between grade breaks: ${String(p.grade_spans).replace(/ \/ /g, "%, ")}%`));
  }
  root.appendChild(
    el(
      "p",
      p.uphill_dir
        ? `Net grade ${Number(p.grade_abs).toFixed(2)}%, uphill heading ${p.uphill_dir}`
        : "Net grade (essentially flat)"
    )
  );
  if (p.grade_dem !== undefined && p.grade_dem !== null) {
    root.appendChild(
      el(
        "p",
        `DEM estimate: steepest ${Number(p.max_grade_dem).toFixed(1)}%, net ${Number(p.grade_dem).toFixed(1)}%`,
        "muted"
      )
    );
  }
  const low = Math.min(p.z_start, p.z_end) * FT_PER_M;
  const high = Math.max(p.z_start, p.z_end) * FT_PER_M;
  root.appendChild(
    el(
      "p",
      `Elevations ${low.toFixed(1)} ft to ${high.toFixed(1)} ft on the sheets' datum ` +
        `(not stated; most likely the old City Datum)`,
      "muted"
    )
  );
  const notes = [];
  if (p.flag === "dpw_conflict") notes.push("The printed grade and the printed elevations disagree on this block.");
  if (p.dpw_missing) notes.push("Part of this block has no printed grade; that part comes from the elevations.");
  if (p.dpw_see) notes.push(`The sheet refers to another drawing: ${p.dpw_see}`);
  for (const note of notes) root.appendChild(el("p", note, "note"));
  if (typeof p.dpw_sheet_url === "string" && p.dpw_sheet_url.startsWith(SHEET_HOST)) {
    root.appendChild(link("View the grade sheet (TIFF)", p.dpw_sheet_url));
  }
}

function estimateContent(root, p) {
  const grade = Number(p.grade_abs) || 0;
  if (p.flag === "no_elevation") {
    root.appendChild(el("p", "No elevation data for this block."));
  } else {
    root.appendChild(el("p", `${grade.toFixed(1)}%`, "big"));
    root.appendChild(
      el("p", p.uphill_dir ? `Net grade, uphill heading ${p.uphill_dir}` : "Net grade (essentially flat)")
    );
    root.appendChild(el("p", `Steepest 20 m: ${Number(p.max_grade_abs).toFixed(1)}%`));
    const low = Math.min(p.z_start, p.z_end);
    const high = Math.max(p.z_start, p.z_end);
    root.appendChild(
      el(
        "p",
        `${Number(p.length_m).toFixed(0)} m long, rises ${(high - low).toFixed(1)} m ` +
          `(${low.toFixed(0)} m to ${high.toFixed(0)} m)`
      )
    );
  }

  const notes = [];
  if (p.struct) notes.push(`This is a ${p.struct}: elevation is interpolated between its ends.`);
  if (p.flag === "short") notes.push("Under 20 m long, so the grade may be unreliable.");
  if (p.flag === "extreme") notes.push("Over 35%: likely a data error. Check the OSM way.");
  for (const note of notes) root.appendChild(el("p", note, "note"));

  const osm = Number(p.osm);
  if (p.osm !== undefined && p.osm !== null && Number.isFinite(osm)) {
    root.appendChild(link("View on OpenStreetMap", `https://www.openstreetmap.org/way/${osm}`));
  }
}

export function popupContent(p) {
  const root = el("div", undefined, "popup");
  const fallbackName = `Unnamed ${String(p.highway || "street").replace(/_/g, " ")}`;
  root.appendChild(el("h3", p.name || fallbackName));
  if (p.source === "dpw") officialContent(root, p);
  else estimateContent(root, p);
  return root;
}
