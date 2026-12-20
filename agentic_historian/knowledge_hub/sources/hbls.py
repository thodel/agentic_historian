"""hbls.py — das Historisch-Biographische Lexikon der Schweiz als Bestand im Bestandsgraphen.

    python -m knowledge_hub.sources.hbls --db /home/tobias/mcp/data/hbls.db --out build/hbls.nt --validate

Der Bestand nach dem HLS (Entscheid 20.12.2026). Wofür: Das HLS löst das HBLS
ab, und der Graph soll zeigen, wo beide dieselbe Person, Familie oder denselben
Ort behandeln (ch-h-bot ``docs/SOURCE_GATING.md``, Phase 4, «Supersession»).
Die Abbildung Feld für Feld steht in ``hbls.md`` daneben.

Liest ``hbls.db`` des HBLS-MCP (Neubau aus den DigiBern-Scans, OCR qwen3.8,
``data_version`` 2026.12-ocr2; gemessen 20.12.2026: 21 632 Artikel — 9 921
Familien, 4 939 Orte, 2 989 Personen, 2 071 Themen, 1 712 Verweisartikel —,
69 124 Familienmitglieder, 8 906 «sichere» Links ins HLS).

**Artikel → E31 Document, sein Gegenstand → eigene Entität**, wie beim HLS. Das
Dokument entsteht im Erscheinungsjahr seines Bandes (Titelseiten der Scans:
1921 … 1934) und trägt die Adresse seiner Seite im Scan; jeder Band ist ein
Teil-Datensatz (``sub_dataset``) wie die Lexika des Musiklexikons.

**Die Brücke ins HLS sind die «sicheren» Links** (``article_links``, Stufe
«sicher», hbls_mcp ``rebuild/hls_links.py``): der Gegenstand — Person, Familie,
Ort, Familienmitglied — wird ``owl:sameAs`` die HLS-Artikeladresse, dieselbe,
die der HLS-Bestand seinen Gegenständen gibt. So fallen HBLS und HLS (und mit
ihnen Dodis, SSRQ …) in eine Gruppe, ohne dass jemand umbaut.

**Familienmitglieder → Personen.** Ein Familienartikel zählt seine Mitglieder
auf; ein Modell hat sie aus dem OCR-Text gezogen (``members``, Quelle «llm»
oder «rule»). Sie werden Personen mit Mitgliedschaft in der Familie, Lebensjahren
und Ämtern; der Artikel nennt sie (``P67``). Jahre ausserhalb 500–1934, ein Tod
vor der Geburt oder ein Leben über 110 Jahre gehen nicht ein und werden gezählt.

**Kein Text.** Weder Artikeltext noch Seitentext: Titel, Jahre, Ämter und
Verwandtschaft sind Metadaten, der Text bleibt beim MCP.
"""

from __future__ import annotations

import argparse
import json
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

LABEL = "Historisch-Biographisches Lexikon der Schweiz (HBLS)"
HLS_ARTICLE = "https://hls-dhs-dss.ch/de/articles/{id}/"
GROUP_TYPE = "Familie"
MEMBERSHIP = "Familie"

#: Erscheinungsjahr je Band, abgelesen am Impressum der Titelseite im Scan
#: (``page_texts``, 20.12.2026): «Place Piaget, 7 1921» … Band 8 ist das
#: Supplement, «Neuenburg, Victor Attinger 1934».
VOLUME_YEAR = {1: 1921, 2: 1924, 3: 1926, 4: 1927, 5: 1929, 6: 1931, 7: 1934, 8: 1934}
VOLUME_NAME = {**{v: f"Band {v}" for v in range(1, 8)}, 8: "Supplement"}

#: Ein Lebens- oder Amtsjahr gilt nur in diesem Rahmen. Das letzte Jahr ist das
#: Erscheinen des Supplements; davor liegt kaum ein Eintrag, und die OCR liest
#: auch «8470».
YEAR_MIN, YEAR_MAX, LIFE_MAX = 500, 1934, 110

