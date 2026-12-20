"""Das HBLS als Bestand im Bestandsgraphen — gegen eine kleine hbls.db.

Die Fixture hat von jeder Artikelart einen (Familie, Person, Ort, Thema,
Verweis), Familienmitglieder mit und ohne Link ins HLS, mit unplausiblen
Jahren, mit einem Amt einmal und einem Amt zweimal, und die zwei stabilen Ids,
die nach ``slug`` zusammenfielen (gemessen 20.12.2026).

Run from the repo root:
    pytest agentic_historian/tests/test_kg_19_hbls_export.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from rdflib import Graph, Literal, URIRef, RDF

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from knowledge_hub import bestandsgraph as bg                       # noqa: E402
from knowledge_hub.ontology.registry import CRM, OWL, PROV, SDH_INFO  # noqa: E402
from knowledge_hub.sources import hbls                              # noqa: E402

SCHEMA = """
CREATE TABLE articles (id INTEGER PRIMARY KEY, headword TEXT, volume INTEGER, page INTEGER,
  snippet TEXT, article_text TEXT, pdf_url TEXT, category TEXT, lexical_class TEXT, stable_id TEXT,
  pdf_page INTEGER, printed_page INTEGER, column_no INTEGER, type TEXT, target TEXT, flags TEXT,
  version TEXT);
CREATE TABLE members (id INTEGER PRIMARY KEY, article_id INTEGER, given TEXT, birth_year INTEGER,
  death_year INTEGER, member_n INTEGER, stable_id TEXT, branch_id INTEGER, branch_label TEXT,
  epithet TEXT, offices TEXT, kin TEXT, text_start INTEGER, text_end INTEGER, source TEXT, review TEXT);
CREATE TABLE article_links (hbls_id TEXT NOT NULL, hls_id TEXT NOT NULL, level TEXT NOT NULL,
  why TEXT, kind TEXT, PRIMARY KEY (hbls_id, hls_id));
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""

PDF = "https://biblio.unibe.ch/digibern/hist_bibliog_lexikon_schweiz/HBLS_band_{v:02d}.pdf#page={p}"
TEXT = "GRAFFENRIED, von. Altes Geschlecht der Stadt Bern, Schultheiss 1700."

ARTICLES = [
    # id, headword, volume, pdf_page, stable_id, type
    (1, "GRAFFENRIED, von", 3, 649, "hbls-3-649-GRAFFENRIEDVON", "fam"),
    (2, "LA PALUD, LOUIS DE", 4, 572, "hbls-4-572-LAPALUDLOUISDE", "bio"),
    (3, "RONCO BEI ASCONA", 5, 707, "hbls-5-707-RONCOBEIASCONA", "geo"),
    (4, "ALPEN (DIE)", 1, 280, "hbls-1-280-ALPENDIE", "tem"),
    (5, "AABERLI", 1, 13, "hbls-1-13-AABERLI", "verweis"),
    (6, "SENN", 6, 364, "hbls-6-364-SENN", "fam"),
]

MEMBERS = [
    # article, given, born, died, stable_id, offices, kin, source
    (1, "Emmanuel", 1636, 1715, "hbls-3-649-GRAFFENRIEDVON#28",
     [{"office": "Landvogt", "place": "Lenzburg", "from": 1669, "to": None},
      {"office": "Schultheiss", "place": None, "from": 1700, "to": None}],
     [{"relation": "son", "of_nr": "25"}], "llm"),
    (1, "Pierre de LAMBERT", 1330, 8470, "hbls-3-649-GRAFFENRIEDVON#29",
     [{"office": "Herr", "place": "Billens", "from": None, "to": None},
      {"office": "Herr", "place": "Palézieux", "from": 1340, "to": 1350}], [], "llm"),
    (1, "", None, None, "hbls-3-649-GRAFFENRIEDVON#30", [], [], "llm"),
    (1, "Anna", 1700, 1650, "hbls-3-649-GRAFFENRIEDVON#31", [], [], "rule"),
    (2, "Louis", 1460, 1520, "hbls-4-572-LAPALUDLOUISDE#u1",
     [{"office": "Bischof", "place": "Lausanne", "from": 1490, "to": 1491}], [], "bio"),
    (2, "Jean", 1480, None, "hbls-4-572-LAPALUDLOUISDE#u2", [], [], "llm"),
    (6, "Hans", None, 1600, "hbls-6-364-SENN#2~2", [], [], "llm"),
    (6, "Jakob", None, 1610, "hbls-6-364-SENN-2#2", [], [], "llm"),
]

