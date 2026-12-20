"""kf_ssrq.py — Königsfelden persons and families → the SSRQ register, by id.

    python -m knowledge_hub.crosswalks.kf_ssrq \\
        --kf-db kf.db --register ssrq__fuseki_042810.ttl \\
        --out knowledge_hub/crosswalks/kf_ssrq_register.json

**One register, two exports.** The Königsfelden edition does not keep a person
register of its own: its ``perNNNNNN`` and ``orgNNNNNN`` are ids of the person
and family register of the Rechtsquellenstiftung, the one the SSRQ editions
use. Measured 20.12.2026 against the Bestandsgraph: of 5 260 KF persons,
5 088 ids stand in the SSRQ register, 4 931 of them under the same name —
``per000089`` is Rudolf von Habsburg-Österreich in both, with the same family
``org000088``; ``per000325`` is Rüdiger Manesse in both, family
``org000141``. Until now the graph did not know this, and KF persons reached
another holding only through the 116 HLS links of ``kf_hls`` (#830).

The two files are snapshots of different dates (kf.db 30.09.2026, the SSRQ
dump 28.04.2026), so an id is not taken on trust. Per KF record:

* ``same`` — the KF name, folded, equals one of the register's names;
* ``variant`` — the forename agrees (by variant: Hans = Johannes …, or a
  spelling of it: Niclaͤs/Niklaus) **and** either both name the same family
  (``org_ref`` = the register's ``org_id`` — again one register) or the
  surname is a spelling of the other (``Illenbrecht``/``Yllenbrecht``). The
  register keeps most surnames only in the family, so the family id is what
  carries «Konrad» to «Konrad Reig». For families: the name, or a spelling;
* ``dates_conflict`` — a birth or death year of one side lies more than two
  years outside the other's span (the register writes «vor 07.04.1363» as
  1313–1363): nothing;
* ``different`` — the names do not agree: nothing;
* ``no_name`` — the register record has no name to compare: nothing;
* ``missing`` — the id is not in the register (newer than the dump): nothing.

``same`` and ``variant`` become ``owl:sameAs`` on the register URI
(``http://ssrq-sds-fds.ch/Register/#per000089``), the URI ``ssrq.py`` gives
the same record, so the two nodes meet without any name matching in the graph.
No name-only matching happens anywhere: the id is the evidence, the name only
guards against two records that share an id by accident.

Offline: reads the two files, no network. ``kf.py`` reads only the JSON.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from knowledge_hub.crosswalks.kf_hls import PARTICLES, first_year, fkeys, tokens

REGISTER = "http://ssrq-sds-fds.ch/Register/#"
#: Two spellings of one surname, as the register and the edition write them.
SPELLING = 0.75
#: Years further apart than this are two people, whatever the names say.
YEAR_TOLERANCE = 2
LINKED = ("same", "variant")


@dataclass
class Record:
    """One person or family, as one export writes it."""

    id: str
    names: list[str]
    forename: str = ""
    surname: str = ""
    #: (earliest, latest) year; KF gives a point, the register often a span
    #: («vor 07.04.1363» is 1313–1363 there).
    birth: tuple[int | None, int | None] | None = None
    death: tuple[int | None, int | None] | None = None
    #: (forename, surname) as the register writes each of its names; the
    #: register keeps the surname mostly in the family, not in the name.
    pairs: list[tuple[str, str]] = field(default_factory=list)
    #: Family ids (``orgNNNNNN``) — the same register on both sides.
    families: set[str] = field(default_factory=set)


def _surnames(text: str) -> set[str]:
    return {t for t in tokens(text) if t not in PARTICLES and len(t) > 1}


def _spelled_alike(a: set[str], b: set[str]) -> bool:
    if a & b:
        return True
    return any(difflib.SequenceMatcher(None, x, y).ratio() >= SPELLING for x in a for y in b)


def _years_conflict(a: Record, b: Record) -> bool:
    """True when a year of one side lies outside the other's span, with tolerance."""
    for x, y in ((a.birth, b.birth), (a.death, b.death)):
        if not x or not y:
            continue
        lo = min(v for v in (x[0], x[1]) if v is not None) if any(v is not None for v in x) else None
        hi = max(v for v in (x[0], x[1]) if v is not None) if any(v is not None for v in x) else None
        ylo, yhi = y
        if lo is None or (ylo is None and yhi is None):
            continue
        if yhi is not None and lo > yhi + YEAR_TOLERANCE:
            return True
        if ylo is not None and hi < ylo - YEAR_TOLERANCE:
            return True
    return False


def _forename_agrees(mine: str, theirs: str) -> bool:
    a, b = fkeys(mine)[:1], fkeys(theirs)[:1]
    if not a or not b:
        return False
    return a == b or difflib.SequenceMatcher(None, a[0], b[0]).ratio() >= SPELLING


def person_verdict(kf: Record, reg: Record | None) -> str:
    if reg is None:
        return "missing"
    if not reg.names:
        return "no_name"
    if _years_conflict(kf, reg):
        return "dates_conflict"
    mine = {" ".join(tokens(n)) for n in kf.names if tokens(n)}
    theirs = {" ".join(tokens(n)) for n in reg.names if tokens(n)}
    if mine & theirs:
        return "same"
    mine_sn = _surnames(kf.surname)
    for fn, sn in reg.pairs:
        if not _forename_agrees(kf.forename, fn):
            continue
        if kf.families & reg.families:
            return "variant"
        theirs_sn = _surnames(sn)
        if mine_sn and theirs_sn and _spelled_alike(mine_sn, theirs_sn):
            return "variant"
    return "different"


