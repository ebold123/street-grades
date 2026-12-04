"""review: a local page for checking every value on a sheet.

    dpw-digitize review 011

Order: a sheet that failed georeferencing first (click four or more circles and
pick their CNN nodes), then the title block, then flagged items worst first, then
missing items, then passed items. Enter accepts, typing a number then Enter
corrects, "m" marks an item missing (or "See Q-..."), Backspace on an empty box
goes back. A correction re-runs the checks at once. Bulk accept of passed items is
only offered on later sheets, and only if no passed item on sheets 011 and 090
needed a correction. Decisions and minutes spent are saved to review.json.
"""

from __future__ import annotations

import json
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import check as check_step
from .cnn import load_network
from .mirror import sheet_polygon
from .work import Work, now_iso, read_json, sheet_slug, write_json

CALIBRATION_SHEETS = ("011", "090")
MAX_ITEM_MS = 120_000  # time on one card beyond this counts as idle


def review_path(work: Work, sheet: str) -> Path:
    return work.sheet_dir(sheet) / "review.json"


def load(work: Work, sheet: str) -> dict:
    path = review_path(work, sheet)
    data = read_json(path) if path.exists() else {}
    data.setdefault("decisions", {})
    data.setdefault("ms", 0)
    return data


def save(work: Work, sheet: str, data: dict) -> None:
    data["minutes"] = round(data.get("ms", 0) / 60000, 1)
    data["updated_at"] = now_iso()
    write_json(review_path(work, sheet), data)


def is_complete(work: Work, sheet: str, result: dict | None = None) -> bool:
    if not work.has_step(sheet, "check"):
        return False
    georef = work.read_step(sheet, "georef")
    if georef["status"] != "ok":
        return False
    result = result or work.read_step(sheet, "check")
    decisions = load(work, sheet)["decisions"]
    return all(it["id"] in decisions for it in result["items"])


def stats(work: Work, sheet: str, result: dict | None = None) -> dict:
    data = load(work, sheet)
    decisions = data["decisions"].values()
    corrected = [d for d in decisions if d["action"] == "correct"]
    return {
        "decided": len(data["decisions"]),
        "corrections": len(corrected),
        "corrections_on_passed": sum(1 for d in corrected if d.get("status_before") == "pass"),
        "correction_rate": round(len(corrected) / len(data["decisions"]), 4) if data["decisions"] else None,
        "minutes": round(data.get("ms", 0) / 60000, 1),
        "complete": is_complete(work, sheet, result),
    }


def bulk_allowed(work: Work, sheet: str) -> tuple[bool, str]:
    if sheet_slug(sheet) in CALIBRATION_SHEETS:
        return False, "bulk accept is off for the calibration sheets 011 and 090"
    for cal in CALIBRATION_SHEETS:
        if not is_complete(work, cal):
            return False, f"sheet {cal} is not fully reviewed yet"
        if stats(work, cal)["corrections_on_passed"]:
            return False, f"a passed item on sheet {cal} needed a correction"
    return True, "allowed"


def queue(result: dict) -> list[dict]:
    rank = {"flag": 1, "missing": 2, "pass": 3}
    items = [i for i in result["items"] if i["id"] != "title"]
    items.sort(key=lambda i: (rank.get(i["status"], 4), -i.get("severity", 0), i["id"]))
    title = [i for i in result["items"] if i["id"] == "title"]
    return title + items


def neighbours(result: dict, it: dict) -> list[str]:
    """Short lines of context for an item: the blocks it takes part in."""
    lines = []
    for b in result["blocks"]:
        hit = (it["kind"] == "node" and it.get("node") in (b["start"], b["end"])) or \
              (it["kind"] in ("grade", "break") and it.get("segment") in b["segments"]) or \
              (it["kind"] == "width" and any(e.get("item") == it["id"] for e in b["ends"]))
        if not hit:
            continue
        spans = ", ".join(
            f"printed {'/'.join(str(p) for p in s['printed']) or '-'} vs {s['computed']}%"
            for s in b["spans"]
        ) or "no spans"
        widths = " / ".join(
            f"{e['width']:.2f} ft{' (inferred)' if e['inferred'] else ''}" if e["width"] is not None else "?"
            for e in b["ends"]
        )
        length = f"{b.get('graded_length_ft', '?')} ft graded of {b['length_cl_ft']} ft"
        lines.append(f"{b['name']} {b['start']}→{b['end']}: {spans}; widths {widths}; {length}")
    return lines[:6]