LINKS = [
    ("hbls-3-649-GRAFFENRIEDVON", "023797", "fam"),
    ("hbls-3-649-GRAFFENRIEDVON#28", "016201", "member"),
    ("hbls-5-707-RONCOBEIASCONA", "002083", "geo"),
    ("hbls-1-13-AABERLI", "999999", "fam"),
]


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "hbls.db"
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for aid, head, vol, page, sid, kind in ARTICLES:
        con.execute("INSERT INTO articles (id, headword, volume, page, article_text, pdf_url, "
                    "stable_id, pdf_page, column_no, type, version) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (aid, head, vol, page, TEXT, PDF.format(v=vol, p=page), sid, page, 1, kind,
                     "2026.12-ocr2"))
    for i, (aid, given, born, died, sid, offices, kin, source) in enumerate(MEMBERS, 1):
        con.execute("INSERT INTO members (id, article_id, given, birth_year, death_year, stable_id, "
                    "offices, kin, source) VALUES (?,?,?,?,?,?,?,?,?)",
                    (i, aid, given, born, died, sid, json.dumps(offices), json.dumps(kin), source))
    for sid, hid, kind in LINKS:
        con.execute("INSERT INTO article_links VALUES (?,?,?,?,?)", (sid, hid, "sicher", "Name gleich", kind))
    con.execute("INSERT INTO article_links VALUES (?,?,?,?,?)",
                ("hbls-4-572-LAPALUDLOUISDE", "012345", "wahrscheinlich", "nur Name", "bio"))
    con.execute("INSERT INTO meta VALUES ('data_version', '2026.12-ocr2')")
    con.commit()
    con.close()
    return path


@pytest.fixture()
def built(tmp_path, monkeypatch):
    monkeypatch.delenv("KG_FACTOIDS", raising=False)
    out = tmp_path / "hbls.nt"
    rep = hbls.export(_db(tmp_path), out, validate=True, shacl=True, commit="test")
    g = Graph()
    g.parse(out, format="nt")
    return rep, g


def _node(kind: str, stable_id: str) -> URIRef:
    return URIRef(f"{bg.AH}hbls/{kind}/{bg.slug(hbls.key(stable_id))}")


def _year(g: Graph, event: URIRef):
    ts = g.value(event, CRM["P4_has_time-span"])
    return None if ts is None else g.value(ts, CRM["P82a_begin_of_the_begin"])


def test_valide_mit_shacl_und_die_zaehlungen(built):
    rep, _ = built
    assert rep.validation["ok"] and rep.validation["shacl"], rep.validation
    c, w = rep.counts, rep.withheld
    assert (c["documents"], c["families"], c["persons"], c["places"], c["topics"]) == (5, 2, 1, 1, 1)
    # Emmanuel, Pierre, Anna, Jean, Hans, Jakob — der namenlose fehlt, Louis ist der Artikel selbst
    assert c["members"] == 6 and w["member_without_name"] == 1
    assert c["memberships"] == 5            # Jean steht in einem Personenartikel, nicht in einer Familie
    assert w["cross_reference_articles"] == 1 and w["links_without_subject"] == 1
    assert c["same_as_hls"] == 3            # nur «sicher»; der Link des Verweisartikels hat keinen Gegenstand
    assert w["member_key_collision"] == 0 and c["volumes"] == 5   # Bände 1, 3, 4, 5, 6


