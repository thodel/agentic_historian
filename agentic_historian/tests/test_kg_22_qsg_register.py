"""QSG-Register und -Stücke aus vernetzte-vormoderne — Bestand «qsgreg» (sources/_editionen.py).

Die Fixture nimmt die Zeilenformen von vv ``data/norm/qsg`` (gemessen 20.12.2026, vv b0ef739):
Personen mit ``ids`` (GND+Wikidata, HLS), Lebensdaten als Text, Orte mit ``p…``- und
``n…``-Schlüssel, ein Ort mit Koordinaten und einem Vorschlag in ``cands``, Stücke mit Tag,
mit Jahr bis Jahr, mit nur ``date_text`` und ganz ohne Datierung; ``mentions.json`` mit einer
Erwähnung auf einen Eintrag und eine auf ein Stück, die es nicht gibt.

Run from the repo root:
    pytest agentic_historian/tests/test_kg_22_qsg_register.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from rdflib import Graph, Literal, URIRef, XSD

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from knowledge_hub.ontology.registry import CRM, OWL          # noqa: E402
from knowledge_hub.sources import _editionen as E             # noqa: E402
from knowledge_hub.sources import qsg_register as Q           # noqa: E402

ID = "https://tei.dh.unibe.ch/id/qsgreg/"
REG = "https://thodel.github.io/qsg_print_pages/g/#"
VV = "https://thodel.github.io/qsg_print_pages/g/index.html#"

PERSONS = [
    {"birth": None, "death": None, "docs": 12, "extra": {"volumes": ["QSG_AF_13"]},
     "forms": ["Ab Aucha, Albert", "Albert Ab Aucha"], "id": "qsg:p93b53886", "ids": {}, "local_id": "p93b53886",
     "name": "Ab Aucha, Albert", "note": "Ab Aucha Albert", "occupation": None, "places": [], "roles": [],
     "source": "qsg", "url": VV + "p93b53886", "years": [1477, 1479]},
    {"birth": "1483", "death": "1546", "docs": 40, "extra": {"volumes": ["QSG_AF_23"]}, "forms": ["Luther, Martin"],
     "id": "qsg:p0a1b2c3d", "ids": {"gnd": "118575449", "wikidata": "Q9554"}, "local_id": "p0a1b2c3d",
     "name": "Luther, Martin", "note": None, "occupation": None, "places": [], "roles": [], "source": "qsg",
     "url": VV + "p0a1b2c3d", "years": None},
    {"birth": None, "death": None, "docs": 3, "extra": {}, "forms": ["Waldmann, Hans"], "id": "qsg:p9e9003a9",
     "ids": {"hls": "018926", "wikidata": "not-a-qid"}, "local_id": "p9e9003a9", "name": "Waldmann, Hans",
     "note": None, "occupation": "Bürgermeister", "places": [], "roles": [], "source": "qsg",
     "url": VV + "p9e9003a9", "years": None},
]
PLACES = [
    {"cands": [{"grade": "möglich", "ids": {"wikidata": "Q255337"}, "label": "Aach (Stadt)", "rule": "name"}],
     "docs": 1, "extra": {"volumes": ["QSG_NF_I_2"]}, "forms": ["Aach"], "id": "qsg:pad4af8b8", "ids": {},
     "kind": None, "lat": None, "local_id": "pad4af8b8", "lon": None, "name": "Aach", "note": "Aach, Fluss im Hegau",
     "source": "qsg", "url": VV + "pad4af8b8", "years": None},
    {"cands": [{"grade": "wahrscheinlich", "ids": {"wikidata": "Q1017"}, "label": "Aachen", "rule": "qsg_print"}],
     "docs": 6, "forms": ["Aachen"], "id": "qsg:n08cda0fa", "ids": {"hls": "006615", "wikidata": "Q1017"},
     "kind": None, "lat": 50.776, "local_id": "n08cda0fa", "lon": 6.084, "name": "Aachen", "note": None,
     "source": "qsg", "url": VV + "n08cda0fa", "years": None},
]
DOCS = [
    {"date": "1477-03-02", "date_text": "1477 März 2", "extra": {"no": "12", "volume": "QSG_AF_13"},
     "id": "qsg:QSG_AF_13-12", "kind": "Brief", "lang": "de", "local_id": "QSG_AF_13-12", "machine": [],
     "place": None, "regest": "Bern an Zürich.", "source": "qsg", "text_kind": "wortlaut", "title": "Bern an Zürich",
     "url": "https://thodel.github.io/qsg_print_pages/v/QSG_AF_13/d/12.html", "words": 300, "year": 1477,
     "year_to": None},
    {"date": None, "date_text": "1520–1525", "extra": {"no": "96", "volume": "QSG_AF_23"}, "id": "qsg:QSG_AF_23-96",
     "kind": "Akte", "lang": "de", "local_id": "QSG_AF_23-96", "machine": [], "place": None, "regest": None,
     "source": "qsg", "text_kind": "wortlaut", "title": "Akten zur Reformation",
     "url": "https://thodel.github.io/qsg_print_pages/v/QSG_AF_23/d/96.html", "words": 500, "year": 1520,
     "year_to": 1525},
    {"date": None, "date_text": "um die Mitte des Jahrhunderts", "extra": {"no": "1", "volume": "QSG_AF_01"},
     "id": "qsg:QSG_AF_01-F-1", "kind": "Chronik", "lang": "de", "local_id": "QSG_AF_01-F-1", "machine": [],
     "place": None, "regest": None, "source": "qsg", "text_kind": "wortlaut", "title": "Erster Abschnitt",
     "url": "https://thodel.github.io/qsg_print_pages/v/QSG_AF_01/d/F-1.html", "words": 19809, "year": None,
     "year_to": None},
    {"date": None, "date_text": None, "extra": {"volume": "QSG_NF_I_1"}, "id": "qsg:QSG_NF_I_1-E", "kind": None,
     "lang": None, "local_id": "QSG_NF_I_1-E", "machine": [], "place": None, "regest": None, "source": "qsg",
     "text_kind": None, "title": None, "url": None, "words": 0, "year": None, "year_to": None},
]
MENTIONS = {
    "qsg:p93b53886": ["qsg:QSG_AF_13-12"],
    "qsg:p0a1b2c3d": ["qsg:QSG_AF_23-96", "qsg:QSG_AF_99-1"],      # das zweite Stück gibt es nicht
    "qsg:n08cda0fa": ["qsg:QSG_AF_23-96"],
    "qsg:pdeadbeef": ["qsg:QSG_AF_13-12"],                          # den Eintrag gibt es nicht
    "ssrq:person000004": ["ssrq:AG_II_1-1-2"],                     # eine andere Quelle: nicht gezählt
}


def _norm(tmp_path: Path) -> tuple[Path, Path]:
    d = tmp_path / "vv" / "qsg"
    d.mkdir(parents=True)
    for name, rows in (("persons", PERSONS), ("places", PLACES), ("documents", DOCS)):
        (d / f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                         encoding="utf-8")
    (d / "VERSION").write_text("vernetzte-vormoderne b0ef739\n", encoding="utf-8")
    m = tmp_path / "vv" / "mentions.json"
    m.write_text(json.dumps(MENTIONS), encoding="utf-8")
    return d, m


def _export(tmp_path, **kw):
    norm, mentions = _norm(tmp_path)
    out = tmp_path / "qsg_register.nt"
    rep = Q.export(norm, out, mentions=mentions, **kw)
    g = Graph()
    g.parse(out, format="nt")
    return rep, g


def test_counts_and_what_is_held_back(tmp_path):
    rep, _ = _export(tmp_path, validate=True, shacl=True)
    assert rep.validation["ok"], rep.validation
    c, w = rep.counts, rep.withheld
    assert (c["Personen"], c["Orte"], c["Stücke"], c["Erwähnungen"]) == (3, 2, 4, 3)
    assert c["Stücke datiert"] == 2 and c["Lebensdaten"] == 2 and c["Orte mit Koordinaten"] == 1
    assert c["Personen mit Brücke"] == 2 and c["Orte mit Brücke"] == 1
    assert w["Erwähnung: Eintrag fehlt"] == 1 and w["Erwähnung: Stück fehlt oder ausgelassen"] == 1
    assert w["Ort: Vorschlag von vv (nicht sicher, nicht gebaut)"] == 1     # Aachen: Vorschlag = eigene Kennung
    assert w["Kennung wikidata unlesbar"] == 1
    assert w["Stück: Datierung ohne lesbares Jahr (als Notiz)"] == 1
    manifest = json.loads((tmp_path / "qsg_register.nt.manifest.json").read_text())
    assert manifest["source"] == "qsgreg" and manifest["triples"] == rep.triples


def test_the_register_uri_is_the_one_the_council_lists_use(tmp_path):
    """Die Brücke zu ``qsg_ratslisten``: dieselbe Form «…/g/#p…», nicht vv's «…/g/index.html#p…»."""
    from knowledge_hub.sources import qsg_ratslisten as R
    _, g = _export(tmp_path)
    p = URIRef(ID + "person/p9e9003a9")
    assert (p, OWL.sameAs, URIRef(R.register_url("p9e9003a9"))) in g
    assert not any(str(o).startswith(VV) for o in g.objects(None, OWL.sameAs))
    assert (URIRef(ID + "place/n08cda0fa"), OWL.sameAs, URIRef(REG + "n08cda0fa")) in g


