"""review.html — one self-contained page per run of ``pipeline.py external``.

To check the readings before they are posted (1.12.2026): per page the image,
and line by line the machine recognition the model was given, the model's
reading with its changes marked, and on a measured page the corrected text
with the model's departures from it. Lines that carry an unnumbered line after
" ‖ " are marked. Each untouched page has an "upload" box; the boxes left
unticked are listed at the bottom, ready to copy back into the conversation.

Everything is inside the file — images as JPEG data URIs, no script or style
from elsewhere — so it opens from a laptop after ``scp`` with no server.
"""

from __future__ import annotations

import base64
import html
import io
import json
from pathlib import Path
from typing import Optional

#: Long side of the embedded page image: legible, and ~150 KB a page.
IMAGE_SIDE = 1400


def _image_data_uri(d: Path) -> Optional[str]:
    src = next((p for p in (d / "image_gateway.jpg", d / "image.orig") if p.exists()), None)
    if src is None:
        return None
    try:
        from PIL import Image

        with Image.open(src) as im:
            im = im.convert("RGB")
            im.thumbnail((IMAGE_SIDE, IMAGE_SIDE))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=72)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:                                   # noqa: BLE001 — a page without image still reviews
        return None


def diff_html(ref: str, hyp: str) -> str:
    """``hyp`` against ``ref``, character by character: removed and added marked."""
    from rapidfuzz.distance import Levenshtein

    ref, hyp = ref or "", hyp or ""
    out = []
    for op in Levenshtein.opcodes(ref, hyp):
        a, b = ref[op.src_start:op.src_end], hyp[op.dest_start:op.dest_end]
        if op.tag == "equal":
            out.append(html.escape(a))
            continue
        if a:
            out.append(f"<del>{html.escape(a)}</del>")
        if b:
            out.append(f"<ins>{html.escape(b)}</ins>")
    return "".join(out)


def _texts(xml_path: Path) -> list[str]:
    from ruemlang import pagexml

    if not xml_path.exists():
        return []
    return [ln["text"] for ln in pagexml.parse_lines(xml_path.read_text(encoding="utf-8"))]


def _pct(v) -> str:
    return "–" if v is None else f"{100 * v:.1f} %"


STYLE = """
:root { --bg:#fbfaf7; --fg:#1d1d1b; --muted:#6b6b66; --line:#e3e1da; --ins:#d7f0d4; --del:#f6d5d1;
        --flag:#fff1bf; --card:#ffffff; }
@media (prefers-color-scheme: dark) { :root { --bg:#161615; --fg:#ecebe6; --muted:#a3a29c;
        --line:#33322f; --ins:#1f4a26; --del:#5a2723; --flag:#4d4116; --card:#1e1e1c; } }
body { background:var(--bg); color:var(--fg); font:15px/1.45 system-ui, sans-serif; margin:0 }
header, main, footer { max-width:1500px; margin:0 auto; padding:16px }
h1 { font-size:20px; margin:0 0 4px } h2 { font-size:17px; margin:0 }
.muted { color:var(--muted) } table { border-collapse:collapse; width:100% }
td, th { border-bottom:1px solid var(--line); padding:3px 6px; vertical-align:top; text-align:left }
th { font-weight:600; font-size:13px; color:var(--muted) }
.page { background:var(--card); border:1px solid var(--line); border-radius:8px; margin:18px 0; padding:12px }
.cols { display:grid; grid-template-columns:minmax(280px, 38%) 1fr; gap:14px }
@media (max-width:900px) { .cols { grid-template-columns:1fr } }
.cols img { width:100%; height:auto; border:1px solid var(--line); position:sticky; top:8px }
.n { color:var(--muted); width:2.5em; font-variant-numeric:tabular-nums }
.txt { font-family:ui-serif, Georgia, serif } ins { background:var(--ins); text-decoration:none }
del { background:var(--del) } tr.flag td { background:var(--flag) }
.badge { display:inline-block; padding:1px 7px; border-radius:10px; border:1px solid var(--line);
         font-size:12px; margin-left:6px } .index a { margin-right:10px; white-space:nowrap }
textarea { width:100%; min-height:3em; font:13px ui-monospace, monospace }
"""

SCRIPT = """
function collect() {
  const off = [...document.querySelectorAll('input.up')].filter(b => !b.checked).map(b => b.value);
  document.getElementById('off').value = off.length ? 'nicht hochladen: ' + off.join(', ') : 'alle hochladen';
}
document.addEventListener('change', e => { if (e.target.classList.contains('up')) collect(); });
document.addEventListener('DOMContentLoaded', collect);
"""


