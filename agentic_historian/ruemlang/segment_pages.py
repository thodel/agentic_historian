"""Line segmentations made elsewhere, onto untranscribed pages of a volume.

Cyro (A V 1444), 2.12.2026: seven kraken segmenters were to be compared on the
volume, while the gateway segments with one (``blla``) and cannot be told
another. The segmenters ran outside tei; what goes in and out travels through
the private handoff dataset (:mod:`ruemlang.handoff`).

``seg-fetch`` writes, per wanted page, the page image and ``page.json`` (its
Transkribus size and newest version) into a run directory — ``handoff`` then
sends them. ``seg-upload`` takes ``seg/<model>.json`` per page from the
dataset — lines with ``bbox``, ``baseline``, ``regions``, ``order`` in the
pixels of the image the segmenter saw, plus that image's size — scales them to
the Transkribus page, builds PAGE XML with empty lines and posts one
IN_PROGRESS version per model, named in the tool name and the note.

Never on a corrected page (DONE/FINAL), never on a page with transcribed text,
never on a page whose newest version changed since ``seg-fetch``; dry run
unless ``--upload``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

#: Corrected pages are the ground truth: no machine version goes on top.
CORRECTED = ("DONE", "FINAL")
TOOL_PREFIX = "agentic_historian seg"
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def wanted(p, history: list[dict]) -> Optional[str]:
    """Why page ``p`` must not get a segmentation, or None when it may."""
    if str(p.status or "").upper() in CORRECTED:
        return f"status {p.status}"
    if (p.nr_transcribed_lines or 0) > 0:
        return f"{p.nr_transcribed_lines} transcribed line(s)"
    if any((v.get("transcribed_lines") or 0) > 0 for v in history):
        return "an earlier version has text"
    return None


def fetch(args) -> int:
    from ruemlang import pipeline as pl
    from ruemlang import transkribus_pages as tp

    root = Path(args.out)
    root.mkdir(parents=True, exist_ok=True)
    colid, docid = int(args.collection), int(args.doc)
    ts = pl._login()
    pages = tp.pages_of_document(ts, colid, docid)
    title = pages[0].doc_title if pages else ""
    if not title.startswith(args.title_prefix):
        raise SystemExit(f"seg-fetch: doc {docid} {title!r} does not start with {args.title_prefix!r}")
    history = tp.transcript_history(ts, colid, docid)
    sel = pl._page_selection(args.pages)
    took, left = [], {}
    for p in pages:
        if sel is not None and p.page_nr not in sel:
            continue
        why = wanted(p, history.get(p.page_nr, []))
        if why:
            left[p.page_nr] = why
            continue
        d = root / p.key
        d.mkdir(exist_ok=True)
        if not (d / "image.orig").exists():
            tp.download_image(ts, p, d / "image.orig")
        newest = (history.get(p.page_nr) or [{}])[0]
        (d / "page.json").write_text(json.dumps({
            **p.to_dict(), "newest_ts": newest.get("tsId"),
            "newest_tool": newest.get("toolName")}, ensure_ascii=False, indent=1), encoding="utf-8")
        took.append(p.page_nr)
    (root / "fetch.json").write_text(json.dumps({"doc": docid, "title": title, "pages": took,
                                                 "left_out": left}, indent=1), encoding="utf-8")
    print(f"seg-fetch: {title}: {len(took)} page(s) fetched {took[:10]}{' …' if len(took) > 10 else ''}; "
          f"{len(left)} left out")
    for nr, why in sorted(left.items())[:40]:
        print(f"  p{nr}: {why}")
    return 0


def build(page: dict, seg: dict, model: str) -> tuple[str, int]:
    """PAGE XML for ``page`` from ``seg``; and how many lines could not be placed."""
    from ruemlang import pagexml

    w, h = int(page["width"]), int(page["height"])
    sw = float(seg.get("image_width") or w)
    lines = [{**ln, "text": ""} for ln in seg.get("lines") or []]
    name = str(page.get("image_url") or "").rsplit("/", 1)[-1] or f"{page['key']}.jpg"
    xml, dropped = pagexml.build_pagexml(
        name, w, h, lines, scale=w / sw, creator=f"{TOOL_PREFIX} {model}",
        comments=f"line segmentation by {model}; no text")
    return xml, len(dropped)


def upload(args) -> int:
    from huggingface_hub import snapshot_download

    from hf_export import hub_token
    from ruemlang import handoff
    from ruemlang import pipeline as pl
    from ruemlang import transkribus_pages as tp

    root = Path(args.out)
    colid, docid = int(args.collection), int(args.doc)
    local = Path(snapshot_download(handoff.HANDOFF_REPO, repo_type="dataset", token=hub_token() or None,
                                   allow_patterns=[f"{root.name}/*/seg/*.json"],
                                   local_dir=str(root / "_from_hub")))
    segs = sorted((local / root.name).glob("doc*_p*/seg/*.json"))
    models = sorted({s.stem for s in segs})
    bad = [m for m in models if not MODEL_NAME.match(m)]
    if bad:
        raise SystemExit(f"seg-upload: model names {bad} — letters, digits, . _ - only")
    if args.models:
        keep = set(args.models.split(","))
        segs = [s for s in segs if s.stem in keep]
    print(f"seg-upload: {len(segs)} segmentation(s), models {models}, from {handoff.HANDOFF_REPO}/{root.name}")
    ts = pl._login() if args.upload else None
    fresh = tp.transcript_history(ts, colid, docid) if ts else {}
    pages_now = {p.page_nr: p for p in tp.pages_of_document(ts, colid, docid)} if ts else {}
    done = json.loads((root / "uploaded.json").read_text()) if (root / "uploaded.json").exists() else {}
    for s in segs:
        pdir = root / s.parent.parent.name
        page = json.loads((pdir / "page.json").read_text(encoding="utf-8"))
        nr, model = int(page["page_nr"]), s.stem
        tag = f"p{nr}/{model}"
        if tag in done:
            print(f"  {tag}: posted before ({done[tag]})")
            continue
        seg = json.loads(s.read_text(encoding="utf-8"))
        xml, dropped = build(page, seg, model)
        (pdir / "seg").mkdir(exist_ok=True)
        (pdir / "seg" / f"{model}.xml").write_text(xml, encoding="utf-8")
        n = len(seg.get("lines") or [])
        if not args.upload:
            print(f"  {tag}: {n} line(s), {dropped} not placed — built, not posted (dry run)")
            continue
        p = pages_now.get(nr)
        why = wanted(p, fresh.get(nr, [])) if p else "page gone"
        if why:
            print(f"  {tag}: refused — {why}")
            continue
        newest = (fresh.get(nr) or [{}])[0]
        ours = str(newest.get("toolName") or "").startswith(TOOL_PREFIX)
        if newest.get("tsId") != page.get("newest_ts") and not ours:
            print(f"  {tag}: refused — version {newest.get('tsId')} is new since seg-fetch")
            continue
        note = (f"Zeilensegmentierung {model} (kraken), {n} Zeilen, ohne Text — Vergleich der "
                f"Segmentierer, Cyro 2.12.2026")
        res = tp.post_pagexml(ts, colid, docid, nr, xml, status="IN_PROGRESS", note=note,
                              parent_ts=page.get("newest_ts"), tool_name=f"{TOOL_PREFIX} {model}")
        done[tag] = res.get("tsId") if isinstance(res, dict) else "posted"
        (root / "uploaded.json").write_text(json.dumps(done, indent=1), encoding="utf-8")
        print(f"  {tag}: {n} line(s) posted")
    return 0


def add_parser(sub) -> None:
    f = sub.add_parser("seg-fetch", help="page images of untranscribed pages, for a segmenter elsewhere")
    f.add_argument("--out", required=True)
    f.add_argument("--collection", required=True)
    f.add_argument("--doc", required=True)
    f.add_argument("--pages", default=None)
    f.add_argument("--title-prefix", default="A_V_14")
    f.set_defaults(func=fetch)
    u = sub.add_parser("seg-upload", help="segmentations from the handoff dataset, one version per model")
    u.add_argument("--out", required=True)
    u.add_argument("--collection", required=True)
    u.add_argument("--doc", required=True)
    u.add_argument("--models", default=None, help="only these (comma-separated)")
    u.add_argument("--upload", action="store_true", help="post (dry run without)")
    u.set_defaults(func=upload)
