"""New line geometry for corrected pages, text untouched (Hertwig 327–370, 15.12.2026).

The corrected pages 327–370 of A V 1443 carry the lines of our own run of 23.10.:
axis-parallel rectangles and straight baselines on writing that slopes. A person
corrected the text in Transkribus, not the lines, so the line images cut ink off
or take in the neighbour's — and a kraken model trained on them learnt nothing
(kraken-bern-hertwig-v3: 35 % validation accuracy, against 82 % without these
pages).

The lines were segmented again elsewhere (kraken ``blla``) and each corrected
line's text was carried onto the new line lying on it — only where exactly one
fits. What travels through the private handoff dataset is, per page,
``<run>/doc<docid>_p<NNNN>/reseg/<model>.json``::

    {"doc": 13922499, "page": 347, "base_ts": 318110870, "model": "blla",
     "image_width": 2479, "image_height": 3508,
     "lines": [{"id": "r_1_tl_1", "text": "wir in ihm …",
                "baseline": [[x, y], …], "boundary": [[x, y], …]}, …]}

``reseg-upload`` takes the page's newest version from Transkribus and replaces,
for the listed line ids, ``Coords`` and ``Baseline`` — nothing else. Regions,
ids, reading order, every line not listed and every text stay as they are; a
region grows to hold its new lines. The new version is posted on top of
``base_ts`` with that version's status (DONE stays DONE).

Refused, page by page:

* the newest version is not ``base_ts`` — the page changed since the alignment;
* a listed line is missing, or its text differs from the one aligned;
* the text of the page, line by line, would differ after the change (a guard on
  this module itself).

Unlike ``seg-upload`` this goes on corrected pages: that is its purpose, and
the guarantee that makes it acceptable is that no character of text changes.
Dry run unless ``--upload``; the built XML lies in the run either way.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

TOOL_PREFIX = "agentic_historian reseg"
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class ResegError(ValueError):
    """A page that must not get the new lines."""


def _ns(root: ET.Element) -> str:
    m = re.match(r"^\{([^}]+)\}", root.tag)
    if not m:
        raise ResegError("not a PAGE XML document (no namespace)")
    return m.group(1)


def _points(el) -> list[tuple[int, int]]:
    if el is None or not el.get("points"):
        return []
    return [tuple(int(round(float(v))) for v in p.split(",")) for p in el.get("points").split()]


def _fmt(pts) -> str:
    return " ".join(f"{x},{y}" for x, y in pts)


def line_texts(root: ET.Element, ns: str) -> list[tuple[str, str]]:
    return [(ln.get("id"), (ln.findtext(f"{{{ns}}}TextEquiv/{{{ns}}}Unicode") or "").strip())
            for ln in root.iter(f"{{{ns}}}TextLine")]


def _clean(pts, w: int, h: int, sx: float, sy: float) -> list[tuple[int, int]]:
    return [(min(max(int(round(x * sx)), 0), w - 1), min(max(int(round(y * sy)), 0), h - 1))
            for x, y in pts]


def apply(xml_text: str, reseg: dict) -> tuple[str, dict]:
    """``xml_text`` with the lines of ``reseg`` in place of the old ones; and a report."""
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    ns = _ns(root)
    page = root.find(f"{{{ns}}}Page")
    if page is None:
        raise ResegError("no Page element")
    w, h = int(page.get("imageWidth") or 0), int(page.get("imageHeight") or 0)
    if not w or not h:
        raise ResegError("Page without imageWidth/imageHeight")
    sx = w / float(reseg.get("image_width") or w)
    sy = h / float(reseg.get("image_height") or h)
    before = line_texts(root, ns)
    by_id = {ln.get("id"): ln for ln in root.iter(f"{{{ns}}}TextLine")}
    parent = {c: p for p in root.iter() for c in p}
    touched_regions = set()
    for item in reseg.get("lines") or []:
        ln = by_id.get(item.get("id"))
        if ln is None:
            raise ResegError(f"line {item.get('id')!r} is not on the page")
        text = (ln.findtext(f"{{{ns}}}TextEquiv/{{{ns}}}Unicode") or "").strip()
        if text != str(item.get("text") or "").strip():
            raise ResegError(f"line {item.get('id')}: text differs from the one aligned")
        base = _clean(item.get("baseline") or [], w, h, sx, sy)
        poly = _clean(item.get("boundary") or [], w, h, sx, sy)
        if len(base) < 2 or len(poly) < 3:
            raise ResegError(f"line {item.get('id')}: baseline or boundary too short")
        coords = ln.find(f"{{{ns}}}Coords")
        if coords is None:
            coords = ET.Element(f"{{{ns}}}Coords")
            ln.insert(0, coords)
        coords.set("points", _fmt(poly))
        bl = ln.find(f"{{{ns}}}Baseline")
        if bl is None:
            bl = ET.Element(f"{{{ns}}}Baseline")
            ln.insert(list(ln).index(coords) + 1, bl)
        bl.set("points", _fmt(sorted(base)))
        reg = parent.get(ln)
        if reg is not None and reg.tag == f"{{{ns}}}TextRegion":
            touched_regions.add(reg)
    grown = 0
    for reg in touched_regions:
        rc = reg.find(f"{{{ns}}}Coords")
        pts = _points(rc) + [p for ln in reg.iter(f"{{{ns}}}TextLine")
                             for p in _points(ln.find(f"{{{ns}}}Coords"))]
        if not pts:
            continue
        x0, y0 = min(x for x, _ in pts), min(y for _, y in pts)
        x1, y1 = max(x for x, _ in pts), max(y for _, y in pts)
        old = _points(rc)
        if old and min(x for x, _ in old) <= x0 and min(y for _, y in old) <= y0 \
                and max(x for x, _ in old) >= x1 and max(y for _, y in old) >= y1:
            continue
        if rc is None:
            rc = ET.Element(f"{{{ns}}}Coords")
            reg.insert(0, rc)
        rc.set("points", _fmt([(x0, y0), (x1, y0), (x1, y1), (x0, y1)]))
        grown += 1
    if line_texts(root, ns) != before:
        raise ResegError("the page's text would change")    # cannot happen; checked all the same
    ET.register_namespace("", ns)
    out = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(root, encoding="unicode")
    return out, {"lines": len(before), "replaced": len(reseg.get("lines") or []),
                 "regions_grown": grown}


def run(args) -> int:
    from huggingface_hub import snapshot_download

    from hf_export import hub_token
    from ruemlang import handoff
    from ruemlang import pipeline as pl
    from ruemlang import transkribus_pages as tp

    root = Path(args.out)
    root.mkdir(parents=True, exist_ok=True)
    colid, docid = int(args.collection), int(args.doc)
    local = Path(snapshot_download(handoff.HANDOFF_REPO, repo_type="dataset", token=hub_token() or None,
                                   allow_patterns=[f"{root.name}/*/reseg/*.json"],
                                   local_dir=str(root / "_from_hub")))
    files = sorted((local / root.name).glob(f"doc{docid}_p*/reseg/*.json"))
    bad = sorted({f.stem for f in files if not MODEL_NAME.match(f.stem)})
    if bad:
        raise SystemExit(f"reseg-upload: model names {bad} — letters, digits, . _ - only")
    print(f"reseg-upload: {len(files)} page(s) from {handoff.HANDOFF_REPO}/{root.name}"
          + ("" if args.upload else " — dry run, nothing posted"))
    ts = pl._login()
    history = tp.transcript_history(ts, colid, docid)
    done_file = root / "uploaded.json"
    done = json.loads(done_file.read_text()) if done_file.exists() else {}
    rows = []
    for f in files:
        reseg = json.loads(f.read_text(encoding="utf-8"))
        nr, model = int(reseg["page"]), f.stem
        row = {"page": nr, "model": model, "lines": len(reseg.get("lines") or [])}
        tag = f"p{nr}/{model}"
        versions = history.get(nr) or []
        newest = versions[0] if versions else {}
        if int(reseg.get("doc") or 0) != docid:
            row.update(action="refused", why=f"aligned for doc {reseg.get('doc')}")
        elif tag in done:
            row.update(action="posted before", ts=done[tag])
        elif newest.get("tsId") != reseg.get("base_ts"):
            row.update(action="refused", why=f"newest version {newest.get('tsId')} "
                                             f"({newest.get('userName') or newest.get('toolName')}), "
                                             f"aligned on {reseg.get('base_ts')}")
        else:
            try:
                xml, rep = apply(ts.get(newest["url"]).text, reseg)
            except ResegError as e:
                row.update(action="refused", why=str(e))
            else:
                status = str(newest.get("status") or "IN_PROGRESS").upper()
                status = "IN_PROGRESS" if status == "NEW" else status
                row.update(action="post", status=status, **rep)
                pdir = f.parent.parent.name
                (root / pdir).mkdir(exist_ok=True)
                (root / pdir / f"{model}.xml").write_text(xml, encoding="utf-8")
                if args.upload:
                    note = (f"Neue Zeilengeometrie ({model}) für {rep['replaced']} von {rep['lines']} "
                            f"Zeilen, Text unverändert")
                    res = tp.post_pagexml(ts, colid, docid, nr, xml, status=status, note=note,
                                          parent_ts=reseg["base_ts"], tool_name=f"{TOOL_PREFIX} {model}")
                    done[tag] = (res.get("tsId") if isinstance(res, dict) else None) or "posted"
                    done_file.write_text(json.dumps(done, indent=1), encoding="utf-8")
                    row["posted"] = done[tag]
        rows.append(row)
        print(f"  p{nr}/{model}: {row['action']}"
              + (f" — {row['replaced']}/{row['lines']} lines, {row['status']}" if row["action"] == "post" else "")
              + (f" ({row['why']})" if row.get("why") else "")
              + (" — gepostet" if row.get("posted") else ""))
    (root / "reseg_upload.json").write_text(json.dumps({"upload": bool(args.upload), "doc": docid,
                                                         "pages": rows}, indent=1), encoding="utf-8")
    n_post = sum(r["action"] == "post" for r in rows)
    print(f"reseg-upload: {n_post} page(s) {'posted' if args.upload else 'ready'}, "
          f"{sum(r['action'] == 'refused' for r in rows)} refused")
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("reseg-upload",
                       help="new line geometry for corrected pages, text unchanged (dry run without --upload)")
    p.add_argument("--out", required=True, help="the run; its name is the folder in the handoff dataset")
    p.add_argument("--collection", required=True)
    p.add_argument("--doc", required=True)
    p.add_argument("--upload", action="store_true", help="post; without it nothing is written to Transkribus")
    p.set_defaults(func=run)