def render(meta: dict, sample: dict, rows: list[dict], pages: list[dict], uploads: dict) -> str:
    """The page. ``pages``: per page ``{page, kind, image, machine, model, gt, extra}``."""
    from ruemlang.external_pages import summarise

    by_page = {r["page"]: r for r in rows}
    s = summarise([r for r in rows if r.get("kind") == "eval" and "cer_model" in r])
    esc = html.escape
    out = ["<!doctype html><html lang='de'><head><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width, initial-scale=1'>",
           f"<title>Neulesung prüfen</title><style>{STYLE}</style><script>{SCRIPT}</script></head><body>",
           "<header>",
           f"<h1>{esc(str(meta.get('title') or meta.get('doc')))}</h1>",
           f"<div class='muted'>Modell {esc(str(meta.get('model')))}, Prompt {esc(str(meta.get('prompt')))}, "
           f"Reasoning {esc(str(meta.get('reasoning') or 'default'))} · "
           f"{len(sample.get('eval', []))} Vergleichsseiten, {len(sample.get('random', []))} neu gelesene Seiten</div>"]
    if s["pages"]:
        out.append(f"<p>Vergleichsseiten, gegen den korrigierten Text: Modell <b>{_pct(s['cer_model'])}</b>, "
                   f"Maschinenlesung {_pct(s['cer_machine'])} · ohne Notationsunterschiede "
                   f"{_pct(s['cer_model_norm'])} gegen {_pct(s['cer_machine_norm'])}</p>")
    out.append("<div class='index'>" + "".join(
        f"<a href='#p{p['page']}'>{p['page']}{' ‖' if p['extra'] else ''}"
        f"{' ⚠' if by_page.get(p['page'], {}).get('problem') else ''}</a>" for p in pages) + "</div>")
    out.append("<p class='muted'>Grün: was das Modell anders liest als die Vorlage (bzw. als der "
               "korrigierte Text); rot: was es dort weglässt. Gelb: Zeile enthält nach „‖“ den Text "
               "einer Zeile, die in Transkribus keine eigene Geometrie hat.</p></header><main>")
    for p in pages:
        r = by_page.get(p["page"], {})
        kind = "Vergleichsseite" if p["kind"] == "eval" else "neu gelesen"
        head = [f"<h2 id='p{p['page']}'>Seite {p['page']}<span class='badge'>{kind}</span>"]
        if p["kind"] == "eval":
            head.append(f"<span class='badge'>CER {_pct(r.get('cer_model'))} · Vorlage {_pct(r.get('cer_machine'))}</span>")
        if r.get("problem"):
            head.append(f"<span class='badge'>⚠ {esc(r['problem'])}</span>")
        if p["kind"] == "random":
            can = not r.get("problem") and p["model"]
            state = esc(uploads.get(p["page"], ""))
            head.append(f"<label class='badge'><input type='checkbox' class='up' value='{p['page']}'"
                        f"{' checked' if can else ' disabled'}> hochladen</label>"
                        + (f"<span class='badge'>{state}</span>" if state else ""))
        head.append("</h2>")
        out.append("<section class='page'>" + "".join(head) + "<div class='cols'>")
        img = ('<img alt="Seite" src="' + p["image"] + '">') if p["image"] else "<p class=muted>kein Bild</p>"
        out.append("<div>" + img + "</div>")
        out.append("<div><table><tr><th class='n'>Z.</th><th>Vorlage (Maschine) → Modell</th></tr>")
        n = max(len(p["machine"]), len(p["model"]))
        for i in range(n):
            a = p["machine"][i] if i < len(p["machine"]) else ""
            b = p["model"][i] if i < len(p["model"]) else ""
            flag = " class='flag'" if (i + 1) in p["extra"] else ""
            out.append(f"<tr{flag}><td class='n'>{i + 1}</td><td class='txt'>{diff_html(a, b)}</td></tr>")
        out.append("</table>")
        if p["kind"] == "eval" and p["gt"]:
            out.append("<h3 class='muted' style='font-size:14px'>Modell gegen den korrigierten Text</h3><table>")
            if len(p["gt"]) == len(p["model"]):
                for i, (g, b) in enumerate(zip(p["gt"], p["model"]), 1):
                    out.append(f"<tr><td class='n'>{i}</td><td class='txt'>{diff_html(g, b)}</td></tr>")
            else:
                out.append(f"<tr><td class='txt'>{diff_html(chr(10).join(p['gt']), chr(10).join(p['model'])).replace(chr(10), '<br>')}</td></tr>")
            out.append("</table>")
        out.append("</div></div></section>")
    out.append("</main><footer><p>Auswahl zum Hochladen (zum Kopieren):</p>"
               "<textarea id='off' readonly></textarea></footer></body></html>")
    return "\n".join(out)


def write_review(root: Path, docid: int, meta: dict, sample: dict, rows: list[dict],
                 uploads: dict) -> Path:
    pages = []
    for kind in ("eval", "random"):
        for nr in sample.get(kind, []):
            d = root / f"doc{docid}_p{nr:04d}"
            rec_path = d / "reading.json"
            if not rec_path.exists():
                continue
            rec = json.loads(rec_path.read_text(encoding="utf-8"))
            pages.append({"page": nr, "kind": kind, "image": _image_data_uri(d),
                          "machine": _texts(d / "machine.xml"), "model": rec.get("lines") or [],
                          "gt": _texts(d / "gt.xml") if kind == "eval" else [],
                          "extra": set(rec.get("extra_text_lines") or [])})
    out = root / "review.html"
    out.write_text(render(meta, sample, rows, pages, uploads), encoding="utf-8")
    return out
