"""A page reading made elsewhere, on lines made elsewhere, as a new version (Hertwig, 23.12.2026).

The 641 uncorrected pages of A V 1443 were read outside tei: kraken segmented
them again, a language model read the page image with the machine readings as
help and returned page text, one manuscript line per text line. The text was
then matched to the new lines. ``reseg-upload`` cannot take that (it refuses
any change of text) and ``seg-upload`` not either (it refuses pages with text),
so this step posts text and lines together. Per page, in the private handoff
dataset, ``<run>/doc<docid>_p<NNNN>/reading/<name>.json``::

    {"doc": 13922499, "page": 300, "base": "<fingerprint>", "exported": "2026-12-22T…Z",
     "image_width": 2479, "image_height": 3508,
     "lines": [{"text": "antwuͤrtt / …", "baseline": [[x, y], …],
                "boundary": [[x, y], …], "how": "matched"}, …]}

``base`` is :func:`fingerprint` of the version the reading was made against:
line ids, texts and geometry. The lines stand in reading order; ``how`` says where the
geometry came from — ``matched``, ``cut`` (part of a merged line), ``placed``
(by position only) or ``estimated`` (no line was found; the box is a guess near
its neighbours). Everything but ``matched`` is written into the line's
``custom`` as ``atr {geometry:…;}``, so such lines can be found again.

All text regions of the page are replaced by one region with these lines. The
old version stays in Transkribus' history. Posted as IN_PROGRESS on top of the
newest version. Refused, page by page:

* the page is corrected (DONE, FINAL) — whoever corrected it;
* the page changed since it was read: its newest version is younger than
  ``exported``, or its text or line geometry is not that of ``base``;
* a line has no text or no usable geometry.

Dry run unless ``--upload``; the built XML lies in the run either way.
"""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

from ruemlang.reseg_upload import MODEL_NAME, ResegError, _clean, _fmt, _ns, _points, line_texts
from ruemlang.segment_pages import CORRECTED

TOOL_PREFIX = "agentic_historian reading"
HOW = ("matched", "cut", "placed", "estimated")


class ReadingError(ValueError):
    """A page that must not get the reading."""


class PageChanged(ReadingError):
    """The page in Transkribus is no longer the one that was read."""


