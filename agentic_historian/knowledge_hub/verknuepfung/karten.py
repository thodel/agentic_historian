"""Schritt 3: Personenkarten, Kandidaten über Namensschlüssel und Embeddings, Recall an den Brücken.

    python -m knowledge_hub.verknuepfung.karten fetch  --endpoint http://127.0.0.1:7019/ --dir links/
    python -m knowledge_hub.verknuepfung.karten embed  --dir links/          # GPUSTACK_BASE_URL/_API_KEY
    python -m knowledge_hub.verknuepfung.karten recall --dir links/

**Karte** je Person: Bezeichnung, Namensformen (E41), Jahre (Lebensdaten, sonst Wirkungsfenster aus
``fenster.tsv``), Beruf/Rolle. **Gold** sind die Paare aus zwei Beständen, die heute ein ``owl:sameAs``-Ziel
teilen (ohne die Registerseiten von qsg_print, die nur qsg und qsgreg verbinden). Die Kandidatensuche sieht
die Kennungen nie: gemessen wird, wie viele Goldpaare sie allein aus Namen und Jahren wiederfindet, und
wie viele Kandidaten sie dafür vorschlägt.

Zwei Wege, je für sich und vereinigt:

* **Namen:** Block = gefalteter Nachname; im Block Paare aus verschiedenen Beständen mit verträglichen
  Jahren und Namensähnlichkeit ≥ ``NAME_MIN`` (``namen.similarity``).
* **Embeddings:** qwen3-embedding-4b über GPUStack (wie ``vv.embed``), auf ``DIM`` gekürzt und normiert;
  je Person die ``K`` nächsten aus anderen Beständen, mit verträglichen Jahren.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import os
import sqlite3
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

from knowledge_hub.verknuepfung import namen
from knowledge_hub.verknuepfung.fenster import ID, PREFIX, query

NAME_MIN = 0.85
SLACK = 30          # Jahre Toleranz beim Vergleich zweier Zeitspannen
LIFE = 90           # nur Geburt oder nur Tod: so lange kann jemand gelebt haben
K = 20
MODEL, DIM = "qwen3-embedding-4b", 256
INSTRUCT = ("Instruct: Given a person from a Swiss historical register (name, name variants, years, role), "
            "find the same person in other registers\nQuery: ")

Q_NAMES = PREFIX + """PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?p ?l ?n WHERE {
  ?p a crm:E21_Person ; rdfs:label ?l .
  FILTER(STRSTARTS(STR(?p), "%(prefix)s"))
  OPTIONAL { ?p crm:P1_is_identified_by ?a . ?a a crm:E41_Appellation ; crm:P190_has_symbolic_content ?n }
}"""
Q_ROLE = PREFIX + """PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX slc: <https://sdhss.org/ontology/social-life-core/>
SELECT ?p ?r WHERE {
  ?e slc:P26 ?p ; slc:P33 ?ro . ?ro rdfs:label ?r .
  FILTER(STRSTARTS(STR(?p), "%(prefix)s"))
}"""
Q_GOLD = PREFIX + """PREFIX owl: <http://www.w3.org/2002/07/owl#>
SELECT DISTINCT ?p ?q WHERE {
  ?p a crm:E21_Person ; owl:sameAs ?t .
  FILTER(STRSTARTS(STR(?p), "%(prefix)s"))
  FILTER(!STRSTARTS(STR(?t), "https://thodel.github.io/"))
  ?q owl:sameAs ?t . ?q a crm:E21_Person .
  FILTER(!STRSTARTS(STR(?q), "%(prefix)s"))
}"""


def holding(uri: str) -> str:
    return uri[len(ID):].split("/", 1)[0]


# ── fetch ───────────────────────────────────────────────────────────────────

def fetch(endpoint: str, d: Path) -> None:
    years = {r["p"]: r for r in csv.DictReader((d / "fenster.tsv").open(encoding="utf-8"), delimiter="\t")}
    holdings = sorted({r["bestand"] for r in years.values()})
    cards: dict[str, dict] = {}
    gold = set()
    for h in holdings:
        prefix = f"{ID}{h}/person/"
        for r in query(endpoint, Q_NAMES % {"prefix": prefix}):
            c = cards.setdefault(r["p"], {"p": r["p"], "bestand": h, "label": r["l"], "names": [], "roles": []})
            if r.get("n") and r["n"] not in c["names"] and r["n"] != c["label"]:
                c["names"].append(r["n"])
        for r in query(endpoint, Q_ROLE % {"prefix": prefix}):
            if r["p"] in cards and r["r"] not in cards[r["p"]]["roles"]:
                cards[r["p"]]["roles"].append(r["r"])
        for r in query(endpoint, Q_GOLD % {"prefix": prefix}):
            gold.add(tuple(sorted((r["p"], r["q"]))))
        print(f"{h}: {sum(c['bestand'] == h for c in cards.values())} Karten, Gold bisher {len(gold)}", flush=True)
    for c in cards.values():
        y = years.get(c["p"], {})
        c.update({k: y.get(k, "") for k in ("geburt", "tod", "von", "bis")})
        c["names"] = c["names"][:6]
        c["roles"] = c["roles"][:3]
    with (d / "karten.jsonl").open("w", encoding="utf-8") as fh:
        for c in sorted(cards.values(), key=lambda c: c["p"]):
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    with (d / "gold.tsv").open("w", encoding="utf-8") as fh:
        fh.write("a\tb\n")
        for a, b in sorted(gold):
            fh.write(f"{a}\t{b}\n")
    print(f"{len(cards)} Karten, {len(gold)} Goldpaare")


def load(d: Path) -> tuple[list[dict], set[tuple[str, str]]]:
    cards = [json.loads(l) for l in (d / "karten.jsonl").open(encoding="utf-8")]
    gold = {tuple(r) for r in csv.reader((d / "gold.tsv").open(encoding="utf-8"), delimiter="\t")}
    gold.discard(("a", "b"))
    return cards, gold


# ── Jahre ───────────────────────────────────────────────────────────────────

def eras(cards: list[dict]) -> dict[str, tuple[int, int]]:
    """Die Epoche jedes Bestands: 2.–98. Perzentil aller Jahre seiner Karten. Für Karten ohne eigene Jahre
    die einzige Zeitangabe: Dodis setzt 1848 ein, das SSRQ-Register endet um 1850."""
    ys: dict[str, list[int]] = defaultdict(list)
    for c in cards:
        for k in ("geburt", "tod", "von", "bis"):
            if c.get(k):
                ys[c["bestand"]].append(int(c[k]))
    out = {}
    for h, v in ys.items():
        v.sort()
        out[h] = (v[int(len(v) * 0.02)] - LIFE, v[min(len(v) - 1, int(len(v) * 0.98))])
    return out


def span(c: dict, era: dict | None = None):
    """Was die Karte über die Zeit sagt: ``("leben", von, bis)`` aus Lebensdaten, ``("genannt", von, bis)``
    aus datierten Stücken, ``("epoche", von, bis)`` aus dem Bestand, sonst None. Eine Nennung ist keine
    Lebenszeit: Bullinger nennt 1541 Dagobert I. (†638). Sie sagt nur, dass die Person vor dem letzten
    Beleg geboren ist."""
    g = int(c["geburt"]) if c.get("geburt") else None
    t = int(c["tod"]) if c.get("tod") else None
    if g or t:
        return ("leben", g if g else t - LIFE, t if t else g + LIFE)
    if c.get("von"):
        return ("genannt", int(c["von"]), int(c["bis"] or c["von"]))
    if era and c.get("bestand") in era:
        return ("epoche", *era[c["bestand"]])
    return None


BEFORE_BIRTH = 5    # eine Nennung vor der Geburt: nur Taufe und Ähnliches


def compatible(a, b) -> bool:
    if a is None or b is None:
        return True
    if "epoche" in (a[0], b[0]):
        return a[1] - SLACK <= b[2] and b[1] - SLACK <= a[2]
    if a[0] == "leben" and b[0] == "leben":
        return a[1] - SLACK <= b[2] and b[1] - SLACK <= a[2]
    if a[0] == "genannt" and b[0] == "genannt":
        return a[1] - LIFE <= b[2] and b[1] - LIFE <= a[2]
    life, named = (a, b) if a[0] == "leben" else (b, a)
    return life[1] - BEFORE_BIRTH <= named[2]           # geboren vor dem letzten Beleg


def card_text(c: dict) -> str:
    years = ""
    if c.get("geburt") or c.get("tod"):
        years = f"{c.get('geburt') or '?'}–{c.get('tod') or '?'}"
    elif c.get("von"):
        years = f"in datierten Stücken erwähnt {c['von']}" + (f"–{c['bis']}" if c.get("bis") and c["bis"] != c["von"] else "")
    parts = [c["label"]]
    if c["names"]:
        parts.append("auch: " + "; ".join(c["names"][:4]))
    if years:
        parts.append(years)
    if c["roles"]:
        parts.append(", ".join(c["roles"]))
    return " · ".join(parts)


# ── Kandidaten über Namen ──────────────────────────────────────────────────

def name_candidates(cards: list[dict]) -> dict[tuple[str, str], float]:
    from rapidfuzz import process, fuzz
    blocks: dict[str, list[int]] = defaultdict(list)
    era = eras(cards)
    vs, spans, labels = [], [], []
    for i, c in enumerate(cards):
        v = namen.card_variants(c["label"], c["names"])
        vs.append(v)
        spans.append(span(c, era))
        lv = namen.variants([c["label"]])
        labels.append(max(lv, key=lambda x: len(x.split())) if lv else "")
        for key in {namen.surname_key(x) for x in v if len(x.split()) >= 2}:
            if len(key) >= 3:
                blocks[key].append(i)
    out: dict[tuple[str, str], float] = {}
    for key, idx in blocks.items():
        if len({cards[i]["bestand"] for i in idx}) < 2:
            continue
        first = [labels[i] for i in idx]
        # Vorauswahl schnell über die Bezeichnung, dann genau über alle Formen
        m = process.cdist(first, first, scorer=fuzz.token_sort_ratio, score_cutoff=NAME_MIN * 100 - 15, workers=-1)
        for x in range(len(idx)):
            for y in range(x + 1, len(idx)):
                if m[x, y] <= 0:
                    continue
                i, j = idx[x], idx[y]
                if cards[i]["bestand"] == cards[j]["bestand"] or not compatible(spans[i], spans[j]):
                    continue
                s = namen.similarity(vs[i], vs[j])
                if s >= NAME_MIN:
                    k = tuple(sorted((cards[i]["p"], cards[j]["p"])))
                    out[k] = max(out.get(k, 0), s)
    return out


# ── Embeddings ──────────────────────────────────────────────────────────────

def embed(d: Path, batch: int = 64) -> None:
    import numpy as np
    cards, _ = load(d)
    texts = [card_text(c) for c in cards]
    db = sqlite3.connect(d / "embed.sqlite")
    db.execute("CREATE TABLE IF NOT EXISTS v (h TEXT PRIMARY KEY, b BLOB)")
    key = lambda t: hashlib.sha1(f"{MODEL}|{INSTRUCT}|{t}".encode()).hexdigest()
    have = {h for (h,) in db.execute("SELECT h FROM v")}
    todo = [t for t in dict.fromkeys(texts) if key(t) not in have]
    url = os.environ["GPUSTACK_BASE_URL"].rstrip("/") + "/embeddings"
    head = {"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['GPUSTACK_API_KEY']}"}
    t0 = time.time()
    for n in range(0, len(todo), batch):
        part = todo[n:n + batch]
        body = json.dumps({"model": MODEL, "input": [INSTRUCT + t for t in part], "encoding_format": "base64"}).encode()
        for attempt in range(6):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, body, head), timeout=300) as r:
                    data = json.loads(r.read())["data"]
                break
            except Exception as e:                       # noqa: BLE001 — Gateway: warten, wiederholen
                if attempt == 5:
                    raise
                time.sleep(10 * (attempt + 1))
                print(f"  wiederhole ({e})", file=sys.stderr, flush=True)
        db.executemany("INSERT OR REPLACE INTO v VALUES (?, ?)",
                       [(key(t), base64.b64decode(x["embedding"])) for t, x in zip(part, sorted(data, key=lambda x: x["index"]))])
        db.commit()
        if (n // batch) % 50 == 0:
            done = n + len(part)
            print(f"{done}/{len(todo)} ({done / max(time.time() - t0, 1):.0f}/s)", flush=True)
    vecs = []
    for t in texts:
        (b,) = db.execute("SELECT b FROM v WHERE h = ?", (key(t),)).fetchone()
        v = np.frombuffer(b, dtype=np.float32)[:DIM]
        vecs.append(v / (np.linalg.norm(v) or 1))
    np.save(d / "karten.npy", np.stack(vecs).astype(np.float32))
    print(f"{len(vecs)} Vektoren → karten.npy")


def embed_candidates(cards: list[dict], vecs, k: int = K) -> dict[tuple[str, str], float]:
    import numpy as np
    hold = np.array([c["bestand"] for c in cards])
    era = eras(cards)
    spans = [span(c, era) for c in cards]
    out: dict[tuple[str, str], float] = {}
    step = 2048
    for s in range(0, len(cards), step):
        sims = vecs[s:s + step] @ vecs.T
        for r in range(sims.shape[0]):
            i = s + r
            row = sims[r]
            row[hold == hold[i]] = -1
            top = np.argpartition(-row, k * 3)[:k * 3]
            top = top[np.argsort(-row[top])]
            taken = 0
            for j in top:
                if not compatible(spans[i], spans[j]):
                    continue
                key = tuple(sorted((cards[i]["p"], cards[j]["p"])))
                out[key] = max(out.get(key, 0), float(row[j]))
                taken += 1
                if taken == k:
                    break
    return out


# ── recall ──────────────────────────────────────────────────────────────────

def recall(d: Path) -> dict:
    import numpy as np
    cards, gold = load(d)
    have = {c["p"] for c in cards}
    gold = {g for g in gold if g[0] in have and g[1] in have}
    pair_kind = lambda g: "–".join(sorted((holding(g[0]), holding(g[1]))))
    t0 = time.time()
    by_name = name_candidates(cards)
    print(f"Namen: {len(by_name)} Kandidaten in {time.time() - t0:.0f} s", flush=True)
    sets = {"namen": set(by_name)}
    if (d / "karten.npy").exists():
        t0 = time.time()
        by_emb = embed_candidates(cards, np.load(d / "karten.npy"))
        print(f"Embeddings: {len(by_emb)} Kandidaten in {time.time() - t0:.0f} s", flush=True)
        sets["embeddings"] = set(by_emb)
        sets["vereinigt"] = sets["namen"] | sets["embeddings"]
        json.dump({f"{a}\t{b}": s for (a, b), s in by_emb.items()}, (d / "kand_embed.json").open("w"))
    json.dump({f"{a}\t{b}": s for (a, b), s in by_name.items()}, (d / "kand_namen.json").open("w"))
    kinds = Counter(pair_kind(g) for g in gold)
    rep = {"gold": len(gold), "karten": len(cards), "wege": {}}
    for name, s in sets.items():
        hit = gold & s
        per = Counter(pair_kind(g) for g in hit)
        rep["wege"][name] = {"kandidaten": len(s), "gold_gefunden": len(hit),
                             "recall": round(len(hit) / len(gold), 3) if gold else None,
                             "je_paar": {k: f"{per[k]}/{n} ({per[k] / n:.0%})" for k, n in kinds.most_common(12)}}
    (d / "recall.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("fetch", "embed", "recall"))
    ap.add_argument("--endpoint", default="http://127.0.0.1:7019/")
    ap.add_argument("--dir", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        fetch(a.endpoint, a.dir)
    elif a.cmd == "embed":
        embed(a.dir)
    else:
        print(json.dumps(recall(a.dir), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
