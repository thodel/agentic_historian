"""Königsfelden ↔ SSRQ register: one register, linked by id, guarded by name.

The KF edition's ``per``/``org`` ids are ids of the register the SSRQ uses
(measured 20.12.2026: 5 088 of 5 260 person ids stand in the SSRQ register,
``per000089`` is Rudolf von Habsburg-Österreich with family ``org000088`` in
both). ``crosswalks/kf_ssrq.py`` decides per id whether the two records are
the same; ``kf.py`` turns the linked ones into ``owl:sameAs`` on the register
URI that ``ssrq.py`` gives the same record.

Offline. Run from the repo root:
    pytest agentic_historian/tests/test_kf_ssrq_register.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from rdflib import Graph, OWL, URIRef

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from knowledge_hub.crosswalks import kf_ssrq as m          # noqa: E402
from knowledge_hub.bestandsgraph import SDH_SLC             # noqa: E402
from knowledge_hub.sources import kf                       # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_kg_8_kf_export import _db                        # noqa: E402

R = m.Record
REG = "http://ssrq-sds-fds.ch/Register/#"


# ── the verdict ─────────────────────────────────────────────────────────────

def test_gleicher_name_ist_dieselbe_person():
    a = R("per000325", ["Rüdiger Manesse"], "Rüdiger", "Manesse", None, (1383, 1383))
    b = R("per000325", ["Ruͤdger", "Rüdiger", "Rüdiger Manesse"], death=(1383, 1383),
          pairs=[("Ruͤdger", ""), ("Rüdiger", "")])
    assert m.person_verdict(a, b) == "same"


def test_das_register_hat_nur_den_vornamen_die_familie_traegt_den_rest():
    """«Konrad» im Register, «Konrad Reig» in KF: dieselbe Familie, dieselbe Person."""
    a = R("per010932", ["Konrad Reig"], "Konrad", "Reig", families={"org000300"})
    b = R("per010932", ["Konrad"], pairs=[("Konrad", "")], families={"org000300"})
    assert m.person_verdict(a, b) == "variant"
    b_fremd = R("per010932", ["Konrad"], pairs=[("Konrad", "")], families={"org000999"})
    assert m.person_verdict(a, b_fremd) == "different"


def test_eine_andere_schreibung_des_namens_ist_eine_variante():
    a = R("per025833", ["Ulrich Illenbrecht"], "Ulrich", "Illenbrecht")
    b = R("per025833", ["Ulrich Yllenbrecht"], pairs=[("Ulrich", "Yllenbrecht")])
    assert m.person_verdict(a, b) == "variant"


def test_ein_anderer_vorname_ist_eine_andere_person():
    a = R("per1", ["Anna Meier"], "Anna", "Meier", families={"org000050"})
    b = R("per1", ["Klaus Meier"], pairs=[("Klaus", "Meier")], families={"org000050"})
    assert m.person_verdict(a, b) == "different"


def test_vor_einem_datum_liegt_in_der_spanne_des_registers():
    """KF «vor 07.04.1363» ist 1363; das Register schreibt 1313–1363."""
    a = R("per000218", ["Hartmann von Windegg"], "Hartmann", "Windegg", None, (1363, 1363),
          families={"org000034"})
    b = R("per000218", ["Hartman", "Hartmann"], death=(1313, 1363),
          pairs=[("Hartman", ""), ("Hartmann", "")], families={"org000034"})
    assert m.person_verdict(a, b) == "variant"


def test_ein_todesjahr_ausserhalb_der_spanne_trennt_die_personen():
    a = R("per1", ["Rudolf Stein"], "Rudolf", "Stein", None, (1314, 1314), families={"org1"})
    b = R("per1", ["Rudolf"], death=(1350, 1360), pairs=[("Rudolf", "")], families={"org1"})
    assert m.person_verdict(a, b) == "dates_conflict"
    # zwei Jahre Spiel, nicht mehr
    b_nah = R("per1", ["Rudolf"], death=(1316, 1320), pairs=[("Rudolf", "")], families={"org1"})
    assert m.person_verdict(a, b_nah) == "variant"


def test_ohne_registereintrag_oder_ohne_namen_nichts():
    a = R("per029465", ["P. de Suess"], "P.", "Suess")
    assert m.person_verdict(a, None) == "missing"
    assert m.person_verdict(a, R("per029465", [])) == "no_name"


@pytest.mark.parametrize("kf_name,reg_name,want", [
    ("Montfort", "Montfort", "same"),
    ("von Hallwyl", "Hallwil", "variant"),
    ("Herdi", "Härdi", "variant"),
    ("Montfort", "Werdenberg", "different"),
])
def test_familien(kf_name, reg_name, want):
    assert m.family_verdict(R("org1", [kf_name]), R("org1", [reg_name])) == want


# ── the crosswalk file ──────────────────────────────────────────────────────

def test_nur_gleiche_und_varianten_werden_verknuepft():
    kp = {"per1": R("per1", ["Anna Meier"], "Anna", "Meier", families={"org1"}),
          "per2": R("per2", ["Anna Meier"], "Anna", "Meier"),
          "per3": R("per3", ["Hans Suter"], "Hans", "Suter")}
    rp = {"per1": R("per1", ["Anna"], pairs=[("Anna", "")], families={"org1"}),
          "per2": R("per2", ["Klaus Meier"], pairs=[("Klaus", "Meier")])}
    doc = m.build(kp, {}, rp, {})
    assert set(doc["persons"]) == {"per1"}
    assert doc["not_linked"]["per2"]["verdict"] == "different"
    assert "per3" not in doc["not_linked"]          # missing: nicht einmal eine Zeile
    assert doc["_meta"]["counts"]["persons"] == {"different": 1, "missing": 1, "variant": 1}


def test_load_map_liest_nur_verknuepfte(tmp_path):
    p = tmp_path / "map.json"
    p.write_text(json.dumps({"persons": {"per1": {"verdict": "same"}, "per2": {"verdict": "different"}},
                             "families": {"org1": {"verdict": "variant"}}}), encoding="utf-8")
    assert m.load_map(p) == {"persons": {"per1"}, "families": {"org1"}}
    assert m.load_map(None) == {"persons": set(), "families": set()}


def test_die_abgelegte_datei_haelt_ihre_eigenen_regeln():
    doc = json.loads(kf.SSRQ_MAP.read_text(encoding="utf-8"))
    for kind, pat in (("persons", r"^per\d{6}$"), ("families", r"^org\d{6}$")):
        assert doc[kind], kind
        for k, r in doc[kind].items():
            assert re.match(pat, k), k
            assert r["verdict"] in m.LINKED, (k, r)
    for k, r in doc["not_linked"].items():
        assert r["verdict"] not in m.LINKED, (k, r)
    counts = doc["_meta"]["counts"]
    assert len(doc["persons"]) == counts["persons"].get("same", 0) + counts["persons"].get("variant", 0)
    assert "built" in doc["_meta"] and "register" in doc["_meta"]


# ── the export ──────────────────────────────────────────────────────────────

def _with_orgs(d):
    d["orgs"] += [{"id": "org000151", "name": "Landenberg", "desc_de": "Familie", "desc_fr": None},
                  {"id": "org000056", "name": "Hohenlandenberg", "desc_de": "Familie", "desc_fr": None}]


def _export(tmp_path, ssrq_map):
    db = _db(tmp_path / "db", _with_orgs)
    out = tmp_path / "kf.nt"
    rep = kf.export(db, out, validate=True, ssrq_map=ssrq_map)
    return rep, Graph().parse(str(out), format="nt")


def _node(kind, key):
    return URIRef(f"https://tei.dh.unibe.ch/id/kf/{kind}/{key}")


def test_verknuepfte_ids_bekommen_die_register_uri(tmp_path):
    cw = tmp_path / "cw.json"
    cw.write_text(json.dumps({"persons": {"per005779": {"verdict": "same"},
                                          "per008304": {"verdict": "different"}},
                              "families": {"org000151": {"verdict": "variant"}}}), encoding="utf-8")
    rep, g = _export(tmp_path, cw)
    assert rep.validation.get("ok")
    assert (_node("person", "per005779"), OWL.sameAs, URIRef(REG + "per005779")) in g
    assert (_node("group", "org000151"), OWL.sameAs, URIRef(REG + "org000151")) in g
    # «different» wird nichts, und was nicht in der Datei steht, auch nicht
    assert not [o for o in g.objects(_node("person", "per008304"), OWL.sameAs) if str(o).startswith(REG)]
    assert not [o for o in g.objects(_node("person", "per016072"), OWL.sameAs) if str(o).startswith(REG)]
    assert rep.counts["persons_ssrq_same_as"] == 1 and rep.counts["groups_ssrq_same_as"] == 1


def test_ohne_datei_keine_register_uri(tmp_path):
    rep, g = _export(tmp_path, None)
    assert not [o for o in g.objects(None, OWL.sameAs) if str(o).startswith(REG)]
    assert rep.counts["persons_ssrq_same_as"] == 0


def test_mehrere_familien_ergeben_je_eine_mitgliedschaft(tmp_path):
    """«org000151 org000056» war eine einzige, unbekannte Id — die Person verlor beide."""
    rep, g = _export(tmp_path, None)
    groups = {str(o) for c in g.subjects(SDH_SLC["P1"], _node("person", "per005779"))
              for o in g.objects(c, SDH_SLC["P2"])}
    assert groups == {str(_node("group", "org000151")), str(_node("group", "org000056"))}
    assert not rep.withheld.get("missing_families")