class State:
    def __init__(self, work: Work, sheet: str, reviewer: str):
        self.work = work
        self.sheet = sheet_slug(sheet)
        self.reviewer = reviewer
        self.lock = threading.Lock()
        self.network = load_network(work.cnn_dir / "streets.geojson")
        self.result = work.read_step(self.sheet, "check") if work.has_step(self.sheet, "check") else None

    def recheck(self) -> None:
        self.result = check_step.compute(self.work, self.sheet, network=self.network)
        self.work.write_step(self.sheet, "check", self.result)

    def payload(self) -> dict:
        georef = self.work.read_step(self.sheet, "georef")
        allowed, why = bulk_allowed(self.work, self.sheet)
        data = load(self.work, self.sheet)
        out = {
            "sheet": self.sheet, "georef": {k: georef.get(k) for k in ("status", "reason", "rms_ft", "matches")},
            "bulk_allowed": allowed, "bulk_reason": why, "stats": stats(self.work, self.sheet, self.result),
            "preview": "preview.png", "preview_factor": self.work.read_step(self.sheet, "prep")["preview_factor"],
            "manual_points": data.get("manual_points", []),
        }
        sd = self.work.sheet_dir(self.sheet)
        out["title_crops"] = [p.name for p in sorted(sd.glob("title*.png"))]
        if self.result:
            q = queue(self.result)
            for it in q:
                it["neighbours"] = neighbours(self.result, it)
            out["queue"] = q
        return out

    def decide(self, body: dict) -> None:
        iid = body["id"]
        status_before = next((i["status"] for i in self.result["items"] if i["id"] == iid), None)
        entry = {"action": body["action"], "at": now_iso(), "reviewer": self.reviewer,
                 "status_before": status_before, "ms": min(int(body.get("ms", 0)), MAX_ITEM_MS)}
        if body["action"] == "correct":
            entry["value"] = body["value"] if iid == "title" else float(body["value"])
        if body.get("see_ref"):
            entry["see_ref"] = body["see_ref"]
        data = load(self.work, self.sheet)
        data["decisions"][iid] = entry
        data["ms"] = data.get("ms", 0) + entry["ms"]
        save(self.work, self.sheet, data)
        self.recheck()

    def undo(self, iid: str) -> None:
        data = load(self.work, self.sheet)
        data["decisions"].pop(iid, None)
        save(self.work, self.sheet, data)
        self.recheck()

    def bulk(self, ms: int) -> int:
        allowed, why = bulk_allowed(self.work, self.sheet)
        if not allowed:
            raise PermissionError(why)
        data = load(self.work, self.sheet)
        n = 0
        for it in self.result["items"]:
            if it["status"] == "pass" and it["id"] not in data["decisions"]:
                data["decisions"][it["id"]] = {"action": "accept", "at": now_iso(), "reviewer": self.reviewer,
                                               "status_before": "pass", "ms": 0, "bulk": True}
                n += 1
        data["ms"] = data.get("ms", 0) + min(ms, MAX_ITEM_MS)
        save(self.work, self.sheet, data)
        self.recheck()
        return n

    def nodes(self) -> list[dict]:
        poly = sheet_polygon(self.work, self.sheet)
        out = []
        for n in self.network.nodes_in(poly, buffer_ft=300):
            if n.is_intersection:
                out.append({"cnn": n.cnn, "label": " & ".join(sorted(n.names))})
        return sorted(out, key=lambda n: n["label"])

    def manual_georef(self, points: list[dict], ms: int) -> str:
        from . import attach, detect, georef, read

        data = load(self.work, self.sheet)
        data["manual_points"] = points
        data["ms"] = data.get("ms", 0) + min(ms, MAX_ITEM_MS)
        save(self.work, self.sheet, data)
        msg = georef.run(self.work, self.sheet)
        if not msg.startswith("ok"):
            return msg
        for step in (detect, read, attach):
            step.run(self.work, self.sheet)
        self.recheck()
        return msg