_PARTICLES = {"von", "von der", "vom", "zum", "zur", "de", "des", "du", "d'", "di", "da",
              "del", "della", "der", "van", "van der", "la", "le", "dalla", "de la"}
_ROMAN = re.compile(r"^[IVXLC]+\.?$")
#: Kleinwörter mitten in einem Stichwort: «RONCO BEI ASCONA» → «Ronco bei Ascona».
_SMALL = {"bei", "am", "an", "im", "in", "ob", "auf", "unter", "und", "der", "die", "das", "des",
          "dem", "den", "von", "vom", "zum", "zur", "sur", "sous", "en", "et", "près", "de", "du",
          "la", "le", "les", "di", "da", "del", "della", "sopra", "sotto", "e"}
_ID = re.compile(r"^\d{6}$")


def key(stable_id: str) -> str:
    """Der Schlüssel der URI aus der stabilen Id. ``slug`` macht aus ``#`` und
    ``~`` einen Bindestrich, und dann ergaben ``SENN#2~2`` und ``SENN-2#2``
    denselben Knoten (gemessen 20.12.2026, eine Kollision unter 69 124)."""
    return stable_id.replace("#", "-m").replace("~", "-v")


def _cap(word: str) -> str:
    if _ROMAN.match(word) or not word.isupper() or len(word) < 2:
        return word
    return "-".join(p[:1] + p[1:].lower() for p in word.split("-"))


def readable(text: str) -> str:
    """«GRAFFENRIED» → «Graffenried»: die Stichwörter stehen in Versalien.
    Kleingeschriebenes (``von``) und römische Ziffern bleiben; ein Kleinwort
    mitten im Stichwort wird klein."""
    out = []
    for i, w in enumerate((text or "").split()):
        out.append(w.lower() if i and w.isupper() and w.lower() in _SMALL else _cap(w))
    return " ".join(out)


def _particle(text: str) -> bool:
    return text.strip().lower() in _PARTICLES


def family_name(headword: str) -> str:
    """«GRAFFENRIED, von» → «von Graffenried»; «SCHMID, SCHMIDT» → «Schmid».
    Nach dem ersten Komma zählt nur ein Namenszusatz, keine Schreibvariante."""
    parts = [p.strip() for p in (headword or "").split(",")]
    name = readable(parts[0])
    if len(parts) > 1 and _particle(parts[1]):
        return f"{parts[1].strip().lower()} {name}"
    return name


def person_name(headword: str) -> str:
    """«DURAEUS, JOHANN» → «Johann Duraeus»; «LA PALUD, LOUIS DE» → «Louis de La Palud»."""
    parts = [p.strip() for p in (headword or "").split(",")]
    if len(parts) != 2 or not parts[1]:
        return readable(headword or "")
    last, first = readable(parts[0]), parts[1].split()
    particle = []
    while first and first[-1].lower() in {p for p in _PARTICLES if " " not in p}:
        particle.insert(0, first.pop().lower())
    return " ".join([readable(" ".join(first))] + particle + [last]).strip()


def _year(y: Optional[int]) -> Optional[int]:
    return y if y is not None and YEAR_MIN <= y <= YEAR_MAX else None


def life(born: Optional[int], died: Optional[int]) -> tuple[Optional[int], Optional[int], bool]:
    """Die Jahre, die eingehen, und ob etwas zurückgehalten wurde."""
    b, d = _year(born), _year(died)
    held = (b is None and born is not None) or (d is None and died is not None)
    if b is not None and d is not None and (d < b or d - b > LIFE_MAX):
        return None, None, True
    return b, d, held


def _offices(raw: Optional[str]) -> list[dict]:
    try:
        rows = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return [r for r in rows if isinstance(r, dict) and (r.get("office") or "").strip()]


