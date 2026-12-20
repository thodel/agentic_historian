"""Schritt 2: das Wirkungsfenster jeder Person aus dem Bestandsgraphen.

    python -m knowledge_hub.verknuepfung.fenster --endpoint http://127.0.0.1:7019/ --out fenster.tsv

Lebensdaten haben nur HLS, HBLS, SIKART, SSRQ, MLS, KF und Teile der QSG. Datierte Stücke haben fast
alle Bestände: Das früheste und das späteste Stück, das eine Person nennt, an sie schreibt oder von
ihr geschrieben ist, geben ein Fenster, in dem sie lebte. Je Person:

* ``geburt``/``tod`` — Jahre aus E67/E69 (falls vorhanden)
* ``von``/``bis``/``stuecke`` — Jahre aus den E65 der Stücke (P67 Nennung, P14 Autorschaft, E13-Rolle)

Abfragen nur über QLever (nie den ganzen Graphen in rdflib laden). Ein Bestand je Abfrage, damit keine
an die 30-s-Grenze des Endpunkts stösst.
"""

from __future__ import annotations

import argparse
import re
import csv
import io
import urllib.parse
import urllib.request
from pathlib import Path

PREFIX = """PREFIX crm: <http://www.cidoc-crm.org/cidoc-crm/>
"""
ID = "https://tei.dh.unibe.ch/id/"

Q_DOCS = PREFIX + """SELECT ?p (MIN(YEAR(?b)) AS ?von) (MAX(YEAR(?e)) AS ?bis) (COUNT(DISTINCT ?d) AS ?n) WHERE {
  { ?d crm:P67_refers_to ?p } UNION { ?c0 crm:P94_has_created ?d ; crm:P14_carried_out_by ?p }
  UNION { ?r crm:P140_assigned_attribute_to ?d ; crm:P141_assigned ?p }
  ?p a crm:E21_Person .
  FILTER(STRSTARTS(STR(?p), "%(prefix)s"))
  ?c crm:P94_has_created ?d ; crm:P4_has_time-span ?ts .
  ?ts crm:P82a_begin_of_the_begin ?b ; crm:P82b_end_of_the_end ?e .
} GROUP BY ?p"""

Q_LIFE = PREFIX + """SELECT ?p (MIN(YEAR(?gb)) AS ?geburt) (MAX(YEAR(?te)) AS ?tod) WHERE {
  ?p a crm:E21_Person .
  FILTER(STRSTARTS(STR(?p), "%(prefix)s"))
  OPTIONAL { ?g crm:P98_brought_into_life ?p ; crm:P4_has_time-span/crm:P82a_begin_of_the_begin ?gb }
  OPTIONAL { ?t crm:P100_was_death_of ?p ; crm:P4_has_time-span/crm:P82b_end_of_the_end ?te }
} GROUP BY ?p"""

#: Membership-Zeiten (Ratslisten: jede Amtszeit eine C5 mit P4)
Q_MEMB = PREFIX + """PREFIX slc: <https://sdhss.org/ontology/social-life-core/>
SELECT ?p (MIN(YEAR(?b)) AS ?von) (MAX(YEAR(?e)) AS ?bis) (COUNT(DISTINCT ?m) AS ?n) WHERE {
  ?m a slc:C5 ; slc:P1 ?p ; crm:P4_has_time-span ?ts .
  FILTER(STRSTARTS(STR(?p), "%(prefix)s"))
  ?ts crm:P82a_begin_of_the_begin ?b ; crm:P82b_end_of_the_end ?e .
} GROUP BY ?p"""

#: Woher das Fenster eines Bestands kommt. Lexika datieren ihre Artikel mit dem Erscheinungsjahr
#: (HBLS 1921–1934, HLS 2002–, MLS je Lexikon): das ist keine Lebenszeit, nur Lebensdaten zählen.
#: Listen haben ein Dokument für alle Jahre; dort zählen die Amtszeiten (C5).
WINDOW_FROM = {"hls": None, "hbls": None, "mls": None, "sikart": None,
               "zhrat": "memberships", "qsg": "memberships"}

Q_HOLDINGS = """SELECT DISTINCT ?ds WHERE { ?p a <http://www.cidoc-crm.org/cidoc-crm/E21_Person> .
  BIND(REPLACE(STR(?p), "^https://tei.dh.unibe.ch/id/([^/]+)/.*$", "$1") AS ?ds) }"""


def query(endpoint: str, q: str, timeout: str = "30s") -> list[dict]:
    data = urllib.parse.urlencode({"query": q, "timeout": timeout, "send": "10000000"}).encode()
    req = urllib.request.Request(endpoint, data=data, headers={"Accept": "text/tab-separated-values"})
    with urllib.request.urlopen(req, timeout=120) as r:
        text = r.read().decode("utf-8")
    rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    head = [h.lstrip("?") for h in rows[0]]
    return [dict(zip(head, (_plain(v) for v in row))) for row in rows[1:]]


def _plain(v: str) -> str:
    v = v.strip()
    if v.startswith("<") and v.endswith(">"):
        return v[1:-1]
    if v.startswith('"'):
        return v[1:v.rindex('"')] if v.count('"') >= 2 else v[1:]
    return re.sub(r"@[a-z]{2,3}(-[A-Za-z]+)?$", "", v)       # «Rudolf@de»: Sprachmarke ab


def run(endpoint: str) -> list[dict]:
    holdings = sorted(r["ds"] for r in query(endpoint, Q_HOLDINGS))
    out: dict[str, dict] = {}
    for h in holdings:
        prefix = f"{ID}{h}/person/"
        for r in query(endpoint, Q_LIFE % {"prefix": prefix}):
            out[r["p"]] = {"p": r["p"], "bestand": h, "geburt": r.get("geburt", ""), "tod": r.get("tod", ""),
                           "von": "", "bis": "", "stuecke": "0"}
        how = WINDOW_FROM.get(h, "documents")
        if how is None:
            continue
        for r in query(endpoint, (Q_MEMB if how == "memberships" else Q_DOCS) % {"prefix": prefix}):
            row = out.setdefault(r["p"], {"p": r["p"], "bestand": h, "geburt": "", "tod": ""})
            row.update(von=r["von"], bis=r["bis"], stuecke=r["n"])
    return sorted(out.values(), key=lambda r: r["p"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--endpoint", default="http://127.0.0.1:7019/")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    rows = run(a.endpoint)
    cols = ["p", "bestand", "geburt", "tod", "von", "bis", "stuecke"]
    with a.out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, cols, delimiter="\t", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    from collections import Counter
    c = Counter()
    for r in rows:
        c[r["bestand"], "personen"] += 1
        c[r["bestand"], "lebensdaten"] += bool(r["geburt"] or r["tod"])
        c[r["bestand"], "fenster"] += bool(r["von"])
        c[r["bestand"], "irgendein_jahr"] += bool(r["geburt"] or r["tod"] or r["von"])
    for h in sorted({k[0] for k in c}):
        print(f"{h:12} {c[h, 'personen']:>7} Lebensdaten {c[h, 'lebensdaten']:>7}  Fenster {c[h, 'fenster']:>7}  "
              f"irgendein Jahr {c[h, 'irgendein_jahr']:>7}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
