"""Verknüpfungen zwischen den Beständen (knowledge_hub/verknuepfung, Schritte 1–4).

Die Fälle sind die, an denen die erste Fassung falsch lag (gemessen 20.12.2026): «Hotz» fiel aus dem
Block, weil der Schlüssel auf zwei Buchstaben gekürzt wurde; «von» rutschte gefaltet («uon») an den
Stoppwörtern vorbei; «Martin Bucer» glich «Martin Luther»; Bullinger nennt 1541 Dagobert I. (†638), und
ein Wirkungsfenster wurde als Lebenszeit gelesen; Lexika datieren Artikel mit dem Erscheinungsjahr.

Run from the repo root:
    pytest agentic_historian/tests/test_kg_23_verknuepfung.py
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from knowledge_hub.verknuepfung import bewerten as B, fenster as F, karten as K, namen as N, wortlaut as W  # noqa: E402


# ── namen ───────────────────────────────────────────────────────────────────

def test_fold_merges_the_historical_variants():
    assert N.fold("Ruͤdger Maneſſe") == N.fold("Rüdiger Manesse".replace("ü", "u").replace("Rudiger", "Rudger"))
    assert N.fold("Heinrich Vogtt") == N.fold("Heinrich Vogt")


def test_register_forms_become_comparable_variants():
    v = N.variants(["Aberli, Hans Reinhart (Eberli)"])
    assert v == {"hans reinhart aberli", "hans reinhart eberli"}
    assert N.variants(["Hartmann von Windegg"]) == {"hartman uindeg"}           # «von» gefaltet («uon») fällt weg


def test_a_short_surname_keeps_its_block():
    assert N.surname_key("iohanes hos") == "hos"                                  # Hotz
    assert N.surname_key("hans muleren") == "muler"


def test_a_shared_forename_does_not_carry_a_surname():
    luther, bucer = N.variants(["Luther, Martin"]), N.variants(["Martin Bucer"])
    assert N.similarity(luther, bucer) == 0.0
    assert N.similarity(N.variants(["Peter Imhag"]), N.variants(["Hag, Peter"])) > 0.85
    assert N.similarity(N.variants(["Johannes Hotz"]), N.variants(["Hotz, Johannes"])) == 1.0


# ── Zeit ────────────────────────────────────────────────────────────────────

def test_a_mention_says_born_before_not_alive_then():
    dagobert = K.span({"geburt": "608", "tod": "638"})
    in_bullinger = K.span({"von": "1541", "bis": "1546"})
    assert K.compatible(dagobert, in_bullinger)
    late_born = K.span({"geburt": "1700", "tod": "1760"})
    assert not K.compatible(K.span({"geburt": "1565", "tod": "1630"}), K.span({"von": "1547", "bis": "1547"}))  # Herter
    era = {"dodis": (1758, 2020), "ssrq": (900, 1850)}
    assert not K.compatible(K.span({"bestand": "dodis", "von": "1946", "bis": "1946"}, era), K.span({"bestand": "ssrq"}, era))  # Fenk
    assert not K.compatible(K.span({"geburt": "1925", "tod": "2006"}), K.span({"bestand": "ssrq"}, {"ssrq": (900, 1800)}))
    assert not K.compatible(late_born, in_bullinger)
    assert not K.compatible(K.span({"geburt": "1617", "tod": "1676"}), K.span({"geburt": "1800", "tod": "1870"}))
    assert K.compatible(None, dagobert)


def test_lexica_and_lists_take_their_window_elsewhere():
    assert F.WINDOW_FROM["hbls"] is None and F.WINDOW_FROM["hls"] is None and F.WINDOW_FROM["mls"] is None
    assert F.WINDOW_FROM["zhrat"] == "memberships"
    assert F._plain("Rudolf@de") == "Rudolf" and F._plain('"Hans"@de') == "Hans"


# ── Schritt 1 ───────────────────────────────────────────────────────────────

def _vv(tmp: Path) -> tuple[Path, Path]:
    norm = tmp / "vv" / "data" / "norm"
    people = {
        "bullinger": [{"id": "bullinger:P1", "name": "Konrad Gessner", "forms": [], "ids": {"gnd": "118538731"}},
                      {"id": "bullinger:P2", "name": "Martin Bucer", "forms": [], "ids": {}}],
        "qsg": [{"id": "qsg:p1", "name": "Gesner, Konrad", "forms": [], "ids": {"gnd": "118538731"}},
                {"id": "qsg:p2", "name": "Luther, Martin", "forms": [], "ids": {}}],
    }
    for src, rows in people.items():
        (norm / src).mkdir(parents=True)
        (norm / src / "persons.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (tmp / "vv" / "links").mkdir()
    with (tmp / "vv" / "links" / "same_documents.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["a", "b", "stufe", "belege", "tage", "cos"])
        w.writerow(["bullinger:100", "qsg:QSG_AF_23-96", "sicher", "wortlaut", "0", "0.5"])
        w.writerow(["bullinger:101", "qsg:QSG_AF_23-97", "sicher", "wortlaut", "0", "0.5"])
        w.writerow(["bullinger:102", "qsg:QSG_AF_23-98", "möglich", "inhalt", "0", "0.5"])
    m = tmp / "mentions.json"
    m.write_text(json.dumps({"bullinger:P1": ["bullinger:100", "bullinger:101", "bullinger:102"],
                             "bullinger:P2": ["bullinger:100"],
                             "qsg:p1": ["qsg:QSG_AF_23-96", "qsg:QSG_AF_23-97", "qsg:QSG_AF_23-98"],
                             "qsg:p2": ["qsg:QSG_AF_23-96"]}))
    return tmp / "vv", m


def test_persons_named_in_both_copies_of_a_piece_pair_up(tmp_path):
    vv, m = _vv(tmp_path)
    rows, rep = W.run(vv, m)
    assert [(r["a"], r["b"], r["support"], r["grade"], r["kennung"]) for r in rows] == [
        ("bullinger:P1", "qsg:p1", 2, "stark", "ja")]                            # Bucer ≠ Luther; «möglich» zählt nicht
    assert rep["je_stufe"]["stark"]["praezision"] == 1.0


# ── Schritt 4 ───────────────────────────────────────────────────────────────

def test_ids_decide_by_scheme():
    a = B.scheme_ids(["https://hls-dhs-dss.ch/de/articles/014415/", "https://d-nb.info/gnd/123"])
    b = B.scheme_ids(["https://hls-dhs-dss.ch/de/articles/014415/"])
    c = B.scheme_ids(["https://www.wikidata.org/entity/Q1"])
    assert B.verdict(a, b) == "ja" and B.verdict(a, c) == "" and B.verdict(b, B.scheme_ids(
        ["https://hls-dhs-dss.ch/de/articles/000001/"])) == "nein"


def test_grades():
    base = {"name": 0.95, "nachname_n": 10, "geburt_gleich": True, "tod_gleich": True, "jahr_widerspricht": False,
            "rolle_gleich": False, "embedding": None, "herkunft": "namen"}
    assert B.grade(base) == "stark"
    assert B.grade({**base, "tod_gleich": False, "nachname_n": 500}) == "mittel"
    assert B.grade({**base, "jahr_widerspricht": True}) == "schwach"            # ein Jahr weicht ab: nie stark
    assert B.grade({**base, "name": 0.85}) == "schwach"
    mid = {**base, "tod_gleich": False, "nachname_n": 500}
    assert B.grade({**mid, "embedding": 0.80}) == "schwach"                    # Embedding widerspricht
    assert B.grade({**base, "name": 0.85, "geburt_gleich": False, "tod_gleich": False, "embedding": 0.96}) == "mittel"


def test_the_card_does_not_call_a_mention_a_life():
    t = K.card_text({"label": "Fritz Real", "names": [], "roles": [], "von": "1939", "bis": "2006"})
    assert "erwähnt 1939–2006" in t and "–" in t and "1939–2006 ·" not in t


# ── Schritt 5: die Ebene links ──────────────────────────────────────────────

from knowledge_hub.sources import links as L  # noqa: E402
from knowledge_hub.verknuepfung import ebene as EB  # noqa: E402

ID = "https://tei.dh.unibe.ch/id/"


def test_vv_ids_land_on_the_graph_uris():
    assert EB.vv_uri("bullinger:P3196") == ID + "bullinger/person/p3196"
    assert EB.vv_uri("qsg:p8f47f0a9") == ID + "qsgreg/person/p8f47f0a9"
    assert EB.vv_uri("ssrq:person027161") == ID + "ssrq/person/per027161"
    assert EB.vv_uri("sg:stadtasg-actors-87") is None                       # kein Bestand


def _cand(a, b, stufe, kennung="", **kw):
    return json.dumps({"a": a, "b": b, "stufe": stufe, "kennung": kennung, "name": 0.97, "embedding": 0.93,
                       "geburt_gleich": True, "tod_gleich": False, "rolle_gleich": False, **kw}) + "\n"


def test_only_unjudged_strong_and_middle_pairs_go_into_the_layer(tmp_path):
    p, q, r = ID + "hls/person/1", ID + "hbls/person/x", ID + "sikart/person/9"
    (tmp_path / "kandidaten.jsonl").write_text(
        _cand(p, q, "stark") + _cand(q, r, "mittel") + _cand(p, r, "schwach")
        + _cand(r, ID + "kf/person/per1", "stark", kennung="ja")                # schon über sameAs verbunden
        + _cand(r, ID + "kf/person/per2", "mittel", kennung="nein"))            # Kennung widerspricht
    with (tmp_path / "wortlaut.tsv").open("w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["a", "b", "name_a", "name_b", "sim", "support", "grade", "kennung", "docs"])
        w.writerow(["bullinger:P1", "qsg:p1", "", "", "1.0", "2", "stark", "", "bullinger:1=qsg:Q-1"])
        w.writerow(["bullinger:P2", "qsg:p2", "", "", "0.9", "1", "mittel", "", ""])      # nicht gemessen
    rows, n = EB.collect(tmp_path)
    assert sorted((r["stufe"], r["herkunft"]) for r in rows) == [
        ("mittel", "karten"), ("stark", "karten"), ("stark", "wortlaut")]
    assert n["karten_stark_kennung_ja"] == 1 and n["karten_mittel_kennung_nein"] == 1
    w = next(r for r in rows if r["herkunft"] == "wortlaut")
    assert w["a"] == ID + "bullinger/person/p1" and "in 2 Stücken" in w["belege"]


def test_the_layer_asserts_candidates_never_identity(tmp_path):
    p, q, r = ID + "hls/person/1", ID + "hbls/person/x", ID + "sikart/person/9"
    part = tmp_path / "p.nt"
    part.write_text("".join(f"<{u}> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> "
                            "<http://www.cidoc-crm.org/cidoc-crm/E21_Person> .\n" for u in (p, q, r)))
    assert L.persons([part]) == {p, q, r}
    rows = [{"a": q, "b": p, "stufe": "stark", "herkunft": "karten", "belege": "Name 0.97"},
            {"a": p, "b": q, "stufe": "stark", "herkunft": "karten", "belege": "doppelt"},
            {"a": p, "b": ID + "ssrq/person/per9", "stufe": "mittel", "herkunft": "wortlaut", "belege": ""}]
    g, rep = L.build(rows, L.persons([part]), version="t")
    from rdflib import URIRef
    from rdflib.namespace import OWL
    e13 = list(g.subjects(L.RDF.type, L.CRM["E13_Attribute_Assignment"]))
    assert len(e13) == 1
    assert g.value(e13[0], L.CRM["P140_assigned_attribute_to"]) == URIRef(q) or \
        g.value(e13[0], L.CRM["P140_assigned_attribute_to"]) == URIRef(p)
    assert not list(g.triples((None, OWL.sameAs, None)))
    assert rep.counts["links"] == 1 and rep.withheld == {"duplicate_pair": 1, "person_not_in_graph": 1}
    g2, _ = L.build(list(reversed(rows)), L.persons([part]), version="t")
    assert {str(s) for s in g2.subjects(L.RDF.type, L.CRM["E13_Attribute_Assignment"])} == {str(e13[0])}


def test_the_layer_is_off_until_switched_on():
    from knowledge_hub import bestand_build as bb
    lay = next(x for x in bb.LAYERS if x.name == "links")
    assert lay.graph.endswith("/graph/links") and not lay.default_on
    assert [x.name for x, _ in bb.layers_enabled({"KG_LINKS": "1"})] == ["links"]
    assert set(lay.reads) == {s.name for s in bb.SOURCES}                     # alle Bestände
