"""hls.py — das Historische Lexikon der Schweiz als Bestand im Bestandsgraphen.

    python -m knowledge_hub.sources.hls --db /home/tobias/mcp/data/hls.db --out build/hls.nt --validate

Anforderungen an den Wissensgraphen (18.12.2026), D-3: der erste neue Bestand,
«HLS (mit den 38'507 Verweisen zwischen Artikeln)». Die Abbildung Feld für Feld
steht in ``hls.md`` daneben (D-1).

Liest ``hls.db`` (Schema in ``hls_mcp``; gemessen 19.12.2026: 33 506 Artikel —
24 277 Personen, 3 867 Orte, 2 790 Themen, 2 572 Familien —, 24 169 Zeilen in
``persons``, 42 609 Verweise im ``content_html``).

**Artikel → E31 Document, sein Gegenstand → eigene Entität.** Ein HLS-Artikel ist
ein Dokument *über* eine Person, einen Ort, eine Familie, ein Thema
(``P129_is_about``). Die anderen Bestände setzen ihre Personen schon heute
``owl:sameAs`` die Artikel-URI ``https://hls-dhs-dss.ch/de/articles/<id>/``; darum
trägt hier der **Gegenstand** diese URI, nicht das Dokument — so treffen sich die
Bestände über ``owl:sameAs``, ohne dass jemand umbaut. Das Dokument trägt die
URI seiner **Fassung** (``…/<id>/<version>/``), die das HLS selbst so verlinkt,
und seine Id als E42.

**Verweise → Nennungen.** Jeder Link im Artikeltext auf einen anderen Artikel ist
eine redaktionelle Nennung (D-4): ``P67_refers_to`` vom Dokument auf den
Gegenstand des Ziels, mit ``KG_FACTOIDS=1`` dazu eine ``sdh-info:C15``. Ein Paar
zählt einmal, ein Verweis auf sich selbst nicht; ein Ziel, das nicht in der
Datenbank liegt, wird gezählt und nicht erfunden.

**Kein Text.** Weder Artikeltext noch Verweistext: das HLS ist «provider_only»
(ch-h-bot ``rights.py``), und der Graph trägt keine Volltexte. Titel, Lebensdaten
und Koordinaten sind Metadaten. Die Autorinnen und Autoren der Artikel stehen
im HTML, gehen aber nicht ein (``hls.md``: offene Frage, lebende Personen).
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

from rdflib import URIRef

from knowledge_hub import bestandsgraph as bg
from knowledge_hub.sources._common import (
    ExportReport, git_commit, now, validate_graph, write_manifest, write_sorted_ntriples,
)

LABEL = "Historisches Lexikon der Schweiz (HLS)"
SITE = "https://hls-dhs-dss.ch"
ARTICLE = SITE + "/de/articles/{id}/"
VERSION = SITE + "/de/articles/{id}/{version}/"
GROUP_TYPE = "Familie"

#: Ein Verweis im Artikeltext: ``href="/de/articles/029202/2001-06-05/"``. Die
#: Sprache steht davor, die Fassung dahinter; beides zählt nicht für das Ziel.
_LINK = re.compile(r'href="(?:https?://(?:www\.)?hls-dhs-dss\.ch)?/(?:de|fr|it)/articles/(\d{6})/')
#: Alte Form ``/de/HLS/Articles/D12345/``: kein Artikel-Id, das Ziel bleibt offen.
_LEGACY = re.compile(r'href="[^"]*/HLS/Articles/', re.I)
_YEAR = re.compile(r"^(\d{4})-\d{2}-\d{2}$")


def _version(con: sqlite3.Connection, db: Path) -> str:
    n, newest = con.execute("SELECT COUNT(*), MAX(version) FROM articles").fetchone()
    return f"{db.name}: {n} Artikel, jüngste Fassung {newest}"


def _point(lat: Optional[float], lon: Optional[float]) -> tuple[Optional[float], Optional[float]]:
    """0/0 steht in ``hls.db`` für «kein Ort» — 33 446 Artikel haben Werte,
    nur 3 867 sind Orte. Der Golf von Guinea ist keine Gemeinde."""
    if lat is None or lon is None or (lat == 0 and lon == 0):
        return None, None
    return lat, lon


def export(db: Path, out: Path, *, limit: Optional[int] = None, validate: bool = False,
           shacl: bool = False, commit: Optional[str] = None) -> ExportReport:
    t0 = time.monotonic()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    q = con.execute
    # Mit Schrägstrich: die SHACL-Form erlaubt owl:sameAs nur auf «Host/…».
    b = bg.Build(bg.Dataset("hls", LABEL, _version(con, db), uri=SITE + "/"))
    rep = ExportReport(source="hls", built_at=now(), db=str(db), destination=str(out),
                       commit=commit or git_commit())
    counts = {"documents": 0, "persons": 0, "places": 0, "places_with_point": 0,
              "families": 0, "topics": 0, "births": 0, "deaths": 0, "links": 0,
              "linked_documents": 0}
    held = {"links_to_self": 0, "links_unresolved": 0, "links_legacy_form": 0,
            "links_repeated": 0, "unknown_category": 0}

    rows = q("SELECT id, version, title, category, lat, lon, birth_date, death_date "
             "FROM articles ORDER BY id").fetchall()
    if limit is not None:
        rows = rows[:limit]
    life = {r["article_id"]: r for r in q("SELECT article_id, birth_date, death_date FROM persons")}

    # ── Durchgang 1: Gegenstand und Dokument je Artikel ──────────────────
    # Alle Gegenstände zuerst: ein Verweis zeigt auf den Gegenstand eines
    # anderen Artikels, und der muss als Knoten mit Typ stehen.
    subject: dict[str, URIRef] = {}
    document: dict[str, URIRef] = {}
    for a in rows:
        aid, title, cat = a["id"], a["title"], a["category"]
        url = ARTICLE.format(id=aid)
        ident = ("hls", aid)
        if cat == "bio":
            s = b.person(aid, title, same_as=[url], identifier=ident)
            counts["persons"] += 1
            p = life.get(aid)
            born = (p["birth_date"] if p else None) or a["birth_date"]
            died = (p["death_date"] if p else None) or a["death_date"]
            if born:
                b.birth(s, when=born)
                counts["births"] += 1
            if died:
                b.death(s, when=died)
                counts["deaths"] += 1
        elif cat == "geo":
            lat, lon = _point(a["lat"], a["lon"])
            s = b.place(aid, title, lat=lat, lon=lon, same_as=[url], identifier=ident)
            counts["places"] += 1
            counts["places_with_point"] += lat is not None
        elif cat == "fam":
            s = b.group(aid, title, group_type=GROUP_TYPE, same_as=[url], identifier=ident)
            counts["families"] += 1
        elif cat == "tem":
            s = b.topic(aid, title, same_as=[url])
            b.identifier(s, *ident)
            counts["topics"] += 1
        else:
            held["unknown_category"] += 1
            continue
        subject[aid] = s
        m = _YEAR.match(a["version"] or "")
        d = b.document(aid, f"HLS: {title}",
                       same_as=[VERSION.format(id=aid, version=a["version"])] if a["version"] else [],
                       identifier=("hls-artikel", aid),
                       begin=int(m.group(1)) if m else None)
        b.about(d, s)
        document[aid] = d
        counts["documents"] += 1

    # ── Durchgang 2: Verweise zwischen Artikeln ──────────────────────────
    ids = tuple(document)
    for aid in ids:
        html = q("SELECT content_html FROM articles WHERE id = ?", (aid,)).fetchone()[0] or ""
        held["links_legacy_form"] += len(_LEGACY.findall(html))
        seen: set[str] = set()
        for target in _LINK.findall(html):
            if target == aid:
                held["links_to_self"] += 1
                continue
            if target in seen:
                held["links_repeated"] += 1
                continue
            seen.add(target)
            if target not in subject:
                held["links_unresolved"] += 1
                continue
            b.mention(document[aid], subject[target])
            counts["links"] += 1
        counts["linked_documents"] += bool(seen)

    b.activity("HLS-Export (D-3)", commit=rep.commit or None, started=rep.built_at, ended=now())
    rep.counts, rep.withheld = counts, held
    if validate:
        rep.validation = validate_graph(b.g, shacl=shacl)
    rep.triples = write_sorted_ntriples(b.g, out)
    rep.seconds = time.monotonic() - t0
    write_manifest(rep, out)
    return rep


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--limit", type=int, default=None, help="nur die ersten n Artikel")
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--shacl", action="store_true")
    ap.add_argument("--commit", default=None)
    args = ap.parse_args(argv)
    rep = export(args.db, args.out, limit=args.limit, validate=args.validate, shacl=args.shacl,
                 commit=args.commit)
    print(rep.render())
    return 0 if (not args.validate or rep.validation.get("ok")) else 1


if __name__ == "__main__":
    sys.exit(main())
