"""GND and Wikidata for persons that carry only an HLS ID (20.12.2026).

Many persons in the holdings graph have an HLS ID and neither GND nor
Wikidata — all 24 277 HLS persons, 908 in the SSRQ register, 116 in
Königsfelden (measured on :7019). Wikidata records the HLS ID as P902, six
digits with leading zeros; ``crosswalks/hls_wikidata.py`` turns P902 → P227
into a crosswalk, ``sources/_common.link_hls_authorities`` into ``owl:sameAs``
at the one place every export passes, ``write_sorted_ntriples``. An HLS ID
that Wikidata gives to two items gets nothing; so does an item with two HLS
IDs; a person that already has a GND or a QID keeps what its source says.

Offline. Run from the repo root:
    pytest agentic_historian/tests/test_kg_20_hls_wikidata.py
"""

import json
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from rdflib import Graph, Literal, RDF, URIRef
from rdflib.namespace import OWL, RDFS

from knowledge_hub.crosswalks import hls_wikidata as hw
from knowledge_hub.sources import _common

MAP = PKG / "knowledge_hub" / "crosswalks" / "hls_wikidata.json"
E21 = URIRef("http://www.cidoc-crm.org/cidoc-crm/E21_Person")
E53 = URIRef("http://www.cidoc-crm.org/cidoc-crm/E53_Place")
HLS = "https://hls-dhs-dss.ch/de/articles/{}/"
ID = "https://tei.dh.unibe.ch/id/test/person/{}"


def _row(q, hls, gnd=""):
    return {"item": f"http://www.wikidata.org/entity/{q}", "hls": hls, "gnd": gnd}


def _same(g, s):
    return sorted(str(o) for o in g.objects(URIRef(s), OWL.sameAs))


def _crosswalk(tmp_path, persons):
    p = tmp_path / "cw.json"
    p.write_text(json.dumps({"persons": persons}), encoding="utf-8")
    return p


# ── the crosswalk ────────────────────────────────────────────────────────────

def test_wikidata_rows_become_one_row_per_hls_id():
    res = hw.build([_row("Q124408", "018054", "118855344"), _row("Q123034", "10447")])
    assert res["persons"]["018054"] == {"wikidata": "Q124408", "gnd": "118855344"}
    # six digits with leading zeros, as P902 and the HLS article URIs write it
    assert res["persons"]["010447"] == {"wikidata": "Q123034"}
    assert res["ambiguous"] == {}


def test_an_hls_id_on_two_items_gets_nothing():
    res = hw.build([_row("Q1", "023866", "1"), _row("Q2", "023866", "2"), _row("Q3", "000001", "3")])
    assert "023866" not in res["persons"]
    assert res["ambiguous"] == {"023866": ["Q1", "Q2"]}
    assert res["persons"]["000001"] == {"wikidata": "Q3", "gnd": "3"}


def test_an_item_with_two_hls_ids_gets_nothing():
    """It would make two HLS persons one."""
    res = hw.build([_row("Q9", "021433", "7"), _row("Q9", "021434", "7")])
    assert res["persons"] == {}
    assert res["items_with_several_hls"] == {"Q9": ["021433", "021434"]}


def test_an_item_with_two_gnd_keeps_its_qid_but_no_gnd():
    res = hw.build([_row("Q5", "000005", "111"), _row("Q5", "000005", "222")])
    assert res["persons"]["000005"] == {"wikidata": "Q5"}
    assert res["multi_valued_left_out"] == {"gnd": 1}


def test_the_committed_crosswalk_is_dated_and_sound():
    doc = json.loads(MAP.read_text(encoding="utf-8"))
    meta, persons = doc["_meta"], doc["persons"]
    assert meta["queried"][:4] == "2026" and "Wikidata" in meta["source"]
    assert meta["counts"]["hls_ids"] == len(persons) > 20_000
    assert meta["counts"]["gnd"] == sum("gnd" in r for r in persons.values())
    assert persons["018054"] == {"wikidata": "Q124408", "gnd": "118855344"}   # Hans Waldmann
    assert all(len(h) == 6 and h.isdigit() for h in persons)
    assert not set(doc["ambiguous"]) & set(persons)
    several = {h for hs in doc["items_with_several_hls"].values() for h in hs}
    assert not several & set(persons)
    qids = [r["wikidata"] for r in persons.values()]
    assert len(qids) == len(set(qids)), "one item for two HLS IDs would merge two persons"


