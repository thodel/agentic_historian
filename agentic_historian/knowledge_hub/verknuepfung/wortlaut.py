"""Schritt 1: Nennungen in Stücken, die in zwei Editionen mit gleichem Wortlaut stehen.

    python -m knowledge_hub.verknuepfung.wortlaut --vv ~/Repos/vernetzte-vormoderne --mentions mentions.json --out wortlaut.tsv

vernetzte-vormoderne kennt Paare von Stücken, die dasselbe Schriftstück sind (``links/same_documents.csv``,
Stufe «sicher» aus Wortlaut, Tag und Herausgeberverweis). Wer in beiden Fassungen genannt ist, ist mit
hoher Wahrscheinlichkeit dieselbe Person. Je Stückpaar werden die Genannten beider Seiten nach Namen
1:1 zugeordnet (gierig, beste Ähnlichkeit zuerst, ab ``MIN_SIM``); über alle Stückpaare wird gezählt,
wie oft ein Personenpaar so zusammenfand (``support``).

**Messung ohne Handarbeit:** Wo beide Einträge eine Kennung desselben Schemas haben (GND, HLS, Wikidata,
SSRQ-Register), sagt diese, ob das Paar stimmt. Das gibt eine Präzision je Ähnlichkeit und Support —
auf dem Teil der Paare, der Kennungen hat; der Rest wird nach denselben Schwellen eingestuft.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Optional

from knowledge_hub.verknuepfung import namen

MIN_SIM = 0.80
SCHEMES = ("gnd", "hls", "wikidata", "ssrq")


def read_jsonl(path: Path):
    if path.exists():
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)


def load_persons(norm: Path) -> dict[str, dict]:
    out = {}
    for src in sorted(p.name for p in norm.iterdir() if p.is_dir()):
        for r in read_jsonl(norm / src / "persons.jsonl"):
            r["_v"] = namen.card_variants(r.get("name") or "", r.get("forms") or [])
            out[r["id"]] = r
    return out


def verdict(a: dict, b: dict) -> Optional[str]:
    """«ja»/«nein» nach gemeinsamer Kennung, None ohne gemeinsames Schema."""
    ia, ib = a.get("ids") or {}, b.get("ids") or {}
    shared = [s for s in SCHEMES if ia.get(s) and ib.get(s)]
    if not shared:
        return None
    return "ja" if any(str(ia[s]) == str(ib[s]) for s in shared) else "nein"


def align(persons: dict, pa: list[str], pb: list[str]) -> list[tuple[str, str, float]]:
    scored = []
    for x in pa:
        for y in pb:
            s = namen.similarity(persons[x]["_v"], persons[y]["_v"])
            if s >= MIN_SIM:
                scored.append((s, x, y))
    scored.sort(reverse=True)
    used_a, used_b, out = set(), set(), []
    for s, x, y in scored:
        if x in used_a or y in used_b:
            continue
        used_a.add(x)
        used_b.add(y)
        out.append((x, y, s))
    return out


def grade(sim: float, support: int, informative: bool) -> str:
    """Vorläufige Schwellen; die Messung (``report``) zeigt, ob sie tragen.
    «stark» heisst nicht «sicher»: «sicher» bleibt einer gemeinsamen Kennung vorbehalten (Regel vv)."""
    if not informative:
        return "schwach"
    if sim >= 0.95 or (sim >= 0.88 and support >= 2):
        return "stark"
    if sim >= 0.88:
        return "mittel"
    return "schwach"


def run(vv: Path, mentions: Path, stufen=("sicher",)) -> tuple[list[dict], dict]:
    persons = load_persons(vv / "data" / "norm")
    by_doc: dict[str, list[str]] = defaultdict(list)
    for rid, docs in json.loads(mentions.read_text(encoding="utf-8")).items():
        if rid in persons:                      # Orte bleiben hier draussen
            for d in docs:
                by_doc[d].append(rid)
    pairs = [r for r in csv.DictReader((vv / "links" / "same_documents.csv").open(encoding="utf-8"))
             if r["stufe"] in stufen and r["a"].split(":")[0] != r["b"].split(":")[0]]
    found: dict[tuple[str, str], dict] = {}
    stat = Counter()
    for p in pairs:
        pa, pb = by_doc.get(p["a"], []), by_doc.get(p["b"], [])
        stat["Stückpaare"] += 1
        if not pa or not pb:
            stat["Stückpaare ohne Nennungen auf einer Seite"] += 1
            continue
        stat["Stückpaare mit Nennungen auf beiden Seiten"] += 1
        for x, y, s in align(persons, pa, pb):
            key = tuple(sorted((x, y)))
            c = found.setdefault(key, {"a": key[0], "b": key[1], "sim": 0.0, "support": 0, "docs": []})
            c["sim"] = max(c["sim"], round(s, 3))
            c["support"] += 1
            if len(c["docs"]) < 5:
                c["docs"].append(f"{p['a']}={p['b']}")
    rows = []
    for c in found.values():
        a, b = persons[c["a"]], persons[c["b"]]
        c["name_a"], c["name_b"] = a.get("name"), b.get("name")
        c["grade"] = grade(c["sim"], c["support"], namen.informative(a["_v"]) and namen.informative(b["_v"]))
        c["kennung"] = verdict(a, b) or ""
        rows.append(c)
    rows.sort(key=lambda c: (-c["support"], -c["sim"], c["a"], c["b"]))
    return rows, report(rows, stat)


def report(rows: list[dict], stat: Counter) -> dict:
    out = {"stat": dict(stat), "kandidaten": len(rows),
           "je_quellenpaar": dict(Counter("–".join(sorted({r["a"].split(":")[0], r["b"].split(":")[0]})) for r in rows)),
           "je_stufe": {}}
    for g in ("stark", "mittel", "schwach"):
        sel = [r for r in rows if r["grade"] == g]
        ja = sum(r["kennung"] == "ja" for r in sel)
        nein = sum(r["kennung"] == "nein" for r in sel)
        out["je_stufe"][g] = {"paare": len(sel), "mit_kennung": ja + nein, "ja": ja, "nein": nein,
                              "praezision": round(ja / (ja + nein), 3) if ja + nein else None,
                              "neu_ohne_kennung": len(sel) - ja - nein}
    return out


def write_tsv(rows: list[dict], out: Path) -> None:
    cols = ["a", "b", "name_a", "name_b", "sim", "support", "grade", "kennung", "docs"]
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] if c != "docs" else " ".join(r[c]) for c in cols])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vv", type=Path, required=True)
    ap.add_argument("--mentions", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--stufen", default="sicher", help="Stufen der Stückpaare, kommagetrennt")
    a = ap.parse_args(argv)
    rows, rep = run(a.vv, a.mentions, tuple(a.stufen.split(",")))
    write_tsv(rows, a.out)
    a.out.with_suffix(".json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