def make_handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the terminal quiet
            pass

        def _send(self, code, body: bytes, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, default=str).encode())

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if url.path == "/api/state":
                with state.lock:
                    return self._json(state.payload())
            if url.path == "/api/nodes":
                return self._json(state.nodes())
            if url.path == "/file":
                name = parse_qs(url.query).get("p", [""])[0]
                path = (state.work.sheet_dir(state.sheet) / name).resolve()
                root = state.work.sheet_dir(state.sheet).resolve()
                if root not in path.parents or not path.exists() or path.suffix != ".png":
                    return self._send(404, b"not found", "text/plain")
                return self._send(200, path.read_bytes(), "image/png")
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            try:
                with state.lock:
                    if self.path == "/api/decide":
                        state.decide(body)
                    elif self.path == "/api/undo":
                        state.undo(body["id"])
                    elif self.path == "/api/bulk":
                        return self._json({"accepted": state.bulk(int(body.get("ms", 0))), **state.payload()})
                    elif self.path == "/api/manual_georef":
                        msg = state.manual_georef(body["points"], int(body.get("ms", 0)))
                        return self._json({"message": msg, **state.payload()})
                    else:
                        return self._send(404, b"not found", "text/plain")
                    return self._json(state.payload())
            except Exception as err:  # report to the page instead of dropping the connection
                return self._json({"error": f"{type(err).__name__}: {err}"}, HTTPStatus.BAD_REQUEST)

    return Handler


