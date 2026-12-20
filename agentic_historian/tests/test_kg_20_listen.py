"""Listen als Eingang: die Zürcher Ratslisten (QSG NF II/2, Nr. 1) — gegen ein kleines TEI-Stück.

Die Fixture nimmt Zeilenformen der echten Liste (gemessen 20.12.2026): Räte und
Zunftmeister verschränkt, zwei Spalten in einer Zeile, «alt / burgermeister» über
zwei Zeilen, ein Halbjahr mit nummerierten Räten (1485 Baptistales), den hörnenen
Rat nach Zünften mit einer ‹…›-Zeile, und 1473 zwei «Johans Werder» im selben
Halbjahr — einer Rat, einer Zunftmeister der Zimmerleute.

Run from the repo root:
    pytest agentic_historian/tests/test_kg_20_listen.py
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from rdflib import Graph, URIRef

PKG = Path(__file__).resolve().parents[1]
if str(PKG) not in sys.path:
    sys.path.insert(0, str(PKG))

from knowledge_hub import bestandsgraph as bg                 # noqa: E402
from knowledge_hub.ontology.registry import CRM, OWL          # noqa: E402
from knowledge_hub.sources import qsg_ratslisten as Q         # noqa: E402

SLC = "https://sdhss.org/ontology/social-life-core/"
HLS_WALDMANN = "https://hls-dhs-dss.ch/de/articles/018054/"

TEI = """<TEI><text><body><div type="list" n="1">
<div type="text"><p><pb n="292"/>1473 Natales:<lb/>Jacob Swartzmurur, der elter, burgermeister<ref type="note" target="#B-n1">1</ref>
<lb/>Consules:<lb/>Herr Johans Swend, ritter<lb/>Johans Werder<lb/>Scabini:<lb/>*2. Johans Grebel
<lb/><pb n="293"/>8. Johans Werder<lb/>11. Johans Waldman<ref type="note" target="#B-n25">25</ref>
<lb/>St.-A. Zürich, B VI Nr. 228, fol. 336r.
<lb/><pb n="305"/>1484 Natales:<lb/>Herr Heinrich Röist, burgermeister
<lb/>Herr Jo. Waldman, ritter, alt 1. Thoman Swartzmurur<lb/>burgermeister 11. Felix Keller der jünger
<lb/><pb n="306"/>1485 Baptistales:<lb/>Herr Heinrich Röist, burgermeister<lb/>1. Her Johans Waldman,<lb/>alt burgermeister
<lb/>2. Her Heinrich Äscher<lb/>1. Thoman Schöib<lb/>11. Ulrich Widmer<lb/>Ib. fol. 363r.
<lb/><pb n="312"/>1489. April—Mai: Liste des hörnenen Rats:<lb/>Kämbel.<lb/>Die vier des kleynen raͧts:<lb/>Goman
<lb/>Meister Niclas Metzger us dem<lb/>grosen rät<lb/>Ūlrich Widerker
<lb/>&lt;Herr hobtman&gt;<lb/>Die vier zůgesetzten:<lb/>Hans Studer</p></div>
<div type="apparatus"><note type="apparatus" place="bottom" n="a" xml:id="B-n25">Später zwischen die Zeilen geflickt.</note></div>
<div type="commentary"><note type="commentary" place="bottom" n="1" xml:id="B-n1">1439—1475 Bürgermeister meist des Natalhalbjahrs.</note></div>
<div type="names"><list type="person"><item><persName key="pW" ref="x">Waldmann, Hans</persName></item></list></div>
</div></body></text></TEI>"""


def reg(key, label, head, pages, links=()):
    return {"key": key, "label": label, "cert": "medium" if links else "", "heads": [head],
            "pages": pages, "links": list(links)}


REGISTER = [
    reg("pW", "Waldmann, Hans", "Waldmann, Hans, Bürgermeister", [293],
        [HLS_WALDMANN, "https://www.wikidata.org/entity/Q124408", "https://d-nb.info/gnd/118855344",
         "https://thodel.github.io/ssrq_print_pages/r/eintrag.html#person061306"]),
    reg("pSJ", "Schwarzmurer, Jak", "Jakob, Bürgermeister, Zürich", [292]),
    reg("pST", "Schwarzmurer, Thomas", "Thomas, Zunftmeister der Saffran, Zürich", [305]),
    reg("pWe", "Werder, Hans", "Werder, Hans, Zunftmeister der Zimmerleute, Zürich", [293]),
    reg("pG", "Grebel, Johannes", "Johannes, Zunftmeister der Meise, Zürich", [292]),
    reg("pK", "Keller, Felix", "Felix, d. ä., des Rats, Zürich", [300]),
    reg("pR", "Röist, Heinrich", "Röist, Heinrich, Bürgermeister", [305]),
    reg("pM", "Metzger, Niclaus", "Metzger, Niclaus, im hörnenen Rat, Zürich", [312]),
]


def parsed():
    lines, notes = Q.read_tei(TEI)
    rows, dropped = Q.parse(lines)
    return rows, dropped, notes


def by_name(rows, name, term=None):
    return [r for r in rows if r.name == name and (term is None or r.term == term)]


# ── Lesen ─────────────────────────────────────────────────────────────────

def test_die_liste_wird_zeile_fuer_zeile_zu_eintraegen():
    rows, dropped, _ = parsed()
    assert len(rows) == 19
    assert Counter(r.role for r in rows) == {"buergermeister": 3, "rat": 5, "zunftmeister": 7,
                                             "kleiner_rat": 3, "zugesetzt": 1}
    assert {r.term for r in rows} == {"1473 natales", "1484 natales", "1485 baptistales", "1489 hoernen"}
    # ‹Herr hobtman› ist gestrichen, «grosen rät» der Rest des Zusatzes davor
    assert dropped == {"hörnener Rat: ‹…› gestrichen/nachgetragen": 1, "hörnener Rat: Kommentar": 1}


def test_die_nummer_nicht_die_stelle_macht_den_zunftmeister():
    rows, _, _ = parsed()
    grebel, = by_name(rows, "Johans Grebel")
    assert (grebel.role, grebel.guild, grebel.new, grebel.page) == ("zunftmeister", "Meise", True, 292)
    waldmann, = by_name(rows, "Johans Waldman", "1473 natales")
    assert (waldmann.role, waldmann.guild, waldmann.page) == ("zunftmeister", "Kämbel", 293)
    # zwei Spalten in einer Zeile: links der Rat, rechts der Zunftmeister
    thoman, = by_name(rows, "Thoman Swartzmurur")
    assert (thoman.role, thoman.guild) == ("zunftmeister", "Saffran")


def test_alt_burgermeister_auf_der_naechsten_zeile_gehoert_zum_rat_davor():
    rows, _, _ = parsed()
    jo, = by_name(rows, "Jo. Waldman")
    assert (jo.role, jo.ritter, jo.marker) == ("rat", True, "alt-burgermeister")
    assert not [r for r in rows if r.term == "1484 natales" and r.role == "buergermeister" and "Waldman" in r.name]


def test_nummerierte_raete_wechseln_bei_der_zweiten_eins_zu_den_zunftmeistern():
    rows, _, _ = parsed()
    aescher, = by_name(rows, "Heinrich Äscher")
    assert (aescher.role, aescher.marker) == ("rat", "rang-2")
    johans, = by_name(rows, "Johans Waldman", "1485 baptistales")
    assert johans.marker == "rang-1 alt-burgermeister"
    schoeib, = by_name(rows, "Thoman Schöib")
    assert (schoeib.role, schoeib.guild) == ("zunftmeister", "Saffran")


def test_hoernener_rat_nach_zuenften():
    rows, _, _ = parsed()
    goman, = by_name(rows, "Goman")
    studer, = by_name(rows, "Hans Studer")
    assert (goman.role, goman.guild) == ("kleiner_rat", "Kämbel")
    assert (studer.role, studer.guild) == ("zugesetzt", "Kämbel")
    metzger, = by_name(rows, "Meister Niclas Metzger")           # «us dem grosen rät» ist ein Merkmal
    assert (metzger.role, metzger.marker) == ("kleiner_rat", "aus-dem-grossen-rat")
    assert by_name(rows, "Ūlrich Widerker")                       # Ū ist ein Grossbuchstabe


HOERNEN_312 = [  # S. 312–314, Zeilen wie im Druck; zweispaltig: Constaffel neben Saffran
    "1489. April—Mai: Liste des hörnenen Rats:", "Constaͧfel.", "Herr Röist",
    "Safrat.", "Die vier des kleynen raͧts:", "Simon Funck",
    "Vier des kleynen raͧts:", "Marx Röist",
    "Die vier zůgesetzten:", "Jacob Thy",
    "Die vier zůgesetzten:", "Hans Tūger",
    "Pfister.", "Die vier zůgesetzten:", "Wēber", "Wätlich",
    "Metzger.", "Us dem grosen rāt zūgesetzt:", "Ruͤdy Jäckli",
    "Des kleinen raͧts:", "Bernhart Esslinger", "Die zůgesetzten:", "Hans Blaß",
    "Schůmacher", "Die vier des kleinen raͧts:", "Cůnrat Bachofen",
    "Schnyder.", "Die vier des kleynen raͧts:", "Jos Ackly",
    "Grempler.", "Des kleynen raͧts:", "Cünrat Vogel",
]


def test_hoernener_rat_zweispaltig_und_zuenfte_unter_handwerksnamen():
    """Gegenprobe mit Schnyders Register (Staatsarchiv Zürich, 20.12.2026): Röist und
    Thy sitzen für die Constaffel, nicht für Saffran; die Metzger gehören zum Widder,
    die Grempler zum Kämbel. «Wēber» bei den Pfistern ist ein Name, keine Zunft, und
    keine Überschrift wird zur Person."""
    rows, _ = Q.parse([(312, t, []) for t in HOERNEN_312])
    got = {r.name: (r.guild, r.role) for r in rows}
    assert got == {
        "Röist": ("Constaffel", "constaffel"),        # «Herr» ist ein Merkmal
        "Simon Funck": ("Saffran", "kleiner_rat"),
        "Marx Röist": ("Constaffel", "kleiner_rat"),
        "Jacob Thy": ("Constaffel", "zugesetzt"),
        "Hans Tūger": ("Saffran", "zugesetzt"),
        "Wēber": ("Weggen", "zugesetzt"), "Wätlich": ("Weggen", "zugesetzt"),
        "Ruͤdy Jäckli": ("Widder", "zugesetzt"),
        "Bernhart Esslinger": ("Widder", "kleiner_rat"),
        "Hans Blaß": ("Widder", "zugesetzt"),
        "Cůnrat Bachofen": ("Schuhmacher", "kleiner_rat"),
        "Jos Ackly": ("Schneider", "kleiner_rat"),
        "Cünrat Vogel": ("Kämbel", "kleiner_rat"),
    }


def test_amtszeit_nach_weihnachtsstil_und_der_hoernene_rat():
    rows, _, _ = parsed()
    nat, = by_name(rows, "Johans Waldman", "1473 natales")
    bap, = by_name(rows, "Johans Waldman", "1485 baptistales")
    goman, = by_name(rows, "Goman")
    assert Q.term_days(nat) == ("1472-12-25", "1473-06-24")
    assert Q.term_days(bap) == ("1485-06-24", "1485-12-25")
    assert Q.term_days(goman) == ("1489-04-01", "1489-06-24")


# ── Verknüpfen ────────────────────────────────────────────────────────────

def linked():
    rows, _, notes = parsed()
    links, probe = Q.link(rows, REGISTER)
    return rows, links, probe, notes


def test_namen_kommen_ueber_vorname_und_familienname_auf_registerpersonen():
    rows, links, _, _ = linked()
    got = {(r.name, r.term): lk.key for r, lk in zip(rows, links)}
    assert got[("Jacob Swartzmurur, der elter", "1473 natales")] == "pSJ"   # Swartz-/Schwarz-, Jacob/Jak
    assert got[("Thoman Swartzmurur", "1484 natales")] == "pST"             # nicht der Jakob
    assert got[("Jo. Waldman", "1484 natales")] == "pW"
    assert got[("Johans Grebel", "1473 natales")] == "pG"                   # Johans/Johannes
    assert got[("Meister Niclas Metzger", "1489 hoernen")] == "pM"         # «Meister» ist kein Vorname


def test_der_juengere_ist_nicht_der_registereintrag_des_aelteren():
    rows, links, _, _ = linked()
    lk = links[rows.index(by_name(rows, "Felix Keller der jünger")[0])]
    assert (lk.status, lk.key) == ("kein Kandidat", None)


def test_ein_sitz_je_halbjahr_die_zunft_im_registerkopf_entscheidet():
    rows, links, _, _ = linked()
    werder = [(r.role, lk) for r, lk in zip(rows, links) if r.name == "Johans Werder"]
    status = {role: (lk.status, lk.key) for role, lk in werder}
    assert status == {"zunftmeister": ("verknüpft", "pWe"), "rat": ("zwei Sitze im selben Halbjahr", None)}
    assert dict(werder)["zunftmeister"].evidence.endswith("Zunft im Registerkopf")


def test_ohne_vornamen_wird_nicht_verknuepft():
    rows, links, _, _ = linked()
    lk = links[rows.index(by_name(rows, "Goman")[0])]
    assert lk.key is None


def test_probe_zunft_der_liste_gegen_zunft_im_registerkopf():
    _, _, probe, _ = linked()
    assert probe == {"stimmt": 3}           # Grebel/Meise, Werder/Zimmerleute, Schwarzmurer Thomas/Saffran


# ── Graph ─────────────────────────────────────────────────────────────────

def export(tmp_path):
    tei = tmp_path / "B.xml"
    tei.write_text(TEI, encoding="utf-8")
    snap = tmp_path / "register.json"
    snap.write_text(json.dumps({"fetched": "2026-12-20", "persons": REGISTER}), encoding="utf-8")
    out = tmp_path / "liste.nt"
    rep = Q.export(str(tei), out, register_path=snap, validate=True, shacl=True)
    g = Graph()
    g.parse(out, format="nt")
    return rep, g


def memberships_of(g, person):
    return set(g.subjects(URIRef(SLC + "P1"), person))


def test_jede_amtszeit_eine_mitgliedschaft_mit_zeit_und_beleg(tmp_path):
    rep, g = export(tmp_path)
    assert rep.validation.get("ok"), rep.validation
    waldmann, = g.subjects(OWL["sameAs"], URIRef(HLS_WALDMANN))
    ms = memberships_of(g, waldmann)
    # 1473 Zunftmeister: Natalrat + Zunft zum Kämbel; 1484 und 1485 Ratsherr ohne Zunft
    assert len(ms) == 4
    spans = sorted((str(next(g.objects(URIRef(str(m) + "/time-span"), CRM["P82a_begin_of_the_begin"]))),
                    str(next(g.objects(URIRef(str(m) + "/time-span"), CRM["P82b_end_of_the_end"]))))
                   for m in ms)
    # Weihnachtsstil: Natalrat «1473» ab Weihnachten 1472; Baptistalrat ab Johannis
    assert spans == [("1472-12-25", "1473-06-24"), ("1472-12-25", "1473-06-24"),
                     ("1483-12-25", "1484-06-24"), ("1485-06-24", "1485-12-25")]
    notes = " ".join(str(n) for m in ms for n in g.objects(m, CRM["P3_has_note"]))
    assert "«Johans Waldman», 1473 Natalhalbjahr, S. 293" in notes
    assert "Textkritik: Später zwischen die Zeilen geflickt." in notes                # die Anmerkung der Edition reist mit


def test_verknuepfte_personen_tragen_die_links_des_registers_nur_hls_wikidata_gnd(tmp_path):
    """Dazu die Adresse des Registereintrags selbst: über sie finden andere Bestände
    (Schnyders Ratseinsitze, ``zh_rat``) dieselbe Person auch ohne HLS-Artikel."""
    _, g = export(tmp_path)
    waldmann, = g.subjects(OWL["sameAs"], URIRef(HLS_WALDMANN))
    same = {str(o) for o in g.objects(waldmann, OWL["sameAs"])}
    assert same == {HLS_WALDMANN, "https://www.wikidata.org/entity/Q124408", "https://d-nb.info/gnd/118855344",
                    "https://thodel.github.io/qsg_print_pages/g/#pW"}


def test_personen_nur_aus_der_liste_bekommen_kein_same_as_und_werder_wird_geteilt(tmp_path):
    rep, g = export(tmp_path)
    swend = URIRef(str(bg.AH["qsg/person/liste-nf2-2-b-hans-schwend"]))
    assert (swend, None, None) in g
    assert not list(g.objects(swend, OWL["sameAs"]))
    # der Rat Werder (kein Link, zwei Sitze) ist eine Person der Liste, nicht der Zunftmeister
    assert (URIRef(str(bg.AH["qsg/person/liste-nf2-2-b-hans-werder"])), None, None) in g
    assert rep.counts["persons_linked"] == 7       # pSJ pST pWe pG pW pR pM
    assert rep.withheld["link: zwei Sitze im selben Halbjahr"] == 1


def test_membership_ohne_schluessel_behaelt_die_alte_uri():
    b = bg.Build(bg.Dataset("t", "T", "1"))
    p, grp = b.person("a", "A"), b.group("g", "G")
    assert str(b.membership(p, grp, "Rat")).endswith("/t/membership/rat/a--g")
    assert str(b.membership(p, grp, "Rat", key="1473 Natales")).endswith("/t/membership/rat/a--g/1473-natales")


def test_timespan_nimmt_jahre_und_tage():
    b = bg.Build(bg.Dataset("t", "T", "1"))
    p = b.person("a", "A")
    year = b.timespan(p, 1473, None)
    assert {str(o) for o in b.g.objects(year, None) if str(o)[:1].isdigit()} == {"1473-01-01", "1473-12-31"}
    q = b.person("b", "B")
    day = b.timespan(q, "1472-12-25", "1473-06-24")
    assert {str(o) for o in b.g.objects(day, None) if str(o)[:1].isdigit()} == {"1472-12-25", "1473-06-24"}