# ── the link in the graph ────────────────────────────────────────────────────

def _graph():
    g = Graph()
    for key, uris in {
        "only-hls": [HLS.format("018054")],
        "has-gnd": [HLS.format("018054"), "https://d-nb.info/gnd/999"],
        "has-qid": [HLS.format("018054"), "https://www.wikidata.org/entity/Q1"],
        "two-hls": [HLS.format("018054"), HLS.format("010447")],
        "unknown": [HLS.format("999999")],
        "no-gnd-in-wd": [HLS.format("010447")],
    }.items():
        s = URIRef(ID.format(key))
        g.add((s, RDF.type, E21))
        g.add((s, RDFS.label, Literal(key)))
        for u in uris:
            g.add((s, OWL.sameAs, URIRef(u)))
    place = URIRef("https://tei.dh.unibe.ch/id/test/place/bern")
    g.add((place, RDF.type, E53))
    g.add((place, OWL.sameAs, URIRef(HLS.format("018054"))))
    return g


CW = {"018054": {"wikidata": "Q124408", "gnd": "118855344"}, "010447": {"wikidata": "Q123034"}}


def test_a_person_with_only_an_hls_id_gets_gnd_and_wikidata(tmp_path):
    g = _graph()
    counts = _common.link_hls_authorities(g, _crosswalk(tmp_path, CW))
    assert _same(g, ID.format("only-hls")) == [
        "https://d-nb.info/gnd/118855344", HLS.format("018054"),
        "https://www.wikidata.org/entity/Q124408"]
    assert _same(g, ID.format("no-gnd-in-wd")) == [
        HLS.format("010447"), "https://www.wikidata.org/entity/Q123034"]
    assert counts == {"persons_with_hls": 6, "wikidata": 2, "gnd": 1, "kept_own": 2,
                      "unknown": 1, "several_hls": 1}


def test_what_the_source_says_is_kept(tmp_path):
    g = _graph()
    _common.link_hls_authorities(g, _crosswalk(tmp_path, CW))
    assert _same(g, ID.format("has-gnd")) == ["https://d-nb.info/gnd/999", HLS.format("018054")]
    assert _same(g, ID.format("has-qid")) == [HLS.format("018054"), "https://www.wikidata.org/entity/Q1"]
    assert _same(g, ID.format("two-hls")) == [HLS.format("010447"), HLS.format("018054")]
    assert _same(g, ID.format("unknown")) == [HLS.format("999999")]
    # only persons: an HLS place article is not a person's authority record
    assert _same(g, "https://tei.dh.unibe.ch/id/test/place/bern") == [HLS.format("018054")]


def test_every_export_passes_the_link_and_the_manifest_counts_it(tmp_path):
    out = tmp_path / "test.nt"
    _common.write_sorted_ntriples(_graph(), out, hls_wikidata=_crosswalk(tmp_path, CW))
    text = out.read_text(encoding="utf-8")
    assert "<https://tei.dh.unibe.ch/id/test/person/only-hls> " \
           "<http://www.w3.org/2002/07/owl#sameAs> <https://d-nb.info/gnd/118855344> ." in text
    m = json.loads(_common.write_manifest(_common.ExportReport(source="test"), out).read_text())
    assert m["hls_wikidata"]["gnd"] == 1


def test_without_a_crosswalk_nothing_changes(tmp_path):
    g = _graph()
    n = len(g)
    assert _common.link_hls_authorities(g, None)["wikidata"] == 0
    assert _common.link_hls_authorities(g, tmp_path / "missing.json")["wikidata"] == 0
    assert len(g) == n
