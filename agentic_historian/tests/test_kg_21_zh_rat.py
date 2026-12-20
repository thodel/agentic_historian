"""Der Kleine Rat von Zürich 1225–1798 (Schnyders Register, Excel des Staatsarchivs) — Bestand «zhrat».

Die Fixture nimmt Zeilenformen der echten Tabelle (gemessen 20.12.2026): Zusätze im
Vornamen («Felix, der elter»), umgestellte Familiennamen («Will, von»), den hörnenen
Rat mit Handwerk statt Zunft («Pfister»), einen Drittelsrat vor 1336, den
«angeblichen» Bürgermeister, eine Zunft, die keine ist («Schuhmachern - Meisen»), und
zwei Johans Werder im Natalrat 1473 — einer Zunftmeister, einer Ratsherr.

Run from the repo root:
    pytest agentic_historian/tests/test_kg_21_zh_rat.py
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from rdflib import Graph, URIRef

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from knowledge_hub.ontology.registry import CRM, OWL          # noqa: E402
from knowledge_hub.sources import zh_rat as Z                 # noqa: E402

_spec = importlib.util.spec_from_file_location("listen_fixture", Path(__file__).with_name("test_kg_20_listen.py"))
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)        # TEI und Register der QSG-Ratslisten (1473–1489)

SLC = "https://sdhss.org/ontology/social-life-core/"
ZH = "https://tei.dh.unibe.ch/id/zhrat/"

ROWS = [
    # Personen-Id, Familienname, Vorname, Geburt, Tod, Beruf, Eintritt, Rotte, Funktion, Zunft, Austritt, Seiten
    ("58001", "Waldmann", "Hans", "", "1489", "Ritter", "1473", "Nat.", "Zunftmeister", "Kämbel", "1482", "292-301."),
    ("58001", "Waldmann", "Hans", "", "1489", "Ritter", "1484", "Nat.", "Ratsherr", "Kämbel", "1484", "305"),
    ("58001", "Waldmann", "Hans", "", "1489", "Ritter", "1485", "Bapt.", "Ratsherr", "Kämbel", "1485", "306"),
    ("61001", "Werder", "Johans", "", "", "", "1473", "Nat.", "Zunftmeister", "Zimmerleuten", "1480", "292-299"),
    ("61002", "Werder", "Johans", "", "", "", "1470", "Nat.", "Ratsherr", "Constaffel", "1475", "289-296"),
    ("24204", "Keller", "Felix, der elter", "1420", "1488", "", "1463", "Bapt.", "Ratsherr", "Meisen", "1488", "270-304"),
    ("60301", "Will, von", "Johannes", "", "", "", "1455", "Nat.", "Zunftmeister", "Weggen", "1489", "230-310"),
    ("102", "Äberli", "Jacob", "", "1507", "", "1489", "Hörnerner  Rat", "Zugesetzter", "Pfister", "1489", "248"),
    ("301", "Abdorf", "Heinrich", "", "", "", "1291", "Sommerrat", "", "", "1291", "40"),
    ("5001", "Brun", "Rudolf", "", "1360", "", "1336", "Nat.", "Bürgermeister, angeblicher", "", "1336", "60"),
    ("24209", "Keller", "Hans", "", "", "Balthasar", "1529", "Nat.", "Ratsherr", "Meisen", "1546", "320"),
    ("11201", "Etzeln, ab", "Herman", "", "", "Meister", "1339", "Nat.", "Zunftmeister", "Saffran", "1339", "70"),
    ("7001", "Muster", "Peter", "", "", "", "1600", "Bapt.", "Zunftmeister", "Schuhmachern - Meisen", "1601", "400"),
]


def tsv(tmp_path, header=Z.HEADER, rows=ROWS) -> Path:
    p = tmp_path / "zh_rat.tsv"
    p.write_text("\n".join("\t".join(r) for r in [tuple(header), *rows]) + "\n", encoding="utf-8")
    return p


def seat(pid, rotte=None):
    return next(s for s in Z.read_tsv(_tsv) if s.pid == pid and (rotte is None or s.rotte == rotte))


@pytest.fixture(autouse=True)
def _table(tmp_path):
    global _tsv
    _tsv = tsv(tmp_path)


# ── Lesen ─────────────────────────────────────────────────────────────────

def test_die_kopfzeile_muss_stimmen(tmp_path):
    bad = tsv(tmp_path, header=[*Z.HEADER[:-1], "Seiten"])
    with pytest.raises(SystemExit, match="Kopfzeile"):
        Z.read_tsv(bad)


def test_namen_zusatz_und_umgestellter_familienname():
    assert seat("24204").label == "Felix Keller, der elter"
    assert seat("60301").label == "Johannes von Will"
    assert seat("58001").label == "Hans Waldmann"
    assert seat("11201").label == "Herman ab Etzeln"


def test_amtszeit_nach_weihnachtsstil_ueber_den_ganzen_einsitz():
    assert Z.term_days(seat("58001", "Nat.")) == ("1472-12-25", "1482-06-24")
    assert Z.term_days(seat("24204")) == ("1463-06-24", "1488-12-25")
    assert Z.term_days(seat("102")) == ("1489-04-01", "1489-06-24")
    assert Z.term_days(seat("301")) == (1291, 1291)          # Drittelsrat: Wechseltag unbekannt


# ── Graph ─────────────────────────────────────────────────────────────────

def export(tmp_path, qsg=True):
    tei = tmp_path / "B.xml"
    tei.write_text(L.TEI, encoding="utf-8")
    reg = tmp_path / "register.json"
    reg.write_text(__import__("json").dumps({"fetched": "2026-12-20", "persons": L.REGISTER}), encoding="utf-8")
    out = tmp_path / "zh_rat.nt"
    old = Z.Q.REGISTER
    Z.Q.REGISTER = reg
    try:
        rep = Z.export(_tsv, out, qsg_tei=str(tei) if qsg else None, validate=True, shacl=True)
    finally:
        Z.Q.REGISTER = old
    g = Graph()
    g.parse(out, format="nt")
    return rep, g


def memberships(g, pid):
    return list(g.subjects(URIRef(SLC + "P1"), URIRef(f"{ZH}person/p{pid}")))


def span(g, m):
    ts = URIRef(str(m) + "/time-span")
    return (str(next(g.objects(ts, CRM["P82a_begin_of_the_begin"]))),
            str(next(g.objects(ts, CRM["P82b_end_of_the_end"]))))


def group_label(g, m):
    grp = next(g.objects(m, URIRef(SLC + "P2")))
    return str(next(g.objects(grp, URIRef("http://www.w3.org/2000/01/rdf-schema#label"))))


def test_ein_einsitz_ist_eine_mitgliedschaft_im_rat_und_eine_in_der_zunft(tmp_path):
    rep, g = export(tmp_path)
    assert rep.validation["ok"], rep.validation
    zm = [m for m in memberships(g, "58001") if "zunftmeister" in str(m)]
    assert sorted((group_label(g, m), span(g, m)) for m in zm) == [
        ("Natalrat (Zürich)", ("1472-12-25", "1482-06-24")),
        ("Zunft Kämbel (Zürich)", ("1472-12-25", "1482-06-24"))]
    notes = " ".join(str(n) for m in zm for n in g.objects(m, CRM["P3_has_note"]))
    assert "Schnyder S. 292-301" in notes
    assert len(memberships(g, "58001")) == 6                # drei Einsitze, je Rat und Zunft


def test_handwerk_steht_fuer_die_zunft_und_eine_unklare_zunft_bleibt_weg(tmp_path):
    rep, g = export(tmp_path)
    (m_rat, m_zunft) = sorted(memberships(g, "102"), key=lambda m: group_label(g, m))
    assert {group_label(g, m_rat), group_label(g, m_zunft)} == {"Hörnener Rat (Zürich, 1489)", "Zunft Weggen (Zürich)"}
    assert "Zunft in der Tabelle: Pfister" in " ".join(str(n) for n in g.objects(m_zunft, CRM["P3_has_note"]))
    assert [group_label(g, m) for m in memberships(g, "7001")] == ["Baptistalrat (Zürich)"]
    assert rep.withheld == {"Zunft unklar: Schuhmachern - Meisen": 1, "Beruf ist ein Vorname: Balthasar": 1}


def test_angeblicher_buergermeister_und_drittelsrat(tmp_path):
    _, g = export(tmp_path)
    (m,) = memberships(g, "5001")
    assert next(g.objects(next(g.objects(m, URIRef(SLC + "P3"))), URIRef("http://www.w3.org/2000/01/rdf-schema#label"))).toPython() == "Bürgermeister"
    assert "angeblicher Bürgermeister" in " ".join(str(n) for n in g.objects(m, CRM["P3_has_note"]))
    (m,) = memberships(g, "301")
    assert group_label(g, m) == "Sommerrat (Zürich)" and span(g, m) == ("1291-01-01", "1291-12-31")


# ── Brücke zu den QSG-Ratslisten ─────────────────────────────────────────

def test_bruecke_setzt_das_same_as_des_qsg_registers(tmp_path):
    rep, g = export(tmp_path)
    same = {str(o) for o in g.objects(URIRef(f"{ZH}person/p58001"), OWL["sameAs"])}
    assert same == {"https://thodel.github.io/qsg_print_pages/g/#pW", L.HLS_WALDMANN,
                    "https://www.wikidata.org/entity/Q124408", "https://d-nb.info/gnd/118855344"}
    assert rep.counts["qsg_personen verbunden"] >= 2


def test_bei_zwei_werdern_entscheidet_die_funktion_nicht_der_name(tmp_path):
    """Die Liste 1473 kennt einen Johans Werder als Rat und einen als Zunftmeister der
    Zimmerleute; das Register kennt nur den Zunftmeister (pWe). Schnyders Zunftmeister
    (61001) wird verbunden, sein Ratsherr (61002) nicht. Den Rat Werder der Liste (ohne
    Zunft) trifft nur Schnyders Ratsherr: erst die gleiche Funktion, dann die verwandte."""
    rep, g = export(tmp_path)
    assert "qsg_eintrag: mehrere Kandidaten" not in rep.counts
    assert {str(o) for o in g.objects(URIRef(f"{ZH}person/p61001"), OWL["sameAs"])} == {
        "https://thodel.github.io/qsg_print_pages/g/#pWe"}
    assert not list(g.objects(URIRef(f"{ZH}person/p61002"), OWL["sameAs"]))


def test_ohne_qsg_tei_keine_bruecke(tmp_path):
    rep, g = export(tmp_path, qsg=False)
    assert not list(g.subject_objects(OWL["sameAs"]))
    assert not any(k.startswith("qsg_") for k in rep.counts)
