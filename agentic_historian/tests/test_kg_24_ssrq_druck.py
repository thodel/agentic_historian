"""SSRQ-Druckbände aus vernetzte-vormoderne — Bestand «ssrqdruck» (sources/_editionen.py).

Die Fixture nimmt die Zeilenformen von vv ``data/norm/ssrq`` (gemessen 22.12.2026, vv b0ef739):
Personen mit ``ids.ssrq`` (Brücke zum Register) und ``ids.hls``, Orte mit Koordinaten der Stufen
«sicher», «wahrscheinlich» und «möglich», Stücke aus Druck- und TEI-Bänden, eines mit Regest;
``mentions.json`` mit Erwähnungen in Druck- und TEI-Stücken.

Run from the repo root:
    pytest agentic_historian/tests/test_kg_24_ssrq_druck.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from rdflib import Graph, URIRef

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from knowledge_hub.ontology.registry import CRM, OWL          # noqa: E402
from knowledge_hub.sources import _editionen as E             # noqa: E402
from knowledge_hub.sources import ssrq_druck as S             # noqa: E402

ID = "https://tei.dh.unibe.ch/id/ssrqdruck/"
R = "https://thodel.github.io/ssrq_print_pages/r/eintrag.html#"
GEO = "http://www.w3.org/2003/01/geo/wgs84_pos#"


def _p(key, name, ids=None, note=None):
    return {"birth": None, "death": None, "docs": 1, "extra": {"volumes": ["AG_II_1"]}, "forms": [name],
            "id": f"ssrq:{key}", "ids": ids or {}, "local_id": key, "name": name, "note": note,
            "occupation": None, "places": ["AG"], "roles": [], "source": "ssrq", "url": R + key, "years": [1459]}


def _o(key, name, grade=None, lat=None, lon=None, ids=None):
    r = {"docs": 2, "forms": [name], "id": f"ssrq:{key}", "ids": ids or {}, "kind": None, "lat": lat,
         "local_id": key, "lon": lon, "name": name, "source": "ssrq", "url": R + key, "years": [1422, 1754]}
    if grade:
        r["coord_grade"] = grade
    return r


def _d(key, edition, regest=None, date=None, year=None):
    vol, no = key.split("-", 1)
    return {"date": date, "date_text": date, "extra": {"canton": "AG", "edition": edition, "no": no, "volume": vol},
            "id": f"ssrq:{key}", "kind": "Rechtsquelle", "lang": "de", "local_id": key, "machine": [],
            "place": None, "regest": regest, "source": "ssrq", "text_kind": None, "title": f"Stück {no}",
            "url": f"https://thodel.github.io/ssrq_print_pages/v/{vol}/d/{no}.html", "words": 10,
            "year": year, "year_to": None}


PERSONS = [
    _p("person011415", "Indermühle, Ulrich", {"ssrq": "per011415"}, note="von Lenzburg"),
    _p("person000004", "A, Berchtolt von"),
    _p("person000077", "Waldmann, Hans", {"hls": "018926", "ssrq": "per000123"}),
]
PLACES = [
    _o("place000006", "A. Bremgarten", "sicher", 47.35278, 8.34, {"hls": "001662"}),
    _o("place000007", "Arburg", "wahrscheinlich", 47.29, 7.90),
    _o("place000008", "Aarau?", "möglich", 47.39, 8.04),
    _o("place000003", "A"),
]
DOCS = [
    _d("AG_II_1-1-3", "Druck", regest="Der Graf verleiht das Gericht.", date="1238-02-17", year=1238),
    _d("AG_II_1-2", "Druck", year=1300),
    _d("SSRQ-FR-I_2_8-1-1", "digital", year=1400),
]
MENTIONS = {
    "ssrq:person011415": ["ssrq:AG_II_1-1-3", "ssrq:SSRQ-FR-I_2_8-1-1"],   # das zweite: TEI-Band
    "ssrq:person000077": ["ssrq:AG_II_1-2"],
    "ssrq:place000006": ["ssrq:AG_II_1-1-3"],
    "qsg:p93b53886": ["qsg:QSG_AF_13-12"],                                # andere Quelle
}


def _export(tmp_path, **kw):
    d = tmp_path / "vv" / "ssrq"
    d.mkdir(parents=True)
    for name, rows in (("persons", PERSONS), ("places", PLACES), ("documents", DOCS)):
        (d / f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                         encoding="utf-8")
    m = tmp_path / "vv" / "mentions.json"
    m.write_text(json.dumps(MENTIONS), encoding="utf-8")
    out = tmp_path / "ssrq_druck.nt"
    rep = S.export(d, out, mentions=m, **kw)
    g = Graph()
    g.parse(out, format="nt")
    return rep, g


def test_counts_and_what_is_held_back(tmp_path):
    rep, _ = _export(tmp_path, validate=True, shacl=True)
    assert rep.validation["ok"], rep.validation
    c, w = rep.counts, rep.withheld
    assert (c["Personen"], c["Orte"], c["Stücke"], c["Erwähnungen"]) == (3, 4, 2, 3)
    assert w["Stück: TEI-Band, schon im Bestand ssrq (editio-data)"] == 1
    assert w["Erwähnung: Stück fehlt oder ausgelassen"] == 1
    assert w["Stück: Regest (Editionstext, nicht gebaut)"] == 1
    assert c["Orte mit Koordinaten"] == 1
    assert w["Ort: Koordinate wahrscheinlich (nicht sicher, nicht gebaut)"] == 1
    assert w["Ort: Koordinate möglich (nicht sicher, nicht gebaut)"] == 1
    assert c["Personen mit Brücke"] == 2 and c["Orte mit Brücke"] == 1
    assert json.loads((tmp_path / "ssrq_druck.nt.manifest.json").read_text())["source"] == "ssrqdruck"


def test_the_register_bridge_uses_the_uri_of_ssrq_and_kf(tmp_path):
    from knowledge_hub.sources import ssrq
    _, g = _export(tmp_path)
    p = URIRef(ID + "person/person011415")
    assert (p, OWL.sameAs, URIRef(ssrq.REG + "per011415")) in g
    assert (p, OWL.sameAs, URIRef(R + "person011415")) in g
    assert (URIRef(ID + "person/person000077"), OWL.sameAs,
            URIRef("https://hls-dhs-dss.ch/de/articles/018926/")) in g
    assert set(g.objects(URIRef(ID + "person/person000004"), OWL.sameAs)) == {URIRef(R + "person000004")}


def test_no_edition_text_and_no_tei_piece(tmp_path):
    _, g = _export(tmp_path)
    assert not any("verleiht" in str(o) for o in g.objects())
    assert not any("SSRQ-FR" in str(s) for s in g.subjects())
    d = URIRef(ID + "document/ag-ii-1-1-3")
    assert (d, CRM["P67_refers_to"], URIRef(ID + "person/person011415")) in g


def test_only_sure_coordinates(tmp_path):
    _, g = _export(tmp_path)
    lat = URIRef(GEO + "lat")
    assert g.value(URIRef(ID + "place/place000006"), lat) is not None
    for key in ("place000007", "place000008", "place000003"):
        assert g.value(URIRef(ID + f"place/{key}"), lat) is None, key


def test_an_ungraded_coordinate_is_the_sources_own(tmp_path):
    """Der Kern lässt eine Koordinate ohne Stufe stehen (QSG: aus dem Register selbst)."""
    ed = E.Edition(key="t", label="t", source="ssrq")
    assert ed.coord_grades == ("sicher",) and ed.with_regest


def test_a_day_the_calendar_lacks_counts_as_its_year():
    """BE II/9 Nr. 440 ist im Druck «1358 Februar 29» datiert; xsd:date kann das nicht tragen."""
    assert E._span({"date": "1358-02-29", "year": 1358}) == ("1358-01-01", "1358-12-31")
    assert E._span({"date": "1360-02-29", "year": 1360}) == ("1360-02-29", "1360-02-29")


def test_pieces_that_differ_only_in_case_stay_two(tmp_path):
    """BE II/11 Nr. 178a und 178A (und BE I/5 «1-2»/«1_2»): bg.slug falte sie zu einem Knoten."""
    global DOCS, MENTIONS
    old_d, old_m = DOCS, MENTIONS
    DOCS = old_d + [_d("BE_II_11-178a", "Druck", year=1400), _d("BE_II_11-178A", "Druck", year=1401)]
    MENTIONS = {**old_m, "ssrq:person000004": ["ssrq:BE_II_11-178A"]}
    try:
        rep, g = _export(tmp_path, validate=True, shacl=True)
    finally:
        DOCS, MENTIONS = old_d, old_m
    assert rep.validation["ok"], rep.validation
    assert rep.counts["Stücke"] == 4 and rep.counts["Stücke: URI mit Zusatz (Kennung nur in der Schreibung verschieden)"] == 2
    docs = {s for s in g.subjects(CRM["P67_refers_to"], URIRef(ID + "person/person000004"))}
    assert len(docs) == 1 and str(next(iter(docs))).startswith(ID + "document/be-ii-11-178a-")
    assert URIRef(ID + "document/ag-ii-1-1-3") in set(g.subjects())                   # die übrigen bleiben lesbar
