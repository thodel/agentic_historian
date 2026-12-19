"""D-3: das HLS als Bestand im Bestandsgraphen — gegen eine kleine hls.db.

Die Fixture enthält von jeder Art einen Artikel und von jeder Art Verweis einen:
gültig, doppelt, auf sich selbst, auf eine fehlende Nummer, in alter Form.

Run from the repo root:
    pytest agentic_historian/tests/test_kg_18_hls_export.py
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from rdflib import Graph, Literal, URIRef, RDF

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from knowledge_hub import bestandsgraph as bg                       # noqa: E402
from knowledge_hub.ontology.registry import CRM, OWL, SDH_INFO     # noqa: E402
from knowledge_hub.sources import hls                               # noqa: E402

SCHEMA = """
CREATE TABLE articles (id TEXT PRIMARY KEY, version TEXT, title TEXT NOT NULL, content_html TEXT,
  content_text TEXT, time_span TEXT, orig_time TEXT, category TEXT, lexical_class TEXT,
  orig_lexical TEXT, place_class TEXT, orig_place TEXT, lat REAL, lon REAL, birth_date TEXT,
  death_date TEXT, family_name TEXT, additional TEXT, first_name TEXT, gender TEXT);
CREATE TABLE persons (id TEXT PRIMARY KEY, article_id TEXT, family_name TEXT, first_name TEXT,
  additional TEXT, birth_date TEXT, death_date TEXT, gender TEXT, category TEXT);