def _digest(what) -> str:
    return hashlib.sha256(json.dumps(what, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


def fingerprint(xml_text: str) -> str:
    """Which version this is: ``<text>-<geometry>``, by its line ids and texts and
    by the polygons and baselines of its lines. Lines without text do not count:
    ``gt_export``, where the readings start from, leaves them out."""
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    ns = _ns(root)
    texts = [(i, t) for i, t in line_texts(root, ns) if t]
    ids = {i for i, _ in texts}
    shape = [(ln.get("id"), [_points(ln.find(f"{{{ns}}}{t}")) for t in ("Coords", "Baseline")])
             for ln in root.iter(f"{{{ns}}}TextLine") if ln.get("id") in ids]
    return f"{_digest(texts)}-{_digest(shape)}"


def changed(xml_text: str, base: str) -> str:
    """What differs from the version ``base`` stands for: '', 'text', 'line geometry' or both."""
    now, then = fingerprint(xml_text).split("-"), (str(base or "").split("-") + [""])[:2]
    return " and ".join(w for w, a, b in zip(("text", "line geometry"), now, then) if a != b)


def is_younger(timestamp, exported) -> bool:
    """Whether a version (Transkribus: milliseconds) was saved after the export.
    Without either time the content alone decides (:func:`changed`)."""
    if not timestamp or not exported:
        return False
    return float(timestamp) / 1000 > datetime.fromisoformat(str(exported).replace("Z", "+00:00")).timestamp()


def apply(xml_text: str, reading: dict) -> tuple[str, dict]:
    """``xml_text`` with ``reading`` in place of its text regions; and a report."""
    diff = changed(xml_text, reading.get("base"))
    if diff:
        raise PageChanged(f"the page changed since it was read: {diff}")
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    ns = _ns(root)
    page = root.find(f"{{{ns}}}Page")
    if page is None:
        raise ReadingError("no Page element")
    w, h = int(page.get("imageWidth") or 0), int(page.get("imageHeight") or 0)
    if not w or not h:
        raise ReadingError("Page without imageWidth/imageHeight")
    sx = w / float(reading.get("image_width") or w)
    sy = h / float(reading.get("image_height") or h)
    items = reading.get("lines") or []
    if not items:
        raise ReadingError("a reading without lines")
    placed, counts = [], dict.fromkeys(HOW, 0)
    for i, item in enumerate(items):
        text = str(item.get("text") or "").strip()
        how = item.get("how") or "matched"
        base = _clean(item.get("baseline") or [], w, h, sx, sy)
        poly = _clean(item.get("boundary") or [], w, h, sx, sy)
        if not text:
            raise ReadingError(f"line {i + 1} has no text")
        if how not in HOW:
            raise ReadingError(f"line {i + 1}: how={how!r}")
        if len(set(base)) < 2 or len(set(poly)) < 3:
            raise ReadingError(f"line {i + 1}: baseline or boundary too short")
        counts[how] += 1
        placed.append((text, how, base, poly))
    old = len(line_texts(root, ns))
    # The reading order names the regions that go; Transkribus takes it from ``custom``.
    for tag in ("ReadingOrder", "TextRegion"):
        for el in page.findall(f"{{{ns}}}{tag}"):
            page.remove(el)
    xs = [x for *_, poly in placed for x, _ in poly]
    ys = [y for *_, poly in placed for _, y in poly]
    x0, y0 = max(min(xs) - 6, 0), max(min(ys) - 6, 0)
    x1, y1 = min(max(xs) + 6, w - 1), min(max(ys) + 6, h - 1)
    reg = ET.SubElement(page, f"{{{ns}}}TextRegion", {"id": "r_1", "custom": "readingOrder {index:0;}"})
    ET.SubElement(reg, f"{{{ns}}}Coords", {"points": _fmt([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])})
    for i, (text, how, base, poly) in enumerate(placed):
        custom = f"readingOrder {{index:{i};}}" + ("" if how == "matched" else f" atr {{geometry:{how};}}")
        ln = ET.SubElement(reg, f"{{{ns}}}TextLine", {"id": f"r_1_tl_{i + 1}", "custom": custom})
        ET.SubElement(ln, f"{{{ns}}}Coords", {"points": _fmt(poly)})
        ET.SubElement(ln, f"{{{ns}}}Baseline", {"points": _fmt(base)})
        ET.SubElement(ET.SubElement(ln, f"{{{ns}}}TextEquiv"), f"{{{ns}}}Unicode").text = text
    te = ET.SubElement(ET.SubElement(reg, f"{{{ns}}}TextEquiv"), f"{{{ns}}}Unicode")
    te.text = "\n".join(t for t, *_ in placed)
    # Other regions (graphics, tables) stay, after the text.
    page.remove(reg)
    at = next((k for k, el in enumerate(page) if el.tag.endswith("Region")), len(page))
    page.insert(at, reg)
    ET.register_namespace("", ns)
    out = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(root, encoding="unicode")
    return out, {"lines": len(placed), "lines_before": old, **counts}


def run(args) -> int:
    from huggingface_hub import snapshot_download

    from hf_export import hub_token
    from ruemlang import handoff
    from ruemlang import pipeline as pl
    from ruemlang import transkribus_pages as tp

    root = Path(args.out)
    root.mkdir(parents=True, exist_ok=True)
    colid, docid = int(args.collection), int(args.doc)
    wanted = pl._page_selection(args.pages)
    local = Path(snapshot_download(handoff.HANDOFF_REPO, repo_type="dataset", token=hub_token() or None,
                                   allow_patterns=[f"{root.name}/*/reading/*.json"],
                                   local_dir=str(root / "_from_hub")))
    files = [f for f in sorted((local / root.name).glob(f"doc{docid}_p*/reading/*.json"))
             if wanted is None or handoff.page_number(f.parent.parent) in wanted]
    names = sorted({f.stem for f in files})
    if [n for n in names if not MODEL_NAME.match(n)]:
        raise SystemExit(f"reading-upload: names {names} — letters, digits, . _ - only")
    if len(names) > 1:
        raise SystemExit(f"reading-upload: one reading per run, found {names}")
    print(f"reading-upload: {len(files)} page(s) from {handoff.HANDOFF_REPO}/{root.name}"
          + ("" if args.upload else " — dry run, nothing posted"))
    ts = pl._login()
    history = tp.transcript_history(ts, colid, docid)
    done_file = root / "uploaded.json"
    done = json.loads(done_file.read_text()) if done_file.exists() else {}
    rows = []
    for f in files:
        reading = json.loads(f.read_text(encoding="utf-8"))
        nr, name = int(reading["page"]), f.stem
        tag = f"p{nr}/{name}"
        newest = (history.get(nr) or [{}])[0]
        status = str(newest.get("status") or "").upper()
        row = {"page": nr, "reading": name, "status": status,
               "newest": {k: newest.get(k) for k in ("tsId", "timestamp", "userName", "toolName")}}
        if int(reading.get("doc") or 0) != docid or handoff.page_number(f.parent.parent) != nr:
            row.update(action="refused", why=f"made for doc {reading.get('doc')} page {nr}")
        elif tag in done:
            row.update(action="posted before", ts=done[tag])
        elif not newest.get("url"):
            row.update(action="refused", why="no version on the page")
        elif status in CORRECTED:
            row.update(action="refused", changed=True, why=f"status {status}")
        elif is_younger(newest.get("timestamp"), reading.get("exported")):
            row.update(action="refused", changed=True, why=f"a version newer than the export of {reading.get('exported')} "
                                             f"({newest.get('userName') or newest.get('toolName')})")
        else:
            try:
                xml, rep = apply(ts.get(newest["url"]).text, reading)
            except (ReadingError, ResegError, ET.ParseError) as e:
                row.update(action="refused", why=str(e))
                if isinstance(e, PageChanged):
                    row["changed"] = True
            else:
                row.update(action="post", **rep)
                pdir = f.parent.parent.name
                (root / pdir).mkdir(exist_ok=True)
                (root / pdir / f"{name}.xml").write_text(xml, encoding="utf-8")
                if args.upload:
                    guess = f", davon {rep['estimated']} mit geschätzter Lage" if rep["estimated"] else ""
                    note = f"Maschinenlesung {name}, unkorrigiert, neue Zeilen: {rep['lines']}{guess}"
                    res = tp.post_pagexml(ts, colid, docid, nr, xml, status="IN_PROGRESS", note=note,
                                          parent_ts=newest.get("tsId"), tool_name=f"{TOOL_PREFIX} {name}")
                    done[tag] = (res.get("tsId") if isinstance(res, dict) else None) or "posted"
                    done_file.write_text(json.dumps(done, indent=1), encoding="utf-8")
                    row["posted"] = done[tag]
        rows.append(row)
        print(f"  {tag}: {row['action']}"
              + (f" — {row['lines']} lines (before {row['lines_before']}), cut {row['cut']}, "
                 f"placed {row['placed']}, estimated {row['estimated']}" if row["action"] == "post" else "")
              + (f" ({row['why']})" if row.get("why") else "")
              + (" — gepostet" if row.get("posted") else ""), flush=True)
    (root / "reading_upload.json").write_text(json.dumps({"upload": bool(args.upload), "doc": docid,
                                                           "pages": rows}, indent=1), encoding="utf-8")
    n = {a: sum(r["action"] == a for r in rows) for a in ("post", "refused", "posted before")}
    moved = [r for r in rows if r.get("changed")]
    print(f"changed in Transkribus since the reading: {len(moved)} page(s)")
    for r in moved:
        when = r["newest"].get("timestamp")
        when = f"{datetime.fromtimestamp(when / 1000):%d.%m.%Y %H:%M}" if when else "?"
        print(f"  p{r['page']}: {r['why']} — newest version {when}, "
              f"{r['newest'].get('userName') or '?'}, {r['newest'].get('toolName') or 'by hand'}")
    print(f"reading-upload: {n['post']} page(s) {'posted' if args.upload else 'ready'}, "
          f"{n['refused']} refused, {n['posted before']} posted before")
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("reading-upload",
                       help="page readings with their lines, made elsewhere, as new versions of "
                            "uncorrected pages (dry run without --upload)")
    p.add_argument("--out", required=True, help="the run; its name is the folder in the handoff dataset")
    p.add_argument("--collection", required=True)
    p.add_argument("--doc", required=True)
    p.add_argument("--pages", default=None, help="only these pages (e.g. 4-8,55)")
    p.add_argument("--upload", action="store_true", help="post; without it nothing is written to Transkribus")
    p.set_defaults(func=run)