def _version(con: sqlite3.Connection, db: Path) -> str:
    meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
    n = con.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    return f"{db.name}: {meta.get('data_version', '?')}, {n} Artikel"


def export(db: Path, out: Path, *, limit: Optional[int] = None, validate: bool = False,
           shacl: bool = False, commit: Optional[str] = None) -> ExportReport:
    t0 = time.monotonic()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    q = con.execute
    b = bg.Build(bg.Dataset("hbls", LABEL, _version(con, db)))
    rep = ExportReport(source="hbls", built_at=now(), db=str(db), destination=str(out),
                       commit=commit or git_commit())
    counts = {"documents": 0, "persons": 0, "families": 0, "places": 0, "topics": 0,
              "members": 0, "memberships": 0, "births": 0, "deaths": 0, "offices": 0,
              "same_as_hls": 0, "volumes": 0}
    held = {"cross_reference_articles": 0, "unknown_type": 0, "member_without_name": 0,
            "member_key_collision": 0, "implausible_life_years": 0, "implausible_office_years": 0,
            "links_without_subject": 0, "links_bad_hls_id": 0, "kin": 0, "branches": 0}

    # ── Bände: je einer ein Teil-Datensatz ───────────────────────────────
    volume: dict[int, URIRef] = {}
    for v, url in q("SELECT volume, MIN(pdf_url) FROM articles GROUP BY volume ORDER BY volume"):
        year = VOLUME_YEAR.get(v)
        volume[v] = b.sub_dataset(f"band-{v}", f"{LABEL}, {VOLUME_NAME.get(v, f'Band {v}')}",
                                  version=str(year) if year else None,
                                  uri=(url or "").split("#", 1)[0] or None)
        counts["volumes"] += 1

    links = {r["hbls_id"]: r["hls_id"] for r in q("SELECT hbls_id, hls_id FROM article_links "
                                                     "WHERE level = 'sicher'")}

    def link(subject: URIRef, stable_id: str) -> None:
        hid = links.get(stable_id)
        if hid is None:
            return
        if not _ID.match(hid):
            held["links_bad_hls_id"] += 1
            return
        b.same_as(subject, [HLS_ARTICLE.format(id=hid)])
        counts["same_as_hls"] += 1

    rows = q("SELECT id, stable_id, headword, volume, pdf_url, type FROM articles "
             "ORDER BY volume, pdf_page, column_no, id").fetchall()
    if limit is not None:
        rows = rows[:limit]
    kept = {r["id"] for r in rows}

    # ── Artikel: Gegenstand und Dokument ─────────────────────────────────
    subject: dict[int, URIRef] = {}
    document: dict[int, URIRef] = {}
    kind_of: dict[int, str] = {}
    headword: dict[int, str] = {}
    for a in rows:
        sid, kind, head = a["stable_id"], a["type"], (a["headword"] or "").strip()
        k, ident = key(sid), ("hbls", sid)
        if kind == "verweis":
            held["cross_reference_articles"] += 1
            continue
        if kind == "bio":
            s = b.person(k, person_name(head), identifier=ident)
            counts["persons"] += 1
        elif kind == "fam":
            s = b.group(k, family_name(head), group_type=GROUP_TYPE, identifier=ident)
            counts["families"] += 1
        elif kind == "geo":
            s = b.place(k, readable(head), identifier=ident)
            counts["places"] += 1
        elif kind == "tem":
            s = b.topic(k, readable(head))
            b.identifier(s, *ident)
            counts["topics"] += 1
        else:
            held["unknown_type"] += 1
            continue
        link(s, sid)
        year = VOLUME_YEAR.get(a["volume"])
        d = b.document(k, f"HBLS: {readable(head)}",
                       same_as=[a["pdf_url"]] if a["pdf_url"] else [],
                       identifier=("hbls-artikel", sid), begin=year, end=year,
                       derived_from=volume.get(a["volume"]))
        b.about(d, s)
        subject[a["id"]], document[a["id"]], kind_of[a["id"]] = s, d, kind
        headword[a["id"]] = head
        counts["documents"] += 1
    held["links_without_subject"] = sum(
        1 for (sid,) in q("SELECT a.stable_id FROM article_links l JOIN articles a "
                          "ON a.stable_id = l.hbls_id WHERE l.level = 'sicher' AND a.type = 'verweis'"))

    # ── Mitglieder: Personen, genannt im Artikel ─────────────────────────
    seen: set[str] = set()
    members = q("SELECT article_id, stable_id, given, birth_year, death_year, offices, kin, "
                "branch_id, source FROM members ORDER BY article_id, id").fetchall()
    for m in members:
        aid = m["article_id"]
        if aid not in kept or aid not in document:
            continue
        if m["source"] == "bio":
            # Die Zeile zum Personenartikel selbst: Lebensjahre und Ämter
            # gehören dem Gegenstand, nicht einer zweiten Person.
            if kind_of[aid] != "bio":
                continue
            p = subject[aid]
        else:
            given = readable((m["given"] or "").strip())
            if not given:
                held["member_without_name"] += 1
                continue
            k = key(m["stable_id"])
            if k.lower() in seen:
                held["member_key_collision"] += 1
                continue
            seen.add(k.lower())
            # In einem Familienartikel trägt das Mitglied den Familiennamen;
            # anderswo (Verwandte in einem Personenartikel, Mitglieder eines
            # Geschlechts unter einem Thema) sagt nur der Artikel, wer gemeint ist.
            if kind_of[aid] == "fam":
                label = f"{given} {family_name(headword[aid])}"
            else:
                label = f"{given} (HBLS: {readable(headword[aid])})"
            p = b.person(k, label, identifier=("hbls", m["stable_id"]))
            counts["members"] += 1
            link(p, m["stable_id"])
            b.mention(document[aid], p)
            if kind_of[aid] == "fam":
                b.membership(p, subject[aid], MEMBERSHIP)
                counts["memberships"] += 1
        born, died, implausible = life(m["birth_year"], m["death_year"])
        held["implausible_life_years"] += implausible
        if born is not None:
            b.birth(p, when=str(born))
            counts["births"] += 1
        if died is not None:
            b.death(p, when=str(died))
            counts["deaths"] += 1
        held["kin"] += m["kin"] not in (None, "", "[]")
        held["branches"] += m["branch_id"] is not None
        # Ämter: ein Amt je Person ein Knoten (bg.occupation). Kommt es
        # mehrfach vor, bekommt es keine Zeit — zwei Zeitspannen an einem
        # Knoten wären eine falsche Aussage —, sondern je Vorkommen eine Notiz.
        by_office: dict[str, list[dict]] = {}
        for o in _offices(m["offices"]):
            by_office.setdefault(bg.slug(o["office"]), []).append(o)
        for occ in by_office.values():
            office = occ[0]["office"].strip()
            if len(occ) == 1:
                o = occ[0]
                start, end = _year(o.get("from")), _year(o.get("to"))
                bad = ((o.get("from") is not None and start is None)
                       or (o.get("to") is not None and end is None)
                       or (start is not None and end is not None and end < start))
                held["implausible_office_years"] += bad
                if bad:
                    start = end = None
                place = (o.get("place") or "").strip()
                b.occupation(p, office, begin=start, end=end,
                             note=f"in {place}" if place else None)
            else:
                u = b.occupation(p, office)
                for o in occ:
                    when = "–".join(str(x) for x in (o.get("from"), o.get("to")) if x is not None)
                    text = ", ".join(x for x in ((o.get("place") or "").strip(), when) if x)
                    if text:
                        b.note(u, text)
            counts["offices"] += 1

    b.activity("HBLS-Export", commit=rep.commit or None, started=rep.built_at, ended=now())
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