def test_only_the_sources_own_ids_become_same_as(tmp_path):
    _, g = _export(tmp_path)
    luther, waldmann, aachen = (URIRef(ID + k) for k in ("person/p0a1b2c3d", "person/p9e9003a9", "place/n08cda0fa"))
    assert (luther, OWL.sameAs, URIRef("https://d-nb.info/gnd/118575449")) in g
    assert (luther, OWL.sameAs, URIRef("https://www.wikidata.org/entity/Q9554")) in g
    assert (waldmann, OWL.sameAs, URIRef("https://hls-dhs-dss.ch/de/articles/018926/")) in g
    assert not any("not-a-qid" in str(o) for o in g.objects(waldmann, OWL.sameAs))   # unlesbar → E42
    assert any(str(o).endswith("Q1017") for o in g.objects(aachen, OWL.sameAs))      # aus ids, nicht aus cands
    assert len(list(g.objects(URIRef(ID + "person/p93b53886"), OWL.sameAs))) == 1    # nur das Register
    assert set(g.objects(URIRef(ID + "place/pad4af8b8"), OWL.sameAs)) == {URIRef(REG + "pad4af8b8")}  # cands nie


def test_dates_sit_on_the_creation_as_precise_as_the_source(tmp_path):
    _, g = _export(tmp_path)

    def span(key):
        ts = URIRef(ID + f"document/{key}/creation/time-span")
        return (g.value(ts, CRM["P82a_begin_of_the_begin"]), g.value(ts, CRM["P82b_end_of_the_end"]))

    assert span("qsg-af-13-12") == (Literal("1477-03-02", datatype=XSD.date), Literal("1477-03-02", datatype=XSD.date))
    assert span("qsg-af-23-96") == (Literal("1520-01-01", datatype=XSD.date), Literal("1525-12-31", datatype=XSD.date))
    assert span("qsg-af-01-f-1") == (None, None)
    notes = {str(o) for o in g.objects(URIRef(ID + "document/qsg-af-01-f-1/creation"), CRM["P3_has_note"])}
    assert notes == {"Datierung: um die Mitte des Jahrhunderts"}


