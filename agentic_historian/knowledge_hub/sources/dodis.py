"""dodis.py — KG-7 (#651): Dodis in den Bestandsgraphen.

    python -m knowledge_hub.sources.dodis --db /home/tobias/mcp/data/dodis.db --out build/dodis.nt
    python -m knowledge_hub.sources.dodis --db … --out … --limit 500 --validate

Liest ``dodis.db`` (Schema in ``dodis_mcp/build_db.py``, Open-Data-Export 2024)
direkt — die MCP-Schnittstelle liefert an ``get_document`` Namen ohne Ids.
Gemessen 14.10.2026: 48 001 Dokumente (47 236 datiert), 64 352 Personen ohne
GND/Wikidata, 12 326 Orte (12 110 mit Koordinaten, 3 217 mit Wikidata), 1 379
Themen; 341 553 Dokument–Person-Kanten (mention 251 883, signatory 31 791,
author 28 272, adressee 22 663, address_of_copy 6 944), 372 122 Orts- und
129 123 Themen-Kanten.

Mapping (docs/KG_BESTANDSGRAPH_MAPPING.md): Dokument E31 mit owl:sameAs
dodis.ch/<id>, Datierung an der E65 Creation (P4), Typ als E55; Person E21 mit
owl:sameAs dodis.ch/P<id>; jede Verknüpfung P67; author → E65/P14; die drei
anderen Rollen → E13 mit P177-Rollentyp; Orte E53 mit geo + Wikidata; Themen
E55 über P129. Eine Kante auf eine Id ohne Datensatz wird gezählt
(``withheld``), nie zu einem Knoten erfunden.

**Personen und Normdaten (#830).** Dodis selbst führt keine GND/Wikidata, aber
Wikidata führt die Dodis-Id (P701): ``knowledge_hub/crosswalks/dodis_wikidata.json``
(gebaut von ``crosswalks/dodis_wikidata.py``, 17.11.2026: 7 675 Personen) gibt
je Person Wikidata, GND, HLS und VIAF als ``owl:sameAs``. Damit erreicht die
Human-Lineage-Schicht Dodis-Personen. Eine Dodis-Id, die Wikidata zwei Items
gibt, bekommt nichts. ``--no-wikidata-map`` baut ohne.

**Lebensjahre im Namen.** Der Export schreibt bei 7 113 der 64 352 Personen
die Lebensjahre mitten in den Namen: «Albert (1890-1969) Pictet», «Raymond
(1886-) Chauvet», «Renée (-2000) Bordier» — und 2 042-mal ohne schliessende
Klammer: «Ettore (1915- Tenchio». ``split_life_years`` nimmt sie heraus: der
Name wird «Ettore Tenchio», die Jahre werden E67 Birth / E69 Death (Jahr). Am
HLS gemessen (20.12.2026, Personen mit HLS-Kennung): 1 752 von 1 767
Geburtsjahren und 1 644 von 1 652 Todesjahren stimmen auf ein Jahr — es sind
Lebensjahre. Die Abweichungen sind falsche Gleichsetzungen in der
Konkordanz (Hans Holbein d. Ä./d. J.), nicht falsche Jahre. Ein Zusatz ohne
Jahr bleibt im Namen: «Leopold I. (Belgien)».
"""

from __future__ import annotations

import argparse
import calendar
import json
import re
from datetime import date
import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

from rdflib import Literal

from knowledge_hub import bestandsgraph as bg
from knowledge_hub.sources._common import (
    ExportReport, git_commit, now, validate_graph, write_manifest, write_sorted_ntriples,
)

#: The crosswalk of #830; ``None`` builds without it.
WIKIDATA_MAP = Path(__file__).resolve().parents[1] / "crosswalks" / "dodis_wikidata.json"
SAME_AS = {"wikidata": "https://www.wikidata.org/entity/{}", "gnd": "https://d-nb.info/gnd/{}",
           "hls": "https://hls-dhs-dss.ch/de/articles/{}/", "viaf": "https://viaf.org/viaf/{}"}


def load_wikidata_map(path: Path | None) -> dict[str, dict]:
    if path is None:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8")).get("persons", {})


DATASET = bg.Dataset(
    "dodis", "Dodis — Diplomatische Dokumente der Schweiz, Open Data",
    "dodis-opendata-2024.sql (Export 2024)", "https://opendata.dodis.ch/")
