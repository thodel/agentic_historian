"""``pipeline.py uncertain``: which external readings of a run deserve a second look.

4.12.2026, measured on 41 pages with corrected text (A V 1443-1447, Carbon):
the one feature that predicts Carbon's error is how much it rewrote the
recognition it was given — the CER between machine.xml and the reading
(Spearman 0.71). Unreadable marks, " ‖ " lines, empty lines, answer length and
a retry predicted next to nothing (|rho| <= 0.25). Taking the top quarter by
that change caught 6 of the 10 worst pages (mean CER 21 % against 16 % for the
rest) — a filter, not a verdict.

Within one run the recognition comes from one model, so pages are ranked by
change inside the run; pages with a hard sign (no usable answer, a wrong line
count, a retry, lines with an unnumbered neighbour, unreadable words) are
always listed. Writes ``uncertain.json`` and ``uncertain.md``; reads only.
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path


def page_signals(machine: list[str], reading: dict) -> dict:
    from ruemlang import external_pages as ep

    lines = reading.get("lines") or []
    text, mt = "\n".join(lines), "\n".join(machine)
    flags = []
    if reading.get("problem"):
        flags.append(f"Problem: {reading['problem']}")
    if reading.get("retried"):
        flags.append("zweite Anfrage")
    if reading.get("extra_text_lines"):
        flags.append(f"‖ in Zeile(n) {', '.join(map(str, reading['extra_text_lines']))}")
    if "[...]" in text:
        flags.append(f"{text.count('[...]')}× [...]")
    return {"change": (ep.cer(mt, text) if mt.strip() and lines else None),
            "lines": len(lines), "flags": flags}


def rank(pages: dict[int, dict], share: float) -> list[dict]:
    """Pages to look at again, most doubtful first: every flagged page, and the
    top ``share`` by change within the run."""
    changes = sorted(p["change"] for p in pages.values() if p["change"] is not None)
    if not changes:
        return []
    k = max(1, round(len(changes) * share))
    cut = changes[-k]
    med = statistics.median(changes)
    out = []
    for nr, p in pages.items():
        high = p["change"] is not None and p["change"] >= cut
        if not (high or p["flags"] or p["change"] is None):
            continue
        reasons = list(p["flags"])
        if p["change"] is None:
            reasons.insert(0, "keine Lesung")
        elif high:
            reasons.insert(0, f"Umschreib-Anteil {100 * p['change']:.0f} % (Median {100 * med:.0f} %)")
        out.append({"page": nr, "change": p["change"], "reasons": reasons})
    return sorted(out, key=lambda e: (e["change"] is not None, -(e["change"] or 0)))


def run(args) -> int:
    from ruemlang import external_pages as ep

    root = Path(args.out)
    pages = {}
    for d in sorted(root.glob("doc*_p*")):
        r, m = d / "reading.json", d / "machine.xml"
        if not r.exists() or not m.exists():
            continue
        nr = int(d.name.rsplit("_p", 1)[1])
        pages[nr] = page_signals(ep._texts(m.read_text(encoding="utf-8")),
                                 json.loads(r.read_text(encoding="utf-8")))
    picked = rank(pages, args.share)
    (root / "uncertain.json").write_text(json.dumps(
        {"pages_read": len(pages), "share": args.share, "picked": picked}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    md = [f"# {root.name}: Lesungen für einen zweiten Blick", "",
          f"{len(picked)} von {len(pages)} gelesenen Seiten (oberste {int(args.share * 100)} % nach "
          f"Umschreib-Anteil, dazu alle mit Warnzeichen).", "",
          "| Seite | Umschreib-Anteil | Gründe |", "|---:|---:|---|"]
    for e in picked:
        change = "–" if e["change"] is None else f"{100 * e['change']:.0f} %"
        md.append(f"| {e['page']} | {change} | {'; '.join(e['reasons'])} |")
    (root / "uncertain.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return 0


def add_parser(sub) -> None:
    u = sub.add_parser("uncertain", help="external readings that deserve a second look (reads only)")
    u.add_argument("--out", required=True, help="the run directory")
    u.add_argument("--share", type=float, default=0.25,
                   help="share of pages taken by change within the run (default 0.25)")
    u.set_defaults(func=run)
