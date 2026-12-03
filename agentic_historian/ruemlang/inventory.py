"""``pipeline.py inventory``: which pages of a Transkribus collection lie on tei.

3.12.2026: Transkribus was offline after a security incident, and the question
was which page images of Bern_Reformation (2313234) were still at hand. They
lie in three layouts, all walked here, read-only:

- pipeline runs: ``<run>/pages/doc<docId>_p<NNNN>/image.<ext>``
- external/handoff runs: ``<run>/doc<docId>_p<NNNN>/image.orig`` (or ``image_gateway.jpg``)
- ground-truth exports: ``<tree>/A_V_14xx…_train|_test/p<NNNN>.jpg``

under ``VLM_TEST_ROOT`` and ``ATR_DATASETS_DIR`` (the page caches only with
``--caches``: they are large and partly on CIFS). The number of pages per
document, and which are corrected, come from the newest ``plan.json`` /
``page.json`` a run left — Transkribus itself is not asked.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Optional

#: Bern_Reformation (2313234): document id → (short name, the A V number in titles).
DOCS = {
    13922499: ("A_V_1443 Hertwig", "1443"),
    13922519: ("A_V_1444 Cyro", "1444"),
    13922540: ("A_V_1445 Schöni", "1445"),
    13922129: ("A_V_1446 Rümlang", "1446"),
    13922579: ("A_V_1447 Schlussredaktion", "1447"),
    14801624: ("Druck", None), 14801746: ("Druck", None), 14801761: ("Druck", None),
    16167035: ("Training_Validation_Set", None), 19711079: ("Training_Validation_Set", None),
    19713999: ("Training_Validation_Set", None),
}
BY_NUMBER = {num: doc for doc, (_, num) in DOCS.items() if num}
IMAGE = re.compile(r"(^image\.[a-z0-9]+$|^image_gateway\.jpg$|\.(jpe?g|png|tiff?|jp2)$)", re.I)
RUN_PAGE = re.compile(r"doc(\d{6,})_p(\d{3,5})")
GT_PAGE = re.compile(r"A_V_(14\d\d)[^/]*/(?:[^/]+/)*p(\d{3,5})\.(?:jpe?g|png|tiff?)$", re.I)
SKIP_DIRS = {"crops", "_from_hub", ".cache", "__pycache__", ".git"}


def classify(rel: str) -> Optional[tuple[int, int]]:
    """``(docId, page)`` for an image path inside a root, or None."""
    name = rel.rsplit("/", 1)[-1]
    if not IMAGE.search(name):
        return None
    m = RUN_PAGE.search(rel)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = GT_PAGE.search(rel)
    if m and m.group(1) in BY_NUMBER:
        return BY_NUMBER[m.group(1)], int(m.group(2))
    return None


def walk(root: Path, found: dict, budget_s: float, label: str) -> dict:
    """Add ``{(doc, page): {place, …}}`` from ``root``; stop at the time budget."""
    t0, files, stopped = time.monotonic(), 0, False
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        rel_dir = os.path.relpath(dirpath, root)
        for f in filenames:
            files += 1
            rel = f if rel_dir == "." else f"{rel_dir}/{f}"
            hit = classify(rel)
            if hit and hit[0] in DOCS:
                place = f"{label}/{rel.split('/', 1)[0]}"
                found.setdefault(hit, set()).add(place)
        if time.monotonic() - t0 > budget_s:
            stopped = True
            break
    return {"root": str(root), "files": files, "seconds": round(time.monotonic() - t0, 1),
            "stopped_by_budget": stopped}


def page_facts(root: Path) -> dict[int, dict[int, str]]:
    """``{doc: {page: status}}`` from the newest plan.json / page.json the runs left."""
    facts: dict[int, dict[int, tuple[float, str]]] = {}

    def note(d: dict, mtime: float) -> None:
        doc, nr = d.get("docid"), d.get("page_nr")
        if doc in DOCS and isinstance(nr, int):
            old = facts.setdefault(doc, {}).get(nr)
            if old is None or old[0] < mtime:
                facts[doc][nr] = (mtime, str(d.get("status") or ""))

    for plan in root.glob("*/plan.json"):
        try:
            data = json.loads(plan.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for d in data.get("pages") or []:
            note(d, plan.stat().st_mtime)
    for pj in list(root.glob("*/pages/*/page.json")) + list(root.glob("*/doc*_p*/page.json")):
        try:
            note(json.loads(pj.read_text(encoding="utf-8")), pj.stat().st_mtime)
        except (OSError, ValueError):
            continue
    return {doc: {nr: st for nr, (_, st) in pages.items()} for doc, pages in facts.items()}


def ranges(nums) -> str:
    nums = sorted(set(nums))
    out, start, prev = [], None, None
    for n in nums:
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append(f"{start}" if start == prev else f"{start}–{prev}")
            start = prev = n
    if start is not None:
        out.append(f"{start}" if start == prev else f"{start}–{prev}")
    return ", ".join(out) or "–"


def report(found: dict, facts: dict, walks: list[dict]) -> str:
    lines = ["# Bern_Reformation (2313234): Seitenbilder auf tei", "",
             "| Dokument | Seiten im Dokument | davon lokal | korrigiert (DONE/FINAL) lokal | lokal vorhanden |",
             "|---|---:|---:|---:|---|"]
    for doc, (name, _) in DOCS.items():
        have = sorted(nr for (d, nr) in found if d == doc)
        known = facts.get(doc, {})
        total = max(known) if known else None
        done = [nr for nr, st in known.items() if st.upper() in ("DONE", "FINAL")]
        done_here = len([nr for nr in done if nr in have])
        lines.append(f"| {name} ({doc}) | {total if total else '?'} | {len(have)} | "
                     f"{done_here}/{len(done) if known else '?'} | {ranges(have)} |")
    lines += ["", "## Wo", ""]
    places: dict[str, set] = {}
    for (doc, nr), where in found.items():
        for w in where:
            places.setdefault(w, set()).add((doc, nr))
    for w, pages in sorted(places.items(), key=lambda kv: -len(kv[1])):
        docs = sorted({DOCS[d][0] for d, _ in pages})
        lines.append(f"- `{w}`: {len(pages)} Seite(n) — {', '.join(docs)}")
    lines += ["", "## Durchsucht", ""]
    for w in walks:
        lines.append(f"- `{w['root']}`: {w['files']:,} Dateien, {w['seconds']} s"
                     + (" — **Zeitbudget erreicht, unvollständig**" if w["stopped_by_budget"] else ""))
    lines += ["", "Seitenzahl und Status aus den neuesten plan.json/page.json der Läufe; "
              "Transkribus selbst wurde nicht gefragt."]
    return "\n".join(lines) + "\n"


def run(args) -> int:
    import config

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    roots = [("vlm_test", Path(config.VLM_TEST_ROOT))]
    if getattr(config, "ATR_DATASETS_DIR", None):
        roots.append(("datasets", Path(config.ATR_DATASETS_DIR)))
    if args.caches:
        roots.append(("page_cache", Path(config.page_cache_dir()) if hasattr(config, "page_cache_dir")
                      else Path(config.DATA_DIR) / "page_cache"))
        if getattr(config, "ATR_PAGE_CACHE_ARCHIVE", None):
            roots.append(("page_cache_archive", Path(config.ATR_PAGE_CACHE_ARCHIVE)))
    found: dict = {}
    walks = [walk(r, found, args.budget, label) for label, r in roots if r.is_dir()]
    facts = page_facts(Path(config.VLM_TEST_ROOT))
    text = report(found, facts, walks)
    (out / "inventory.md").write_text(text, encoding="utf-8")
    (out / "inventory.json").write_text(json.dumps({
        "pages": {f"{d}_{nr}": sorted(w) for (d, nr), w in sorted(found.items())},
        "facts": {str(d): {str(k): v for k, v in p.items()} for d, p in facts.items()},
        "walks": walks}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(text)
    return 0


def add_parser(sub) -> None:
    i = sub.add_parser("inventory", help="which pages of Bern_Reformation lie on tei (read-only)")
    i.add_argument("--out", required=True)
    i.add_argument("--caches", action="store_true", help="also walk the page caches (slow)")
    i.add_argument("--budget", type=float, default=240.0, help="seconds per root")
    i.set_defaults(func=run)
