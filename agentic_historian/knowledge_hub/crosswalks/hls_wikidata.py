"""hls_wikidata.py — HLS-Kennung → Wikidata, GND (20.12.2026).

    python -m knowledge_hub.crosswalks.hls_wikidata \\
        --out knowledge_hub/crosswalks/hls_wikidata.json

Viele Personen im Bestandsgraphen tragen eine HLS-Kennung, aber weder GND
noch Wikidata: alle 24 277 HLS-Personen, 908 im SSRQ-Register, 116 in
Königsfelden, 48 bei Bullinger, 32 im Musiklexikon, 5 bei Escher (gemessen
20.12.2026 auf :7019). Wikidata führt die HLS-Kennung als P902 — sechsstellig
mit führenden Nullen («018054», gemessen an allen 36 489 Werten). Dieses Skript
liest die Aussagen einmal und legt sie als Konkordanz ab;
``sources/_common.link_hls_authorities`` macht daraus ``owl:sameAs``. Der
nächtliche Bau fragt Wikidata nie selbst.

Regeln, wie in ``dodis_wikidata.py``:

* das Item muss ein Mensch sein (P31 Q5);
* eine HLS-Kennung, die Wikidata zwei oder mehr Items gibt, ist
  **mehrdeutig** und bekommt nichts (aufgelistet mit den Items);
* ein Item mit zwei oder mehr HLS-Kennungen bekommt ebenfalls nichts — es
  würde zwei HLS-Personen zu einer machen (aufgelistet);
* je Schema nur ein Wert: ein Item mit zwei GND bekommt die QID, aber keine
  GND (gezählt).

Wikidata ist CC0: die Verweise gehen mit den Beständen in den Standardgraphen.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

#: QLever liefert die 25 000 Zeilen in einer Sekunde; der Wikidata Query
#: Service tut es auch, nur langsamer (``--endpoint``).
SPARQL = "https://qlever.dev/api/wikidata"
UA = "agentic-historian-crosswalk/1.0 (research; HLS-Wikidata)"

QUERY = """
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
SELECT ?item ?hls ?gnd WHERE {
  ?item wdt:P902 ?hls ; wdt:P31 wd:Q5 .
  OPTIONAL { ?item wdt:P227 ?gnd }
}
"""


def sparql_csv(query: str = QUERY, endpoint: str = SPARQL) -> str:
    req = urllib.request.Request(endpoint, data=urllib.parse.urlencode({"query": query}).encode(),
                                 headers={"Accept": "text/csv", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read().decode("utf-8")


def _hls(value: str) -> str:
    v = value.strip()
    return v.zfill(6) if v.isdigit() else v


def build(rows: Iterable[dict]) -> dict:
    items: dict[str, dict] = defaultdict(lambda: {"hls": set(), "gnd": set()})
    for r in rows:
        q = r["item"].rsplit("/", 1)[-1]
        items[q]["hls"].add(_hls(r["hls"]))
        if r.get("gnd"):
            items[q]["gnd"].add(r["gnd"].strip())
    by_hls: dict[str, list[str]] = defaultdict(list)
    for q, e in items.items():
        for h in e["hls"]:
            by_hls[h].append(q)
    persons, ambiguous, several, multi = {}, {}, {}, Counter()
    for h, qs in sorted(by_hls.items()):
        if len(qs) > 1:
            ambiguous[h] = sorted(qs)
            continue
        q = qs[0]
        if len(items[q]["hls"]) > 1:
            several[q] = sorted(items[q]["hls"])
            continue
        row = {"wikidata": q}
        gnd = items[q]["gnd"]
        if len(gnd) == 1:
            row["gnd"] = next(iter(gnd))
        elif len(gnd) > 1:
            multi["gnd"] += 1
        persons[h] = row
    return {"persons": persons, "ambiguous": ambiguous, "items_with_several_hls": several,
            "multi_valued_left_out": dict(multi)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", type=Path, help="a saved SPARQL answer instead of asking Wikidata")
    ap.add_argument("--endpoint", default=SPARQL)
    ap.add_argument("--queried", default=None, help="when the CSV was fetched (ISO), for the record")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    text = args.csv.read_text(encoding="utf-8") if args.csv else sparql_csv(endpoint=args.endpoint)
    res = build(csv.DictReader(io.StringIO(text)))
    p = res["persons"]
    doc = {"_meta": {
        "what": "HLS person IDs → Wikidata item, GND (Wikidata P902, P227; P31 Q5)",
        "queried": args.queried or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": f"Wikidata (CC0) via {args.endpoint}, query in knowledge_hub/crosswalks/hls_wikidata.py",
        "counts": {"hls_ids": len(p), "gnd": sum("gnd" in r for r in p.values()),
                   "ambiguous": len(res["ambiguous"]),
                   "items_with_several_hls": len(res["items_with_several_hls"]),
                   **{f"left_out_{k}": v for k, v in res["multi_valued_left_out"].items()}},
        "use": "sources/_common.link_hls_authorities: owl:sameAs on persons with an HLS ID and "
               "neither GND nor Wikidata; ambiguous IDs get nothing",
    }, **res}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    print(json.dumps(doc["_meta"]["counts"]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
