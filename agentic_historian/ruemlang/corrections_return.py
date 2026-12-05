"""Lines corrected on tei go back to Transkribus as a new version (thodel/reformation#101).

The step ``pipeline.py corrections-return``. The correction page
(``correction_web``, https://tei.dh.unibe.ch/korrektur/) stores the saves; the
hourly import in thodel/reformation writes them into the edition and marks the
page ``source: korrektur:<reading>`` in its ``sync_state.json``, keeping the
Transkribus transcript id the correction was made on. tei's checkout of the
edition (``/srv/reformation``, pulled hourly) is therefore what this reads: no
database, no run folders — the corrected PAGE XML is the edition's file.

Per marked page, against the page's version history in Transkribus:

* the newest version is still the one the correction was made on → **post**
  the edition's PAGE XML as a new version on top of it (``parent``), with that
  version's status (NEW becomes IN_PROGRESS), so the edition's sync, which
  prefers status before recency, picks the new version;
* the newest version has the same line texts → **back** already; nothing to do
  (the next sync then ends the page's protection);
* the newest version has other text → **conflict**: someone worked on the page
  in Transkribus meanwhile; nothing is posted, a person decides.

Dry run unless ``--upload``. ``corrections_return.json``/``.md`` in ``--out``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from correction_web.pages import VOLUMES, parse

COLLECTION = 2313234            # Bern_Reformation, all five manuscripts
DEFAULT_EDITION = Path("/srv/reformation/data/disputation")
PREFIX = "korrektur:"
TOOL = "agentic_historian korrektur tei"


def texts(xml_text: str) -> list[str]:
    return [ln["text"] for ln in parse(xml_text)["lines"] if ln["text"]]


def marked_pages(edition: Path, volume: str) -> list[dict]:
    """The pages of a volume whose text came from the correction page."""
    state_file = edition / volume / "sync_state.json"
    if not state_file.exists():
        return []
    state = json.loads(state_file.read_text(encoding="utf-8")).get("pages") or {}
    out = []
    for nr, rec in state.items():
        if isinstance(rec, dict) and str(rec.get("source") or "").startswith(PREFIX):
            out.append({"page": int(nr), "base_ts": rec.get("ts_id"),
                        "status": rec.get("status"), "source": rec["source"],
                        "xml": edition / volume / "pagexml" / f"page_{int(nr)}.xml"})
    return sorted(out, key=lambda p: p["page"])


def decide(page: dict, versions: list[dict], fetch: Callable[[str], str]) -> dict:
    """What to do with one marked page, given its Transkribus versions (newest first)."""
    local = page["xml"].read_text(encoding="utf-8")
    status = (page.get("status") or "IN_PROGRESS").upper()
    out = {"page": page["page"], "source": page["source"], "base_ts": page["base_ts"],
           "status": "IN_PROGRESS" if status == "NEW" else status,
           "lines": len(texts(local))}
    if not versions:
        return {**out, "action": "conflict", "why": "Transkribus kennt die Seite nicht"}
    newest = versions[0]
    out["newest_ts"] = newest.get("tsId")
    if page["base_ts"] is not None and newest.get("tsId") == page["base_ts"]:
        return {**out, "action": "post"}
    if newest.get("url") and texts(fetch(newest["url"])) == texts(local):
        return {**out, "action": "back"}
    who = newest.get("userName") or newest.get("toolName") or "?"
    return {**out, "action": "conflict",
            "why": f"neuere Version {newest.get('tsId')} ({newest.get('status')}, {who}) mit anderem Text"}


def run(args) -> int:
    edition = Path(args.edition_root)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    volumes = [args.volume] if args.volume else list(VOLUMES)
    todo = {v: marked_pages(edition, v) for v in volumes}
    todo = {v: p for v, p in todo.items() if p}
    report: dict = {"upload": bool(args.upload), "volumes": {}}
    if not todo:
        print("Keine auf tei korrigierten Seiten im Edition-Checkout.")
    else:
        from ruemlang import pipeline as pl
        from ruemlang import transkribus_pages as tp
        ts = pl._login()
        for volume, pages in todo.items():
            docid = VOLUMES[volume]["docid"]
            history = tp.transcript_history(ts, COLLECTION, docid)
            rows = []
            for page in pages:
                row = decide(page, history.get(page["page"]) or [], lambda url: ts.get(url).text)
                if row["action"] == "post" and args.upload:
                    note = f"Zeilenkorrektur tei ({row['source']}), {row['lines']} Zeilen"
                    res = tp.post_pagexml(ts, COLLECTION, docid, page["page"],
                                          page["xml"].read_text(encoding="utf-8"),
                                          status=row["status"], note=note,
                                          parent_ts=page["base_ts"], tool_name=TOOL)
                    row["posted"] = res.get("tsId") or True
                rows.append(row)
                print(f"{volume} p{page['page']}: {row['action']}"
                      + (f" ({row['why']})" if row.get("why") else "")
                      + (" — gepostet" if row.get("posted") else ""))
            report["volumes"][volume] = rows
    (out_dir / "corrections_return.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "corrections_return.md").write_text(render(report), encoding="utf-8")
    return 0


def render(report: dict) -> str:
    lines = ["# Korrekturen von tei zurück nach Transkribus", "",
             "Hochgeladen." if report["upload"] else "Probelauf: nichts gepostet.", ""]
    for volume, rows in report["volumes"].items():
        lines += [f"## {VOLUMES[volume]['label']}", "", "| Seite | Aktion | Status | Grund |",
                  "|---|---|---|---|"]
        lines += [f"| {r['page']} | {r['action']}{' ✓' if r.get('posted') else ''} | {r['status']} "
                  f"| {r.get('why', '')} |" for r in rows]
        lines.append("")
    return "\n".join(lines) + "\n"


def add_parser(sub) -> None:
    p = sub.add_parser("corrections-return",
                       help="auf tei korrigierte Seiten als neue Version nach Transkribus "
                            "(Probelauf ohne --upload)")
    p.add_argument("--out", required=True, help="where the report goes (a run directory)")
    p.add_argument("--edition-root", default=str(DEFAULT_EDITION),
                   help=f"tei's reformation checkout, data/disputation (default {DEFAULT_EDITION})")
    p.add_argument("--volume", choices=list(VOLUMES), default=None)
    p.add_argument("--upload", action="store_true", help="post; without it nothing is written to Transkribus")
    p.set_defaults(func=run)