def test_gegenstand_und_mitglied_treffen_das_hls_ueber_dieselbe_adresse(built):
    """Die Brücke: dieselbe Artikeladresse, die der HLS-Bestand seinen
    Gegenständen gibt — so fallen beide in eine Gruppe."""
    _, g = built
    fam = _node("group", "hbls-3-649-GRAFFENRIEDVON")
    assert (fam, OWL["sameAs"], URIRef("https://hls-dhs-dss.ch/de/articles/023797/")) in g
    emmanuel = _node("person", "hbls-3-649-GRAFFENRIEDVON#28")
    assert (emmanuel, OWL["sameAs"], URIRef("https://hls-dhs-dss.ch/de/articles/016201/")) in g
    place = _node("place", "hbls-5-707-RONCOBEIASCONA")
    assert (place, OWL["sameAs"], URIRef("https://hls-dhs-dss.ch/de/articles/002083/")) in g
    # «wahrscheinlich» geht nicht ein
    assert not list(g.objects(_node("person", "hbls-4-572-LAPALUDLOUISDE"), OWL["sameAs"]))


def test_das_dokument_entsteht_im_jahr_seines_bandes_und_zeigt_auf_den_scan(built):
    _, g = built
    doc = _node("document", "hbls-3-649-GRAFFENRIEDVON")
    assert (doc, OWL["sameAs"], URIRef(PDF.format(v=3, p=649))) in g
    assert (doc, CRM["P129_is_about"], _node("group", "hbls-3-649-GRAFFENRIEDVON")) in g
    creation = URIRef(f"{doc}/creation")
    assert _year(g, creation) == Literal("1926-01-01", datatype=bg.XSD.date)
    band = g.value(creation, PROV["wasDerivedFrom"])
    assert band == URIRef(f"{bg.AH}dataset/hbls/band-3")
    assert (band, OWL["sameAs"], URIRef(PDF.format(v=3, p=649).split("#")[0])) in g


def test_namen_lesbar_aus_den_versalien(built):
    _, g = built
    label = lambda u: str(g.value(u, bg.RDFS.label))
    assert label(_node("group", "hbls-3-649-GRAFFENRIEDVON")) == "von Graffenried"
    assert label(_node("person", "hbls-3-649-GRAFFENRIEDVON#28")) == "Emmanuel von Graffenried"
    assert label(_node("person", "hbls-3-649-GRAFFENRIEDVON#29")) == "Pierre de Lambert von Graffenried"
    assert label(_node("person", "hbls-4-572-LAPALUDLOUISDE")) == "Louis de La Palud"
    assert label(_node("person", "hbls-4-572-LAPALUDLOUISDE#u2")) == "Jean (HBLS: La Palud, Louis de)"
    assert label(_node("place", "hbls-5-707-RONCOBEIASCONA")) == "Ronco bei Ascona"


def test_mitglieder_gehoeren_zur_familie_und_der_artikel_nennt_sie(built):
    _, g = built
    fam = _node("group", "hbls-3-649-GRAFFENRIEDVON")
    emmanuel = _node("person", "hbls-3-649-GRAFFENRIEDVON#28")
    assert (fam, CRM["P107_has_current_or_former_member"], emmanuel) in g
    assert (_node("document", "hbls-3-649-GRAFFENRIEDVON"), CRM["P67_refers_to"], emmanuel) in g
    jean = _node("person", "hbls-4-572-LAPALUDLOUISDE#u2")
    assert (_node("document", "hbls-4-572-LAPALUDLOUISDE"), CRM["P67_refers_to"], jean) in g
    assert not list(g.subjects(CRM["P107_has_current_or_former_member"], jean))


def test_die_zeile_zum_personenartikel_ist_keine_zweite_person(built):
    _, g = built
    louis = _node("person", "hbls-4-572-LAPALUDLOUISDE")
    assert (louis, RDF.type, CRM["E21_Person"]) in g
    assert (_node("person", "hbls-4-572-LAPALUDLOUISDE#u1"), RDF.type, CRM["E21_Person"]) not in g
    assert _year(g, URIRef(f"{louis}/birth")) == Literal("1460-01-01", datatype=bg.XSD.date)