def test_mentions_and_coordinates(tmp_path):
    _, g = _export(tmp_path)
    doc = URIRef(ID + "document/qsg-af-23-96")
    assert set(g.objects(doc, CRM["P67_refers_to"])) == {URIRef(ID + "person/p0a1b2c3d"), URIRef(ID + "place/n08cda0fa")}
    assert not list(g.objects(URIRef(ID + "place/pad4af8b8"), URIRef("http://www.w3.org/2003/01/geo/wgs84_pos#lat")))


def test_two_runs_give_the_same_triples(tmp_path):
    _export(tmp_path / "a")
    _export(tmp_path / "b")
    def lines(d):   # ohne den Lauf selbst (prov:Activity mit Zeitstempel)
        return [x for x in (tmp_path / d / "qsg_register.nt").read_text().splitlines() if "/build/" not in x]
    assert lines("a") == lines("b") and len(lines("a")) > 100


def test_a_skipped_document_is_counted_with_its_reason(tmp_path):
    ed = E.Edition(key="t", label="t", source="qsg", skip_document=lambda d: "NF" if "NF" in d["id"] else None)
    norm, mentions = _norm(tmp_path)
    rep = E.export(ed, norm, tmp_path / "t.nt", mentions=mentions)
    assert rep.counts["Stücke"] == 3 and rep.withheld["Stück: NF"] == 1