def family_verdict(kf: Record, reg: Record | None) -> str:
    if reg is None:
        return "missing"
    if not reg.names:
        return "no_name"
    mine = {" ".join(tokens(n)) for n in kf.names if tokens(n)}
    theirs = {" ".join(tokens(n)) for n in reg.names if tokens(n)}
    if mine & theirs:
        return "same"
    a = set().union(*(_surnames(n) for n in kf.names)) if kf.names else set()
    b = set().union(*(_surnames(n) for n in reg.names))
    return "variant" if a and b and _spelled_alike(a, b) else "different"


# ── reading the two exports ─────────────────────────────────────────────────

def load_kf(db: Path) -> tuple[dict[str, Record], dict[str, Record]]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    persons = {}
    def point(raw) -> tuple[int, int] | None:
        y = first_year(raw)
        return (y, y) if y is not None else None

    for r in con.execute("SELECT id, forename, surname, main_name, birth, death, org_ref FROM persons"):
        fn, sn = (r["forename"] or "").strip(), (r["surname"] or "").strip()
        names = [x for x in ((r["main_name"] or "").strip(), f"{fn} {sn}".strip()) if x]
        fam = set((r["org_ref"] or "").split())     # «org005387 org000000»: several families
        persons[r["id"]] = Record(r["id"], list(dict.fromkeys(names)), fn, sn,
                                  point(r["birth"]), point(r["death"]), families=fam)
    families = {r["id"]: Record(r["id"], [(r["name"] or "").strip()] if (r["name"] or "").strip() else [])
                for r in con.execute("SELECT id, name FROM orgs")}
    return persons, families


def load_register(path: Path) -> tuple[dict[str, Record], dict[str, Record]]:
    from rdflib import RDF, RDFS, Graph
    from knowledge_hub.sources.ssrq import _Reg

    g = Graph()
    g.parse(str(path), format="turtle")
    R = _Reg(g)

    def pairs(s) -> list[tuple[str, str]]:
        return [(R.text(n, "forename"), R.text(n, "surname")) for n in R.many(s, "name")]

    def names(s) -> list[str]:
        out = [" ".join(x for x in p if x).strip() for p in pairs(s)]
        label = next(g.objects(s, RDFS.label), None)
        if label is not None:
            out.append(str(label).strip())
        return list(dict.fromkeys(x for x in out if x))

    def span(s, kind: str) -> tuple[int | None, int | None] | None:
        for n in R.many(s, kind + "s"):
            a, z, raw = R.when(n, kind)
            if a or z:
                return first_year(a), first_year(z)
            if first_year(raw) is not None:
                return first_year(raw), first_year(raw)
        return None

    persons = {}
    for s in g.subjects(RDF.type, R.p("person")):
        k = str(s).rsplit("#", 1)[-1]
        persons[k] = Record(k, names(s), birth=span(s, "birth"), death=span(s, "death"), pairs=pairs(s),
                            families={str(o).rsplit("#", 1)[-1] for o in R.many(s, "org_id")})
    families = {str(s).rsplit("#", 1)[-1]: Record(str(s).rsplit("#", 1)[-1], names(s))
                for s in g.subjects(RDF.type, R.p("family"))}
    return persons, families


# ── the crosswalk ───────────────────────────────────────────────────────────

def build(kf_persons: dict[str, Record], kf_families: dict[str, Record],
          reg_persons: dict[str, Record], reg_families: dict[str, Record], *,
          meta: dict | None = None) -> dict:
    out: dict = {"_meta": dict(meta or {}), "persons": {}, "families": {}, "not_linked": {}}
    counts: dict[str, Counter] = {"persons": Counter(), "families": Counter()}
    for kind, mine, theirs, judge in (("persons", kf_persons, reg_persons, person_verdict),
                                      ("families", kf_families, reg_families, family_verdict)):
        for k in sorted(mine):
            v = judge(mine[k], theirs.get(k))
            counts[kind][v] += 1
            row = {"verdict": v, "kf": mine[k].names[0] if mine[k].names else ""}
            if k in theirs:
                row["register"] = theirs[k].names[0] if theirs[k].names else ""
            if v in LINKED:
                out[kind][k] = row
            elif v != "missing":
                out["not_linked"][k] = row
    out["_meta"]["counts"] = {k: dict(sorted(c.items())) for k, c in counts.items()}
    out["_meta"]["use"] = ("kf.py: «same» and «variant» → owl:sameAs " + REGISTER
                           + "<id>; everything else gets nothing")
    return out


def load_map(path: Path | None) -> dict[str, set[str]]:
    """``{"persons": {ids}, "families": {ids}}`` — only the linked verdicts."""
    if path is None or not Path(path).exists():
        return {"persons": set(), "families": set()}
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    return {kind: {k for k, r in doc.get(kind, {}).items() if r.get("verdict") in LINKED}
            for kind in ("persons", "families")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--kf-db", type=Path, required=True)
    ap.add_argument("--register", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    kp, kfam = load_kf(a.kf_db)
    rp, rfam = load_register(a.register)
    doc = build(kp, kfam, rp, rfam, meta={
        "what": "Königsfelden persons and families → the SSRQ person/family register (same ids)",
        "built": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kf_db": {"file": a.kf_db.name, "persons": len(kp), "families": len(kfam)},
        "register": {"file": a.register.name, "persons": len(rp), "families": len(rfam)},
        "method": "knowledge_hub/crosswalks/kf_ssrq.py (module docstring)",
    })
    a.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    print(json.dumps(doc["_meta"]["counts"], ensure_ascii=False), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