"""

AGNES = ('<div class="hls-article-text-author">Autorin/Autor: Martina Wehrli-Johns</div>'
         '<p>Tochter von <a href="/de/articles/029202/2001-06-05/">Albrecht I.</a> und noch einmal '
         '<a href="/fr/articles/029202/2001-06-05/">Albert</a>, in <a href="/de/articles/012002/2012-01-01/">'
         'Königsfelden</a>, Familie <a href="/de/articles/019925/2010-01-01/">Habsburg</a>, '
         'siehe <a href="/de/articles/012465/2008-01-01/">hier</a>, '
         '<a href="/de/articles/999999/2008-01-01/">verloren</a>, '
         '<a href="/de/HLS/Articles/D123/">alt</a>, Thema <a href="https://hls-dhs-dss.ch/de/articles/017452/">'
         'Reformation</a>.</p>')

ROWS = [
    # id, version, title, html, category, lat, lon, birth, death
    ("012465", "2008-01-01", "Agnes von Ungarn", AGNES, "bio", 0.0, 0.0, "um 1281", "1364"),
    ("029202", "2001-06-05", "Albrecht I.", "", "bio", 0.0, 0.0, "1255", "1308-05-01"),
    ("012002", "2012-01-01", "Königsfelden", '<a href="/de/articles/012465/2008-01-01/">Agnes</a>',
     "geo", 47.48, 8.22, "", ""),
    ("008084", "2012-07-25", "Nirgendwo", "", "geo", 0.0, 0.0, "", ""),
    ("019925", "2010-01-01", "Habsburg", "", "fam", 0.0, 0.0, "", ""),
    ("017452", "2015-01-01", "Reformation", "", "tem", 0.0, 0.0, "", ""),
]


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "hls.db"
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for aid, ver, title, html, cat, lat, lon, born, died in ROWS:
        con.execute("INSERT INTO articles (id, version, title, content_html, category, lat, lon, "
                    "birth_date, death_date) VALUES (?,?,?,?,?,?,?,?,?)",
                    (aid, ver, title, html, cat, lat, lon, born, died))
    # persons gewinnt über articles: Albrechts Todestag steht nur dort genau.
    con.execute("INSERT INTO persons VALUES ('per-029202','029202','Habsburg','Albrecht','','1255',"
                "'1308-05-01','m','bio')")
    con.commit()
    con.close()
    return path


@pytest.fixture()
def built(tmp_path, monkeypatch):
    monkeypatch.delenv("KG_FACTOIDS", raising=False)
    out = tmp_path / "hls.nt"
    rep = hls.export(_db(tmp_path), out, validate=True, shacl=True, commit="test")
    g = Graph()
    g.parse(out, format="nt")
    return rep, g


def _subject(kind: str, aid: str) -> URIRef:
    return URIRef(f"{bg.AH}hls/{kind}/{aid}")


def _doc(aid: str) -> URIRef:
    return URIRef(f"{bg.AH}hls/document/{aid}")


def test_valide_mit_shacl_und_die_zaehlungen(built):
    rep, _ = built
    assert rep.validation["ok"] and rep.validation["shacl"], rep.validation
    c = rep.counts
    assert (c["documents"], c["persons"], c["places"], c["families"], c["topics"]) == (6, 2, 2, 1, 1)
    assert c["places_with_point"] == 1
    # Agnes → Albrecht, Königsfelden, Habsburg, Reformation; Königsfelden → Agnes
    assert c["links"] == 5 and c["linked_documents"] == 2
    w = rep.withheld
    assert (w["links_repeated"], w["links_to_self"], w["links_unresolved"], w["links_legacy_form"]) == (1, 1, 1, 1)


def test_der_gegenstand_traegt_die_artikel_uri_das_dokument_seine_fassung(built):
    """So treffen sich die Bestände: Dodis, KF, SSRQ … setzen ihre Personen
    owl:sameAs dieselbe Artikel-URI."""
    _, g = built
    agnes = _subject("person", "012465")
    assert (agnes, OWL["sameAs"], URIRef("https://hls-dhs-dss.ch/de/articles/012465/")) in g
    assert (_doc("012465"), OWL["sameAs"],
            URIRef("https://hls-dhs-dss.ch/de/articles/012465/2008-01-01/")) in g
    assert (_doc("012465"), OWL["sameAs"], URIRef("https://hls-dhs-dss.ch/de/articles/012465/")) not in g
    assert (_doc("012465"), CRM["P129_is_about"], agnes) in g


def test_jede_art_wird_ihre_klasse(built):
    _, g = built
    assert (_subject("person", "029202"), RDF.type, CRM["E21_Person"]) in g
    assert (_subject("place", "012002"), RDF.type, CRM["E53_Place"]) in g
    assert (_subject("group", "019925"), RDF.type, CRM["E74_Group"]) in g
    assert (_subject("topic", "017452"), RDF.type, CRM["E55_Type"]) in g


def test_ein_verweis_zeigt_auf_den_gegenstand_des_ziels(built):
    _, g = built
    targets = set(g.objects(_doc("012465"), CRM["P67_refers_to"]))
    assert targets == {_subject("person", "029202"), _subject("place", "012002"),
                       _subject("group", "019925"), _subject("topic", "017452")}


def test_null_null_ist_kein_ort(built):
    _, g = built
    lat = URIRef("http://www.w3.org/2003/01/geo/wgs84_pos#lat")
    assert g.value(_subject("place", "012002"), lat) is not None
    assert g.value(_subject("place", "008084"), lat) is None
    assert g.value(_subject("person", "012465"), lat) is None


def test_lebensdaten_so_genau_wie_die_quelle(built):
    _, g = built
    def span(event):
        ts = g.value(event, CRM["P4_has_time-span"])
        return (g.value(ts, CRM["P82a_begin_of_the_begin"]), g.value(ts, CRM["P82b_end_of_the_end"]),
                g.value(ts, CRM["P3_has_note"]))
    albrecht = _subject("person", "029202")
    assert span(URIRef(f"{albrecht}/death"))[:2] == (Literal("1308-05-01", datatype=bg.XSD.date),) * 2
    # «um 1281» ist keine Zahl: es bleibt Notiz, kein erfundenes Jahr
    born = span(URIRef(f"{_subject('person', '012465')}/birth"))
    assert born[:2] == (None, None) and str(born[2]) == "um 1281"


def test_kein_text_des_artikels_im_graphen(built):
    _, g = built
    words = {str(o) for o in g.objects() if isinstance(o, Literal)}
    for text in ("Tochter von", "Martina Wehrli-Johns", "verloren", "Albert"):
        assert not any(text in w for w in words), text


def test_mit_faktoid_ebene_wird_jeder_verweis_eine_reference(tmp_path, monkeypatch):
    monkeypatch.setenv("KG_FACTOIDS", "1")
    out = tmp_path / "hls.nt"
    rep = hls.export(_db(tmp_path), out, validate=True, commit="test")
    assert rep.validation["ok"], rep.validation
    g = Graph()
    g.parse(out, format="nt")
    refs = list(g.subjects(RDF.type, SDH_INFO["C15"]))
    assert len(refs) == rep.counts["links"] == len(list(g.triples((None, CRM["P67_refers_to"], None))))