def test_unplausible_jahre_gehen_nicht_ein(built):
    rep, g = built
    pierre = _node("person", "hbls-3-649-GRAFFENRIEDVON#29")   # † «8470»
    assert _year(g, URIRef(f"{pierre}/birth")) == Literal("1330-01-01", datatype=bg.XSD.date)
    assert (URIRef(f"{pierre}/death"), RDF.type, CRM["E69_Death"]) not in g
    anna = _node("person", "hbls-3-649-GRAFFENRIEDVON#31")      # Tod vor der Geburt
    assert (URIRef(f"{anna}/birth"), RDF.type, CRM["E67_Birth"]) not in g
    assert (URIRef(f"{anna}/death"), RDF.type, CRM["E69_Death"]) not in g
    assert rep.withheld["implausible_life_years"] == 2


def test_ein_amt_zweimal_bekommt_keine_zeit_sondern_notizen(built):
    """Zwei Zeitspannen an einem Knoten wären eine falsche Aussage."""
    _, g = built
    pierre = _node("person", "hbls-3-649-GRAFFENRIEDVON#29")
    herr = [u for u in g.subjects(bg.SDH_SLC["P26"], pierre)]
    assert len(herr) == 1
    assert g.value(herr[0], CRM["P4_has_time-span"]) is None
    assert {str(n) for n in g.objects(herr[0], CRM["P3_has_note"])} == {"Billens", "Palézieux, 1340–1350"}
    emmanuel = _node("person", "hbls-3-649-GRAFFENRIEDVON#28")
    roles = {str(g.value(g.value(u, bg.SDH_SLC["P33"]), bg.RDFS.label)): u
             for u in g.subjects(bg.SDH_SLC["P26"], emmanuel)}
    assert set(roles) == {"Landvogt", "Schultheiss"}
    assert _year(g, roles["Landvogt"]) == Literal("1669-01-01", datatype=bg.XSD.date)
    assert "in Lenzburg" in {str(n) for n in g.objects(roles["Landvogt"], CRM["P3_has_note"])}


def test_zwei_ids_die_slug_zusammenlegte_bleiben_zwei_personen(built):
    _, g = built
    a, b = _node("person", "hbls-6-364-SENN#2~2"), _node("person", "hbls-6-364-SENN-2#2")
    assert a != b
    assert (a, RDF.type, CRM["E21_Person"]) in g and (b, RDF.type, CRM["E21_Person"]) in g
    assert str(g.value(a, bg.RDFS.label)) == "Hans Senn" and str(g.value(b, bg.RDFS.label)) == "Jakob Senn"


def test_kein_text_des_artikels_und_keine_verwandtschaft_im_graphen(built):
    _, g = built
    words = {str(o) for o in g.objects() if isinstance(o, Literal)}
    for text in ("Altes Geschlecht", "of_nr", "son"):
        assert not any(text in w for w in words), text


def test_mit_faktoid_ebene_wird_jede_nennung_eine_reference(tmp_path, monkeypatch):
    monkeypatch.setenv("KG_FACTOIDS", "1")
    out = tmp_path / "hbls.nt"
    rep = hbls.export(_db(tmp_path), out, validate=True, commit="test")
    assert rep.validation["ok"], rep.validation
    g = Graph()
    g.parse(out, format="nt")
    refs = list(g.subjects(RDF.type, SDH_INFO["C15"]))
    assert len(refs) == len(list(g.triples((None, CRM["P67_refers_to"], None)))) == rep.counts["members"]


def test_limit_nimmt_die_ersten_artikel(tmp_path, monkeypatch):
    monkeypatch.delenv("KG_FACTOIDS", raising=False)
    # In Bandfolge: AABERLI (Verweis, zählt mit), ALPEN, GRAFFENRIED
    rep = hbls.export(_db(tmp_path), tmp_path / "x.nt", limit=3, commit="test")
    assert rep.counts["documents"] == 2 and rep.withheld["cross_reference_articles"] == 1
