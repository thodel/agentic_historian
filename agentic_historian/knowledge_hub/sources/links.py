"""links.py — die Ebene «möglicherweise dieselbe Person» über den Beständen.

    python -m knowledge_hub.sources.links --graph build/hls.nt build/hbls.nt … \\
        --ebene links/ebene.tsv --out build/links.nt --validate

Eingabe ist ``ebene.tsv`` aus ``knowledge_hub.verknuepfung.ebene`` (Schritte 1–4,
``docs/KG_VERKNUEPFUNG.md``): Personenpaare aus zwei Beständen, die keine gemeinsame
Kennung haben, mit Stufe (``stark`` 99,9 %, ``mittel`` 84,9 %, gemessen an den Paaren mit
Kennung), Herkunft und Belegen. Der Bau rechnet nichts davon neu; er liest die Datei.

**Modell.** Je Paar eine E13 Attribute Assignment im eigenen benannten Graphen
``https://tei.dh.unibe.ch/id/graph/links`` (``bestand_build.LAYERS``):

* ``P140_assigned_attribute_to`` die eine Person, ``P141_assigned`` die andere
  (in der Reihenfolge der URIs; die Aussage ist symmetrisch);
* ``P177_assigned_property_of_type`` der Typ «möglicherweise dieselbe Person»;
* ``P2_has_type`` die Stufe («stark», «mittel»), ``P3_has_note`` die Belege;
* ``prov:wasGeneratedBy`` der Bau, ``prov:wasDerivedFrom`` der Datensatz ``links``.

**Nie ``owl:sameAs``** (Entscheid Tobias 21.12.2026). Der Bot bildet Cluster nur über
``owl:sameAs``; diese Ebene ändert daran nichts. Wer sie nicht will, lässt den Graphen weg.

**Nur Personen des Graphen.** Ein Paar, dessen eine Seite im heutigen Bau keine E21 ist
(Bestand nicht gebaut, Person entfernt), wird gezählt (``withheld.person_not_in_graph``)
und nicht geschrieben.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Iterable, Optional

from rdflib import Graph, Literal, RDF, URIRef

from knowledge_hub.bestandsgraph import CRM, PROV, Build, Dataset
from knowledge_hub.sources._common import (ExportReport, git_commit, now,
                                           validate_graph, write_manifest, write_sorted_ntriples)

LINK_TYPE = "möglicherweise dieselbe Person"
GRADES = ("stark", "mittel")
#: Wo die Datei auf idhefix liegt, wenn ``--ebene`` fehlt (der Bau ruft eine Ebene nur mit ``--graph``).
DEFAULT_EBENE = "{db_dir}/links/ebene.tsv"
_E21 = re.compile(r"^<([^>]+)> <http://www\.w3\.org/1999/02/22-rdf-syntax-ns#type> "
                  r"<http://www\.cidoc-crm\.org/cidoc-crm/E21_Person> \.\s*$")


def persons(paths: Iterable[str | Path]) -> set[str]:
    """Die E21 der gebauten Teile, ohne sie zu laden (Dodis allein sind Millionen Zeilen)."""
    out: set[str] = set()
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                if "E21_Person" in line:
                    m = _E21.match(line)
                    if m:
                        out.add(m.group(1))
    return out


def read_ebene(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def build(rows: list[dict], known: set[str], *, version: str, commit: Optional[str] = None):
    t0 = time.time()
    b = Build(Dataset(key="links", label="Verknüpfungskandidaten zwischen den Beständen", version=version))
    act = b.activity("Bau der Ebene links (docs/KG_VERKNUEPFUNG.md)", commit=commit)
    kind = b.type_(LINK_TYPE, "link-type")
    grade = {g: b.type_(g, "link-grade") for g in GRADES}
    counts, held = Counter(), Counter()
    for r in rows:
        if r["stufe"] not in GRADES:
            held["unknown_grade"] += 1
            continue
        a, z = sorted((r["a"], r["b"]))
        if a == z:
            held["self_pair"] += 1
            continue
        if a not in known or z not in known:
            held["person_not_in_graph"] += 1
            continue
        u = b.ns["links/link/" + hashlib.sha1("\t".join((a, z)).encode()).hexdigest()[:16]]
        if (u, RDF.type, None) in b.g:
            held["duplicate_pair"] += 1
            continue
        g = b.g
        g.add((u, RDF.type, CRM["E13_Attribute_Assignment"]))
        g.add((u, CRM["P140_assigned_attribute_to"], URIRef(a)))
        g.add((u, CRM["P141_assigned"], URIRef(z)))
        g.add((u, CRM["P177_assigned_property_of_type"], kind))
        g.add((u, CRM["P2_has_type"], grade[r["stufe"]]))
        if r.get("belege"):
            g.add((u, CRM["P3_has_note"], Literal(r["belege"])))
        g.add((u, PROV["wasGeneratedBy"], act))
        g.add((u, PROV["wasDerivedFrom"], b.dataset_uri))
        counts[r["stufe"]] += 1
        for h in (r.get("herkunft") or "").split("+"):
            if h:
                counts[f"from_{h}"] += 1
    counts["links"] = counts["stark"] + counts["mittel"]
    report = ExportReport(source="links", built_at=now(), db=version, commit=commit or git_commit(),
                          triples=len(b.g), counts=dict(counts), withheld=dict(held),
                          seconds=round(time.time() - t0, 1))
    return b.g, report


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--graph", nargs="+", required=True, help="die gebauten .nt der Bestände")
    ap.add_argument("--ebene", type=Path, default=None,
                    help="ebene.tsv (Vorgabe: $KG_LINKS_TSV, sonst {db_dir}/links/ebene.tsv)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--validate", action="store_true", help="die KG-6-Prüfung (SHACL) auf Teile + Ebene")
    ap.add_argument("--commit", default=None)
    args = ap.parse_args(argv)
    path = args.ebene or Path(os.environ.get("KG_LINKS_TSV") or DEFAULT_EBENE.format(
        db_dir=os.environ.get("KG_SOURCE_DB_DIR", "/home/tobias/mcp/data")))
    if not path.exists():
        print(f"links: {path} fehlt", file=sys.stderr)
        return 2
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    rows = read_ebene(path)
    g, report = build(rows, persons(args.graph), version=f"{path.name} sha256 {digest}", commit=args.commit)
    report.destination = str(args.out)
    report.triples = write_sorted_ntriples(g, args.out)
    if args.validate:                     # nur an kleinen Teilen: SHACL über alles dauert Stunden
        full = Graph()
        for p in args.graph:
            full.parse(str(p), format="nt")
        report.validation = validate_graph(full + g, shacl=True)
    write_manifest(report, args.out)
    print(report.render())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
