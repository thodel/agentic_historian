"""Schritt 5, Eingabe: die Paare, die in die Ebene ``links`` gehen, als kleine TSV.

    python -m knowledge_hub.verknuepfung.ebene --dir links/ --vv ~/Repos/vernetzte-vormoderne

Liest ``kandidaten.jsonl`` (Schritt 4, 1,5 GB) und ``wortlaut.tsv`` (Schritt 1) und schreibt ``ebene.tsv``
mit ``a, b, stufe, herkunft, belege``. Das ist die Datei, die neben die anderen Eingaben auf idhefix kommt;
der nächtliche Bau rechnet nichts davon neu (Embeddings dauern 50 Minuten).

Was hineingeht (Entscheid Tobias 21.12.2026: eigene Ebene, kein ``owl:sameAs``):

* ``stark`` und ``mittel`` aus Schritt 4 (gemessen 99,9 % und 84,9 %);
* ``stark`` aus Schritt 1 (46 von 46 bestätigt); ``mittel`` aus Schritt 1 ist nicht gemessen und bleibt draussen;
* nur Paare **ohne** Urteil aus Kennungen: Bei «ja» verbindet der Graph die beiden schon über ``owl:sameAs``,
  bei «nein» widerspricht eine Kennung.

Ein Paar aus beiden Schritten wird eine Zeile mit der höheren Stufe und beiden Herkünften.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

ID = "https://tei.dh.unibe.ch/id/"
RANK = {"stark": 2, "mittel": 1}
COLUMNS = ("a", "b", "stufe", "herkunft", "belege")

#: vv-Kennung → Personen-URI im Graphen. Quellen, die (noch) kein Bestand sind (sg, thun, …), fehlen:
#: ihre Paare werden gezählt und nicht geschrieben.
_VV = {
    "bullinger": lambda k: f"{ID}bullinger/person/{k.lower()}",
    "qsg": lambda k: f"{ID}qsgreg/person/{k}",
    "kf": lambda k: f"{ID}kf/person/{k}",
    "ssrq": lambda k: f"{ID}ssrq/person/per{m.group(1)}" if (m := re.fullmatch(r"(?:person|per)(\d+)", k)) else None,
}


def vv_uri(vv_id: str) -> str | None:
    src, _, key = vv_id.partition(":")
    f = _VV.get(src)
    return f(key) if f else None


def _beleg(r: dict) -> str:
    parts = [f"Name {r['name']:.2f}"]
    if r.get("embedding") is not None:
        parts.append(f"Embedding {r['embedding']:.2f}")
    if r.get("geburt_gleich"):
        parts.append("Geburt gleich")
    if r.get("tod_gleich"):
        parts.append("Tod gleich")
    if r.get("rolle_gleich"):
        parts.append("Rolle gleich")
    return "; ".join(parts)


def collect(d: Path) -> tuple[list[dict], dict]:
    pairs: dict[tuple[str, str], dict] = {}
    n = Counter()

    def put(a: str, b: str, stufe: str, herkunft: str, beleg: str) -> None:
        key = tuple(sorted((a, b)))
        old = pairs.get(key)
        if old is None:
            pairs[key] = {"a": key[0], "b": key[1], "stufe": stufe, "herkunft": {herkunft}, "belege": [beleg]}
            return
        if RANK[stufe] > RANK[old["stufe"]]:
            old["stufe"] = stufe
        old["herkunft"].add(herkunft)
        old["belege"].append(beleg)

    with (d / "kandidaten.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            if '"stufe": "schwach"' in line:
                continue
            r = json.loads(line)
            if r["stufe"] not in RANK:
                continue
            if r["kennung"]:
                n[f"karten_{r['stufe']}_kennung_{r['kennung']}"] += 1
                continue
            put(r["a"], r["b"], r["stufe"], "karten", _beleg(r))
            n[f"karten_{r['stufe']}"] += 1
    w = d / "wortlaut.tsv"
    if w.exists():
        with w.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                if r["grade"] != "stark" or r["kennung"]:
                    n[f"wortlaut_ausgelassen_{r['grade']}_{r['kennung'] or 'ohne'}"] += 1
                    continue
                a, b = vv_uri(r["a"]), vv_uri(r["b"])
                if not a or not b:
                    n["wortlaut_ohne_bestand"] += 1
                    continue
                docs = r["docs"].split()
                k = int(r["support"])
                beleg = (f"in {k} {'Stück' if k == 1 else 'Stücken'} mit gleichem Wortlaut beide genannt"
                         + (f" ({', '.join(docs[:3])}{', …' if len(docs) > 3 else ''})" if docs else ""))
                put(a, b, "stark", "wortlaut", beleg)
                n["wortlaut_stark"] += 1
    rows = [{**p, "herkunft": "+".join(sorted(p["herkunft"])), "belege": " | ".join(p["belege"])}
            for _, p in sorted(pairs.items())]
    n["zeilen"] = len(rows)
    n.update(f"zeilen_{r['stufe']}" for r in rows)
    return rows, dict(sorted(n.items()))


def write(rows: list[dict], out: Path) -> None:
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    rows, n = collect(a.dir)
    write(rows, a.out or a.dir / "ebene.tsv")
    print(json.dumps(n, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