WD = "https://www.wikidata.org/entity/{id}"
#: Dodis-Rollen → was der Graph daraus macht. ``author`` ist Autorschaft (E65);
#: die drei anderen sind Zuweisungen (E13). Nur was hier steht, wird gebaut —
#: eine neue Rolle im Export ist eine Entscheidung, keine stille Übernahme.
ROLES = {"author": "author", "signatory": "role", "adressee": "role", "address_of_copy": "role"}
_DMY = re.compile(r"^\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\s*$")
_MY = re.compile(r"^\s*(\d{1,2})\.(\d{4})\s*$")
_Y = re.compile(r"^\s*(\d{4})\s*$")


def _date_bounds(doc_date: Optional[str], year: Optional[int]) -> tuple[Optional[str], Optional[str]]:
    """So genau wie die Quelle: «21.7.1955» → ein Tag, «7.1955» → ein Monat,
    «1955» oder nur ``year`` → ein Jahr. Alles andere ist kein Datum."""
    s = (doc_date or "").strip()
    m = _DMY.match(s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            date(y, mo, d)
        except ValueError:
            pass            # «31.2.1955» ist kein Tag; das Jahr darunter bleibt
        else:
            return f"{y:04d}-{mo:02d}-{d:02d}", f"{y:04d}-{mo:02d}-{d:02d}"
    m = _MY.match(s)
    if m:
        mo, y = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12:
            # calendar, nicht eine Tabelle: «2.1955» endete mit einer Tabelle am
            # 29. Februar 1955 — ein Datum, das rdflib beim Vollbau zweimal
            # abgewiesen hat (ValueError: day is out of range for month).
            last = calendar.monthrange(y, mo)[1]
            return f"{y:04d}-{mo:02d}-01", f"{y:04d}-{mo:02d}-{last:02d}"
    m = _Y.match(s)
    if m:
        y = int(m.group(1))
        return f"{y:04d}-01-01", f"{y:04d}-12-31"
    if year:
        return f"{int(year):04d}-01-01", f"{int(year):04d}-12-31"
    return None, None


def export(db: Path, out: Path, *, limit: Optional[int] = None,
           validate: bool = False, shacl: bool = False,
           commit: Optional[str] = None,
           wikidata_map: Path | None = WIKIDATA_MAP) -> ExportReport:
    t0 = time.monotonic()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    q = con.execute
    b = bg.Build(DATASET)
    rep = ExportReport(source="dodis", built_at=now(), db=str(db), destination=str(out),
                       commit=commit or git_commit())
    counts = {"documents": 0, "persons": 0, "places": 0, "topics": 0,
              "mentions_person": 0, "authors": 0, "roles": 0,
              "mentions_place": 0, "about": 0, "persons_wikidata": 0, "persons_gnd": 0,
              "persons_hls": 0, "persons_viaf": 0, "births": 0, "deaths": 0,
              "life_years_unclear": 0}
    crosswalk = load_wikidata_map(wikidata_map)
    held = {"dangling_persons": 0, "dangling_places": 0, "dangling_topics": 0,
            "unknown_roles": 0, "undated_documents": 0}

    # Dokumente, in Id-Reihenfolge; --limit nimmt die ersten n.
    docs = q("SELECT id, title, doc_date, year, doc_type FROM documents ORDER BY CAST(id AS INTEGER), id").fetchall()
    if limit is not None:
        docs = docs[:limit]
    doc_ids = {r["id"] for r in docs}
    doc_uri: dict[str, object] = {}
    for r in docs:
        begin, end = _date_bounds(r["doc_date"], r["year"])
        if begin is None:
            held["undated_documents"] += 1
        u = b.document(r["id"], (r["title"] or f"Dodis {r['id']}").strip(),
                       same_as=[f"https://dodis.ch/{r['id']}"])
        if begin is not None:
            _exact_span(b, b.creation(u), begin, end)
        if r["doc_type"]:
            b.g.add((u, bg.CRM["P2_has_type"], b.type_(r["doc_type"].strip(), "document-type")))
        doc_uri[r["id"]] = u
        counts["documents"] += 1

    # Personen: nur die, die ein gebautes Dokument verknüpft (bei --limit), sonst alle.
    persons = {r["id"]: r for r in q("SELECT id, name, last_name, first_name FROM persons").fetchall()}
    places = {r["id"]: r for r in q("SELECT id, name, country_code, latitude, longitude, wikidata_id FROM places").fetchall()}
    tags = {r["id"]: r for r in q("SELECT id, name FROM tags").fetchall()}
    person_uri: dict[str, object] = {}
    place_uri: dict[str, object] = {}
    topic_uri: dict[str, object] = {}

    def person_node(pid: str):
        if pid in person_uri:
            return person_uri[pid]
        p = persons.get(pid)
        if p is None:
            return None
        raw = (p["name"] or " ".join(x for x in (p["first_name"], p["last_name"]) if x) or f"P{pid}").strip()
        label, born, died, unclear = split_life_years(raw)
        ids = crosswalk.get(str(pid), {})
        same = [f"https://dodis.ch/P{pid}"] + [SAME_AS[k].format(ids[k]) for k in SAME_AS if ids.get(k)]
        u = b.person(pid, label, same_as=same)
        if unclear:
            # Das Jahr ist weder als Geburt noch als Tod ausgewiesen: es bleibt
            # sichtbar, in der Schreibung der Quelle, aber nicht als Ereignis.
            b.g.add((u, bg.CRM["P3_has_note"], Literal(f"Name in Dodis: {raw}")))
            counts["life_years_unclear"] += 1
        if born:
            b.birth(u, when=born)
            counts["births"] += 1
        if died:
            b.death(u, when=died)
            counts["deaths"] += 1
        person_uri[pid] = u
        counts["persons"] += 1
        for k in SAME_AS:
            if ids.get(k):
                counts[f"persons_{k}"] += 1
        return u

    def place_node(plid: str):
        if plid in place_uri:
            return place_uri[plid]
        p = places.get(plid)
        if p is None:
            return None
        # Dodis führt die Wikidata-Id ohne «Q» («30» für Q30, gemessen an der
        # Fixture); die URI braucht es.
        same = [WD.format(id=_qid(p["wikidata_id"]))] if p["wikidata_id"] else []
        lat = p["latitude"] if p["latitude"] is not None else None
        lon = p["longitude"] if p["longitude"] is not None else None
        u = b.place(plid, (p["name"] or "").strip() or None, lat=lat, lon=lon, same_as=same)
        place_uri[plid] = u
        counts["places"] += 1
        return u

    def topic_node(tid: str):
        if tid in topic_uri:
            return topic_uri[tid]
        t = tags.get(tid)
        if t is None:
            return None
        u = b.topic(tid, (t["name"] or f"T{tid}").strip())
        topic_uri[tid] = u
        counts["topics"] += 1
        return u

    for r in q("SELECT document_id, person_id, relationship_type FROM document_persons "
               "ORDER BY document_id, person_id, relationship_type").fetchall():
        du = doc_uri.get(r["document_id"])
        if du is None:
            continue
        pu = person_node(r["person_id"])
        if pu is None:
            held["dangling_persons"] += 1
            continue
        b.mention(du, pu)
        counts["mentions_person"] += 1
        kind = ROLES.get(r["relationship_type"])
        if kind == "author":
            b.author(du, pu); counts["authors"] += 1
        elif kind == "role":
            b.role(du, pu, r["relationship_type"]); counts["roles"] += 1
        elif r["relationship_type"] != "mention":
            held["unknown_roles"] += 1
    for r in q("SELECT document_id, place_id FROM document_places ORDER BY document_id, place_id").fetchall():
        du = doc_uri.get(r["document_id"])
        if du is None:
            continue
        plu = place_node(r["place_id"])
        if plu is None:
            held["dangling_places"] += 1
            continue
        b.mention(du, plu); counts["mentions_place"] += 1
    for r in q("SELECT document_id, tag_id FROM document_tags ORDER BY document_id, tag_id").fetchall():
        du = doc_uri.get(r["document_id"])
        if du is None:
            continue
        tu = topic_node(r["tag_id"])
        if tu is None:
            held["dangling_topics"] += 1
            continue
        b.about(du, tu); counts["about"] += 1
    if limit is None:
        # Ohne --limit gehören auch Personen/Orte/Themen ohne Dokument in den Graphen:
        # sie sind Teil des Bestands, nur unverknüpft.
        for pid in sorted(persons, key=lambda x: (len(x), x)):
            person_node(pid)
        for plid in sorted(places, key=lambda x: (len(x), x)):
            place_node(plid)
        for tid in sorted(tags, key=lambda x: (len(x), x)):
            topic_node(tid)
    b.activity("Dodis-Export (KG-7)", commit=rep.commit or None, started=rep.built_at, ended=now())
    con.close()

    rep.counts = counts
    rep.withheld = held
    if validate:
        rep.validation = validate_graph(b.g, shacl=shacl)
    rep.triples = write_sorted_ntriples(b.g, out)
    rep.seconds = time.monotonic() - t0
    write_manifest(rep, out)
    return rep


def _qid(raw: str) -> str:
    v = str(raw).strip()
    return v if v.upper().startswith("Q") else f"Q{v}"


#: Ein Jahr oder ein Datum «28.11.1885», wie die Namen sie tragen.
_DATE = r"(?:\d{1,2}\.\d{1,2}\.\s*)?\d{3,4}"
#: «Vorname (1890-1969) Nachname», auch «(1886-)», «(-2000)», «(1915- Nachname»
#: (Klammer fehlt), «(*1911)» (Stern = geboren), «(*-1956)», Leerzeichen um
#: den Strich, ein Zusatz danach: «(1861-1948) Ferdinand I. (Bulgarien)».
_LIFE = re.compile(rf"^(?P<pre>.*?)\s*\(\s*(?P<star>\*)?\s*(?P<born>{_DATE})?\s*(?P<dash>-)?"
                   rf"\s*(?P<died>{_DATE})?\s*[.)]?\s*(?P<post>.*)$")


def _iso(value: Optional[str]) -> Optional[str]:
    """«1915» bleibt ein Jahr, «6.12.1894» wird «1894-12-06»."""
    if not value:
        return None
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.\s*(\d{3,4})", value)
    if m:
        return f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return value


def split_life_years(name: str) -> tuple[str, Optional[str], Optional[str], bool]:
    """``"Ettore (1915- Tenchio"`` → ``("Ettore Tenchio", "1915", None, False)``.

    Das vierte Feld sagt, ob ein Jahr im Namen stand, das weder Strich noch
    Stern als Geburt oder Tod ausweist («Louis (1878) Kollros»): der Name wird
    bereinigt, ein Ereignis wird nicht erfunden.
    """
    raw = (name or "").strip()
    m = _LIFE.match(raw)
    if not m or not (m["born"] or m["died"]):
        return raw, None, None, False
    clean = " ".join(f"{m['pre']} {m['post']}".split()) or raw
    if m["dash"]:
        return clean, _iso(m["born"]), _iso(m["died"]), False
    if m["star"]:
        return clean, _iso(m["born"]), None, False
    return clean, None, None, True


def _exact_span(b: bg.Build, subject, begin: str, end: str) -> None:
    """Tag- oder Monatsgenau: P82a/P82b direkt, nicht über das Jahr."""
    from rdflib import Literal, URIRef, RDF, XSD
    u = URIRef(str(subject) + "/time-span")
    b.g.add((subject, bg.CRM["P4_has_time-span"], u))
    b.g.add((u, RDF.type, bg.CRM["E52_Time-Span"]))
    b.g.add((u, bg.CRM["P82a_begin_of_the_begin"], Literal(begin, datatype=XSD.date)))
    b.g.add((u, bg.CRM["P82b_end_of_the_end"], Literal(end, datatype=XSD.date)))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--limit", type=int, default=None, help="nur die ersten n Dokumente")
    ap.add_argument("--validate", action="store_true", help="KG-6-Prüfung (ohne SHACL) mitlaufen lassen")
    ap.add_argument("--shacl", action="store_true", help="auch SHACL — nur für kleine Graphen")
    ap.add_argument("--commit", default=None,
                    help="der Commit, der gebaut hat — wo das Paket ohne Git-Checkout läuft (idhefix)")
    ap.add_argument("--wikidata-map", type=Path, default=WIKIDATA_MAP,
                    help="Dodis-Person → Wikidata/GND/HLS/VIAF (#830); Standard: der eingecheckte")
    ap.add_argument("--no-wikidata-map", action="store_true", help="ohne den Abgleich bauen")
    args = ap.parse_args(argv)
    rep = export(args.db, args.out, limit=args.limit, validate=args.validate, shacl=args.shacl,
                 commit=args.commit,
                 wikidata_map=None if args.no_wikidata_map else args.wikidata_map)
    print(rep.render())
    return 0 if (not args.validate or rep.validation.get("ok")) else 1


if __name__ == "__main__":
    sys.exit(main())
