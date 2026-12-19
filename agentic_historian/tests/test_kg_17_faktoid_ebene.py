"""KG-17: die Faktoid-Ebene im Bestandsgraphen — erster Schritt.

Die Anforderungen an den Wissensgraphen (18.12.2026) verlangen, dass der
Graph festhält, *was eine Quelle sagt* (sdh-info:C23 Factoid), und dass
eine Nennung nicht die Person ist (M-1, M-4, M-5). Dieser Schritt baut die
Ebene **neben** dem bisherigen Graphen, schaltbar (``KG_FACTOIDS=1`` oder
``Build(factoids=True)``), damit sie an einem Bestand gemessen werden kann,
bevor P67 und E13 ersetzt werden.

Die Begriffe stehen in keinem publizierten OntoMe-Profil; der Namensraum
«SDHSS Information Sources and Metadata» (74, ongoing) ist darum als ganzer
eingefroren (``ontome.NAMESPACES``).

Run from the repo root:
    pytest agentic_historian/tests/test_kg_17_faktoid_ebene.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from rdflib import Graph, RDF

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from knowledge_hub import bestandsgraph as bg                 # noqa: E402
from knowledge_hub.ontology import ontome, registry           # noqa: E402
from knowledge_hub.ontology import validate as v              # noqa: E402
from knowledge_hub.ontology.registry import CRM, SDH_INFO     # noqa: E402
from knowledge_hub.sources import dodis                       # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_kg_7_dodis_export as kg7                           # noqa: E402

I = str(SDH_INFO)


# ── der Namensraum-Schnappschuss ─────────────────────────────────────────

def test_der_namensraum_ist_eingefroren_und_reicht_bis_cidoc():
    voc = ontome.load()
    assert 74 in voc.namespace_ids
    erwartet = {"C23": "E89_Propositional_Object", "C15": "E73_Information_Object",
                "C4": "E89_Propositional_Object", "C16": "E33_Linguistic_Object"}
    for kuerzel, vorfahr in erwartet.items():
        vorfahren = {a.rsplit("/", 1)[1] for a in voc.ancestors(I + kuerzel)}
        assert vorfahr in vorfahren, f"{kuerzel}: {sorted(vorfahren)}"


def test_eine_klasse_in_der_scope_note_ist_keine_oberklasse():
    """Gemessen 19.12.2026: der Ausdruck las über «Subclass of» hinaus in die
    Scope Note, und C16 Chunk bekam C25 Chunk Type als Elternteil."""
    voc = ontome.load()
    chunk = voc.classes[I + "C16"]
    rolle = voc.classes[I + "C4"]
    assert [voc.class_by_id(p).identifier for p in chunk.parents] == ["E33"]
    assert [voc.class_by_id(p).identifier for p in rolle.parents] == ["E89"]

    html = ('<h3>Subclass of:</h3><a href="/class/32/namespace/188">E33</a>'
            '<h3>Scope note:</h3><p>siehe <a href="/class/2016/namespace/74">C25</a></p>')
    block = ontome._RE_SUBCLASS_BLOCK.search(html.replace("<h3>Scope", "Scope"))
    assert ontome._RE_CLASS_LINK.findall(block.group(1)) == ["32"]


def test_namespace_records_haben_die_form_der_profile():
    raw = {"classAttribute": [
        {"id": "2014", "label": "C23 Factoid", "baseIri": I},
        {"id": "81", "label": "E89 Propositional Object",
         "baseIri": "http://www.cidoc-crm.org/cidoc-crm/"}],
        "propertyAttribute": [
        {"id": "3156", "label": "P21 is present in (mentions)", "baseIri": I,
         "domain": "1963", "range": "67"}]}
    klassen, props = ontome.namespace_records(raw, I, parents_of=lambda cid: [81])
    nach_uri = {k["classURI"]: k for k in klassen}
    assert nach_uri[I + "C23"]["parentClasses"] == [81]
    # eine fremde Klasse: CIDOC-URI mit Unterstrichen, ihre Eltern nicht erfragt
    assert nach_uri["http://www.cidoc-crm.org/cidoc-crm/E89_Propositional_Object"]["parentClasses"] == []
    assert props == [{"propertyID": 3156, "propertyURI": I + "P21",
                      "propertyIdentifierInNamespace": "P21",
                      "propertyLabel": "is present in (mentions)", "namespaceURI": I,
                      "propertyDomain": 1963, "propertyRange": 67}]


def test_das_register_kennt_die_begriffe_der_ebene():
    for lokal in ("C23", "C15", "C4", "P21", "P23", "P6", "P9"):
        assert registry.term(I + lokal) is not None, lokal
    assert registry.term(str(CRM["P148_has_component"])) is not None


# ── der Bau ──────────────────────────────────────────────────────────────

def _klein(factoids: bool) -> bg.Build:
    b = bg.Build(bg.Dataset("probe", "Probe", "1"), factoids=factoids)
    doc = b.document("d1", "Ein Brief")
    p = b.person("p1", "Hans")
    ort = b.place("o1", "Bern")
    b.mention(doc, p)
    b.role(doc, p, "absender")
    b.role(doc, ort, "empfangsort")
    return b


def test_ohne_schalter_bleibt_der_graph_wie_er_war(monkeypatch):
    monkeypatch.delenv("KG_FACTOIDS", raising=False)
    b = bg.Build(bg.Dataset("probe", "Probe", "1"))
    assert b.factoids is False
    g = _klein(False).g
    assert not [t for t in g if any(str(x).startswith(I) for x in t)]


def test_der_schalter_kommt_aus_der_umgebung(monkeypatch):
    monkeypatch.setenv("KG_FACTOIDS", "1")
    assert bg.Build(bg.Dataset("probe", "Probe", "1")).factoids is True


def test_eine_nennung_wird_eine_reference_neben_p67():
    g = _klein(True).g
    refs = list(g.subjects(RDF.type, SDH_INFO["C15"]))
    # eine aus mention(), eine aus der Ortsrolle
    assert len(refs) == 2
    ziele = {}
    for r in refs:
        doc = g.value(r, SDH_INFO["P21"])
        ent = g.value(r, SDH_INFO["P23"])
        # Ausdrücklich nicht None: rdflib liest None im Muster als «beliebig»,
        # und eine Nennung ohne Ziel bestand so den Satz (Gegenprobe 19.12.).
        assert doc is not None and ent is not None, r
        assert str(doc).endswith("/document/d1")
        ziele[str(ent).rsplit("/", 2)[-2]] = (doc, ent)
    assert set(ziele) == {"person", "place"}
    doc, person = ziele["person"]
    assert (doc, CRM["P67_refers_to"], person) in g


def test_eine_rolle_wird_ein_factoid_mit_akteursrolle():
    g = _klein(True).g
    rollen = list(g.subjects(RDF.type, SDH_INFO["C4"]))
    assert len(rollen) == 1
    r = rollen[0]
    factoid = g.value(None, CRM["P148_has_component"], r)
    assert (factoid, RDF.type, SDH_INFO["C23"]) in g
    doc = g.value(None, CRM["P148_has_component"], factoid)
    assert str(doc).endswith("/document/d1")
    assert str(g.value(r, SDH_INFO["P6"])).endswith("/person/p1")
    assert str(g.value(g.value(r, SDH_INFO["P9"]), bg.RDFS.label)) == "absender"


def test_ein_ort_bekommt_keine_akteursrolle():
    """C4 verlangt einen Akteur (P6 → E39). Bullinger gibt Orten eine Rolle
    (Empfangsort) — beim ersten Bau meldete die Prüfung genau das."""
    g = _klein(True).g
    ort_factoids = [f for f in g.subjects(RDF.type, SDH_INFO["C23"]) if "/empfangsort/" in str(f)]
    assert len(ort_factoids) == 1
    assert not [r for r in g.objects(ort_factoids[0], CRM["P148_has_component"])
                if (r, RDF.type, SDH_INFO["C4"]) in g]


def test_jeder_knoten_der_ebene_traegt_seine_herkunft():
    g = _klein(True).g
    for cls in ("C23", "C15", "C4"):
        for s in g.subjects(RDF.type, SDH_INFO[cls]):
            assert g.value(s, bg.PROV["wasDerivedFrom"]) is not None, s


def test_dodis_mit_faktoid_ebene_ist_valide_mit_shacl(tmp_path, monkeypatch):
    """Ein ganzer Bestand aus der Fixture, mit eingeschalteter Ebene, gegen
    Domain und Range aus den Schnappschüssen und SHACL. Dazu die Zählung:
    so viele Reference wie P67, so viele Factoids wie E13-Rollen."""
    monkeypatch.setenv("KG_FACTOIDS", "1")
    out = tmp_path / "dodis.nt"
    rep = dodis.export(kg7._db(tmp_path), out, validate=True, shacl=True, commit="test",
                       wikidata_map=None)
    assert rep.validation["ok"], rep.validation
    g = Graph()
    g.parse(out, format="nt")
    p67 = len(list(g.triples((None, CRM["P67_refers_to"], None))))
    e13 = len(list(g.subjects(RDF.type, CRM["E13_Attribute_Assignment"])))
    assert p67 and len(list(g.subjects(RDF.type, SDH_INFO["C15"]))) == p67
    assert e13 and len(list(g.subjects(RDF.type, SDH_INFO["C23"]))) == e13
