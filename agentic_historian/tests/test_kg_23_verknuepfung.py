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