def serve(work: Work, sheet: str, *, port: int = 8765, reviewer: str = "reviewer", open_browser: bool = True) -> None:
    if not work.has_step(sheet, "georef"):
        raise SystemExit(f"sheet {sheet}: run the steps through 'check' first")
    if work.read_step(sheet, "georef")["status"] == "ok" and not work.has_step(sheet, "check"):
        raise SystemExit(f"sheet {sheet}: georeferenced but not checked yet; run detect, read, attach and check")
    state = State(work, sheet, reviewer)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    url = f"http://127.0.0.1:{port}/"
    print(f"Reviewing sheet {state.sheet} at {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>dpw-digitize review</title>
<style>
 body{font:15px/1.4 -apple-system,system-ui,sans-serif;margin:0;background:#f6f6f4;color:#1f2328}
 header{display:flex;gap:16px;align-items:center;padding:10px 18px;background:#fff;border-bottom:1px solid #ddd}
 header b{font-size:17px} .muted{color:#667} .bar{flex:1;height:8px;background:#e5e5e5;border-radius:4px;overflow:hidden}
 .bar div{height:100%;background:#2a9d8f} main{max-width:980px;margin:18px auto;padding:0 18px}
 .card{background:#fff;border:1px solid #ddd;border-radius:10px;padding:18px}
 .crop{display:flex;gap:14px;align-items:flex-start;flex-wrap:wrap}
 .crop img{max-width:520px;max-height:260px;border:1px solid #ccc;background:#fff;image-rendering:auto}
 .kind{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#667}
 .value{font-size:34px;font-weight:600;margin:4px 0} .status-flag{color:#c2410c} .status-missing{color:#7c3aed} .status-pass{color:#15803d}
 input{font:20px monospace;padding:6px 10px;width:220px} ul{margin:6px 0 0 18px;padding:0} li{margin:2px 0}
 .keys{font-size:13px;color:#667;margin-top:10px} kbd{border:1px solid #bbb;border-bottom-width:2px;border-radius:4px;padding:0 5px;font-size:12px;background:#fafafa}
 button{font:14px system-ui;padding:6px 12px;border-radius:6px;border:1px solid #bbb;background:#fff;cursor:pointer}
 .err{color:#b91c1c;margin:8px 0} #geo img{max-width:100%;cursor:crosshair;border:1px solid #ccc}
 .dot{position:absolute;width:12px;height:12px;margin:-6px 0 0 -6px;border-radius:50%;background:#e11d48;border:2px solid #fff}
 table{border-collapse:collapse;margin-top:10px} td{padding:3px 8px;border-bottom:1px solid #eee;font-size:14px}
</style></head><body>
<header><b id="title">Sheet</b><span id="prog" class="muted"></span><div class="bar"><div id="fill"></div></div>
<span id="mins" class="muted"></span><button id="bulk" hidden>Accept all passed</button></header>
<main><div id="err" class="err"></div><div id="view"></div></main>
<script>
let S=null, idx=0, shownAt=Date.now(), history=[];
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function api(path, body){
  const r = await fetch(path, body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
  const j = await r.json(); if(j.error){ $('err').textContent=j.error; throw new Error(j.error);} $('err').textContent=''; return j;
}
function elapsed(){ const ms=Date.now()-shownAt; shownAt=Date.now(); return ms; }
async function load(){ S = await api('/api/state'); render(); }
function nextIndex(){ const q=S.queue||[]; for(let i=0;i<q.length;i++){ if(!q[i].decision) return i; } return -1; }
function render(){
  $('title').textContent='Sheet '+S.sheet; const st=S.stats; const total=(S.queue||[]).length;
  $('prog').textContent=`${st.decided}/${total} decided · ${st.corrections} corrected`+(st.complete?' · complete':'');
  $('fill').style.width=total?(100*st.decided/total)+'%':'0'; $('mins').textContent=st.minutes+' min';
  $('bulk').hidden=!S.bulk_allowed;
  if(S.georef.status!=='ok') return renderGeo();
  idx = nextIndex(); if(idx<0) return renderDone();
  const it=S.queue[idx]; shownAt=Date.now();
  let img='';
  if(it.id==='title'){ img=S.title_crops.map(n=>`<img src="/file?p=${encodeURIComponent(n)}">`).join(''); }
  else if(it.crop){ img=`<img src="/file?p=${encodeURIComponent(it.crop)}">`; }
  const reads=(it.readings||[]);
  const reasons=it.reasons.map(r=>`<li>${esc(r.text)}</li>`).join('');
  const nb=(it.neighbours||[]).map(n=>`<li>${esc(n)}</li>`).join('');
  const alts=(it.alternatives||[]).map(a=>`<li>also read ${esc(a.value)} (${esc(a.source)})</li>`).join('');
  const where = it.kind==='node'?`node ${it.node}`:it.segment?`segment ${it.segment} at ${it.station_ft} ft`:'';
  $('view').innerHTML=`<div class="card"><div class="kind">${esc(it.kind)} · ${esc(where)} · <span class="status-${it.status}">${it.status}</span>
   ${it.confidence!=null?` · confidence ${it.confidence}`:''}${it.agree===false?' · OCR modes disagree':''}${it.see_ref?' · '+esc(it.see_ref):''}${it.dem_ft!=null?` · DEM ≈ ${it.dem_ft} ft`:''}</div>
   <div class="crop">${img}<div><div class="value">${it.value==null?'—':esc(it.value)}${it.kind==='grade'&&it.value!=null?'%':''}</div>
   <input id="inp" placeholder="${it.id==='title'?'e.g. Aug 1983':'type to correct'}" autocomplete="off">
   <div class="keys"><kbd>Enter</kbd> ${it.id==='title'?'save':'accept (or save the typed value)'} · <kbd>m</kbd> missing / See Q · <kbd>⌫</kbd> on empty: back</div></div></div>
   ${reasons?`<p><b>Why it's here</b></p><ul>${reasons}</ul>`:''}${alts?`<ul>${alts}</ul>`:''}
   ${nb?`<p><b>Blocks</b></p><ul>${nb}</ul>`:''}${it.hint?`<p class="muted">${esc(it.hint)}</p>`:''}</div>`;
  const inp=$('inp'); inp.focus();
  inp.onkeydown=async e=>{
    if(e.key==='Enter'){ e.preventDefault(); const v=inp.value.trim();
      if(it.id==='title'){ if(!v) return; return decide(it,{action:'correct',value:v}); }
      if(v){ const n=parseFloat(v.replace('%','').replace("'",'')); if(isNaN(n)){$('err').textContent='Not a number';return;} return decide(it,{action:'correct',value:n}); }
      if(it.value==null){ $('err').textContent='No value to accept: type one, or press m'; return; }
      return decide(it,{action:'accept'}); }
    if(e.key==='m' && !inp.value){ e.preventDefault(); const ref=prompt('Mark missing. "See Q-..." reference, if any:', it.see_ref||''); return decide(it,{action:'missing',see_ref:ref||null}); }
    if(e.key==='Backspace' && !inp.value && history.length){ e.preventDefault(); const prev=history.pop(); S=await api('/api/undo',{id:prev}); render(); }
  };
}
async function decide(it, d){ history.push(it.id); S = await api('/api/decide', {id:it.id, ms:elapsed(), ...d}); render(); }
function renderDone(){
  const st=S.stats;
  $('view').innerHTML=`<div class="card"><h2>Sheet ${S.sheet} is fully reviewed</h2>
   <table><tr><td>Items</td><td>${S.queue.length}</td></tr><tr><td>Corrections</td><td>${st.corrections} (rate ${st.correction_rate})</td></tr>
   <tr><td>Corrections on passed items</td><td>${st.corrections_on_passed}</td></tr><tr><td>Minutes</td><td>${st.minutes}</td></tr></table>
   <p class="muted">Run <code>dpw-digitize export</code> to write the dataset. Backspace goes back to the last item.</p></div>`;
  document.onkeydown=async e=>{ if(e.key==='Backspace' && history.length){ const prev=history.pop(); S=await api('/api/undo',{id:prev}); document.onkeydown=null; render(); } };
}
let pts=[], nodes=null;
async function renderGeo(){
  if(!nodes) nodes = await api('/api/nodes');
  const opts=nodes.map(n=>`<option value="${n.cnn}">${esc(n.label)} (${n.cnn})</option>`).join('');
  $('view').innerHTML=`<div class="card" id="geo"><b>Georeferencing failed:</b> ${esc(S.georef.reason)}<br>
   Click the centres of four or more intersection circles spread across the sheet, pick each one's CNN node, then press Fit.
   <div style="position:relative;margin-top:10px" id="wrap"><img id="pv" src="/file?p=preview.png"></div>
   <table id="ptab"></table><button id="fit">Fit</button> <button id="clear">Clear</button></div>`;
  const draw=()=>{ const img=$('pv'), wrap=$('wrap'); wrap.querySelectorAll('.dot').forEach(d=>d.remove());
    const k=img.clientWidth/img.naturalWidth;
    pts.forEach(p=>{ const d=document.createElement('div'); d.className='dot'; d.style.left=(p.px[0]/S.preview_factor*k)+'px'; d.style.top=(p.px[1]/S.preview_factor*k)+'px'; wrap.appendChild(d); });
    $('ptab').innerHTML=pts.map((p,i)=>`<tr><td>${i+1}</td><td>(${p.px.map(Math.round).join(', ')})</td><td><select data-i="${i}">${opts}</select></td></tr>`).join('');
    $('ptab').querySelectorAll('select').forEach(s=>{ const i=+s.dataset.i; if(pts[i].cnn) s.value=pts[i].cnn; else pts[i].cnn=+s.value; s.onchange=()=>pts[i].cnn=+s.value; }); };
  $('pv').onload=draw;
  $('pv').onclick=e=>{ const img=$('pv'); const k=img.naturalWidth/img.clientWidth; const r=img.getBoundingClientRect();
    pts.push({px:[(e.clientX-r.left)*k*S.preview_factor,(e.clientY-r.top)*k*S.preview_factor],cnn:null}); draw(); };
  $('clear').onclick=()=>{pts=[];draw();};
  $('fit').onclick=async()=>{ if(pts.length<4){$('err').textContent='Pick at least four circles';return;}
    $('fit').disabled=true; $('fit').textContent='Fitting… (re-runs detect, read, attach, check)';
    const r = await api('/api/manual_georef',{points:pts, ms:elapsed()}).catch(()=>null); $('fit').disabled=false; $('fit').textContent='Fit';
    if(r){ S=r; if(r.georef.status!=='ok') $('err').textContent=r.message; render(); } };
}
$('bulk').onclick=async()=>{ if(!confirm('Accept every passed item without viewing it?')) return; S=await api('/api/bulk',{ms:elapsed()}); render(); };
load();
</script></body></html>
"""
