"""Schritt 4: Kandidaten bewerten — Merkmale, Stufen, Messung an Kennungen, LLM-Richter für die Zwischenzone.

    python -m knowledge_hub.verknuepfung.bewerten ids    --endpoint http://127.0.0.1:7019/ --dir links/
    python -m knowledge_hub.verknuepfung.bewerten stufen --dir links/
    python -m knowledge_hub.verknuepfung.bewerten richter --dir links/ --n 150      # GPUSTACK_BASE_URL/_API_KEY
    python -m knowledge_hub.verknuepfung.bewerten lesen  --dir links/ --n 100       # Stichprobe zum Lesen

**Merkmale** je Paar: Namensähnlichkeit (``namen.similarity``), Seltenheit des Nachnamens (Grösse des Blocks),
Zeit (gleiche Lebensdaten ±1; verträglich; unbekannt), Rolle (gleiches Wort), Embedding-Ähnlichkeit (falls
gerechnet), Herkunft (Namen, Embeddings, beides).

**Stufen** (Regel vv/Tobias: «sicher» bleibt einer gemeinsamen Kennung vorbehalten; hier gibt es
darum nur ``stark``, ``mittel``, ``schwach``):

* ``stark``  — Name ≥ 0.92 und Geburt **und** Tod gleich (±1); oder Name ≥ 0.97, seltener Nachname und ein Lebensjahr gleich
* ``mittel`` — Name ≥ 0.90 und ein Lebensjahr gleich; oder Name ≥ 0.95 und Zeit verträglich, Nachname nicht häufig
* ``schwach``— der Rest

**Messung ohne Handarbeit:** Haben beide Personen eine Kennung desselben Schemas (HLS, GND, Wikidata,
SSRQ-Register, VIAF, histhub), entscheidet sie: gleich = richtig, verschieden = falsch. Daraus die
Präzision je Stufe (auf diesem Teil). Paare, die heute schon eine gemeinsame Kennung haben, sind dabei
(sie zeigen, was die Regeln ohne Kennung finden würden).

**Richter:** ein LLM bekommt beide Karten und antwortet ``gleich``/``verschieden``/``unklar`` mit Grund;
es wählt nie selbst eine Kennung. Nur für eine Stichprobe der Zwischenzone; Ergebnis gegen die Kennung gemessen.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import time
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

from knowledge_hub.verknuepfung import namen
from knowledge_hub.verknuepfung.fenster import ID, PREFIX, query
from knowledge_hub.verknuepfung.karten import card_text, compatible, eras, holding, load, span

Q_IDS = PREFIX + """PREFIX owl: <http://www.w3.org/2002/07/owl#>
SELECT ?p ?t WHERE { ?p a crm:E21_Person ; owl:sameAs ?t . FILTER(STRSTARTS(STR(?p), "%(prefix)s")) }"""

SCHEMES = [
    ("hls", re.compile(r"hls-dhs-dss\.ch/\w+/articles/(\d{6})")),
    ("gnd", re.compile(r"d-nb\.info/gnd/([0-9X-]+)")),
    ("wikidata", re.compile(r"wikidata\.org/entity/(Q\d+)")),
    ("ssrq", re.compile(r"ssrq-sds-fds\.ch/Register/#((?:per|org)\d{6})")),
    ("viaf", re.compile(r"viaf\.org/viaf/(\d+)")),
    ("histhub", re.compile(r"data\.histhub\.ch/person/(\d+)")),
]
POSTHUM = 60       # wer erst so lange nach dem Tod genannt ist, wird nie «mittel» oder «stark»
EMB_MITTEL = 0.88  # Embedding-Ähnlichkeit, unter der «mittel» zu «schwach» wird
EMB_HOCH = 0.95    # ab der ein «schwach» mit ähnlichem Namen «mittel» wird
COMMON = 300        # ab so vielen Trägern ist ein Nachname «häufig»
RARE = 40

MODEL = "qwen3.8-27b"
PROMPT = """Du prüfst, ob zwei Einträge aus Registern zur Schweizer Geschichte dieselbe Person meinen.
Achte auf Namensformen (historische Schreibungen, Latinisierungen, Übersetzungen), Lebensdaten,
Zeit der Nennungen und Rollen. «In datierten Stücken erwähnt» ist keine Lebenszeit: Akten, Briefe und
Rückblicke nennen Personen auch lange nach ihrem Tod, aber nicht vor ihrer Geburt. Gleichnamige Väter,
Söhne und Vettern sind häufig: gleiche Namen allein genügen nicht. Fehlen bei einem Eintrag alle Jahre
und ist der Name häufig oder berühmt, antworte «unklar». Erfinde nichts.

A ({ha}): {a}
B ({hb}): {b}

Antworte nur mit JSON: {{"urteil": "gleich" | "verschieden" | "unklar", "grund": "ein Satz"}}"""


def scheme_ids(targets: list[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for t in targets:
        for name, rx in SCHEMES:
            m = rx.search(t)
            if m:
                out[name].add(m.group(1))
    return out


def fetch_ids(endpoint: str, d: Path) -> None:
    cards, _ = load(d)
    holdings = sorted({c["bestand"] for c in cards})
    ids: dict[str, list[str]] = defaultdict(list)
    for h in holdings:
        for r in query(endpoint, Q_IDS % {"prefix": f"{ID}{h}/person/"}):
            ids[r["p"]].append(r["t"])
    (d / "ids.json").write_text(json.dumps(ids), encoding="utf-8")
    print(f"{sum(map(len, ids.values()))} sameAs für {len(ids)} Personen")


def verdict(a: dict[str, set[str]], b: dict[str, set[str]]) -> str:
    shared = [s for s in a if s in b]
    if not shared:
        return ""
    return "ja" if any(a[s] & b[s] for s in shared) else "nein"


def _year(c, k):
    return int(c[k]) if c.get(k) else None


def features(ca: dict, cb: dict, surname_n: Counter, emb: float | None, origin: str) -> dict:
    va = namen.card_variants(ca["label"], ca["names"])
    vb = namen.card_variants(cb["label"], cb["names"])
    sim = namen.similarity(va, vb)
    keys = {namen.surname_key(x) for x in va | vb if len(x.split()) >= 2}
    freq = min((surname_n[k] for k in keys), default=0)
    eq = lambda k: (_year(ca, k) is not None and _year(cb, k) is not None and abs(_year(ca, k) - _year(cb, k)) <= 1)
    diff = lambda k: (_year(ca, k) is not None and _year(cb, k) is not None and abs(_year(ca, k) - _year(cb, k)) > 1)
    ra = {w for r in ca["roles"] for w in namen.fold(r).split() if len(w) > 3}
    rb = {w for r in cb["roles"] for w in namen.fold(r).split() if len(w) > 3}
    # Abstand einer Nennung vom Tod: Bullinger nennt Dagobert I., Dodis 1964 keinen Professor von 1664
    posthum = 0
    for life, named in ((ca, cb), (cb, ca)):
        if _year(life, "tod") is not None and not (named.get("geburt") or named.get("tod")) and named.get("von"):
            posthum = max(posthum, int(named["von"]) - _year(life, "tod"))
    zeit = compatible(span(ca, ERA), span(cb, ERA))
    return {"name": round(sim, 3), "nachname_n": freq, "posthum": posthum, "zeit_vertraeglich": zeit, "geburt_gleich": eq("geburt"), "tod_gleich": eq("tod"),
            "jahr_widerspricht": diff("geburt") or diff("tod"), "rolle_gleich": bool(ra & rb),
            "embedding": None if emb is None else round(emb, 3), "herkunft": origin}


def grade(f: dict) -> str:
    if f["jahr_widerspricht"] or f.get("posthum", 0) > POSTHUM or not f.get("zeit_vertraeglich", True):
        return "schwach"
    both = f["geburt_gleich"] and f["tod_gleich"]
    one = f["geburt_gleich"] or f["tod_gleich"]
    rare = 0 < f["nachname_n"] <= RARE
    common = f["nachname_n"] > COMMON
    emb = f.get("embedding")
    if (f["name"] >= 0.92 and both) or (f["name"] >= 0.97 and rare and one):
        return "stark"
    if (f["name"] >= 0.90 and one) or (f["name"] >= 0.95 and not common and (f["rolle_gleich"] or rare)):
        # gemessen 20.12.2026: «mittel» mit Embedding < 0.80 ist zu 38–49 % richtig, ab 0.90 zu 88 %
        return "mittel" if emb is None or emb >= EMB_MITTEL else "schwach"
    if emb is not None and emb >= EMB_HOCH and f["name"] >= 0.80:
        return "mittel"                                  # gemessen: 80–84 % richtig
    return "schwach"


ERA: dict = {}


def stufen(d: Path) -> dict:
    cards, gold = load(d)
    ERA.clear()
    ERA.update(eras(cards))
    by = {c["p"]: c for c in cards}
    ids = {p: scheme_ids(t) for p, t in json.loads((d / "ids.json").read_text()).items()}
    surname_n = Counter()
    for c in cards:
        for k in {namen.surname_key(x) for x in namen.card_variants(c["label"], c["names"]) if len(x.split()) >= 2}:
            surname_n[k] += 1
    kn = json.loads((d / "kand_namen.json").read_text())
    ke = json.loads((d / "kand_embed.json").read_text()) if (d / "kand_embed.json").exists() else {}
    vecs, pos = None, {}
    if (d / "karten.npy").exists():                     # Ähnlichkeit für jedes Paar, auch die nur über Namen gefundenen
        import numpy as np
        vecs = np.load(d / "karten.npy", mmap_mode="r")
        pos = {c["p"]: i for i, c in enumerate(cards)}
    rows = []
    for key in set(kn) | set(ke):
        a, b = key.split("\t")
        origin = "beide" if key in kn and key in ke else ("namen" if key in kn else "embeddings")
        emb = ke.get(key)
        if emb is None and vecs is not None:
            emb = float(vecs[pos[a]] @ vecs[pos[b]])
        f = features(by[a], by[b], surname_n, emb, origin)
        f.update(a=a, b=b, stufe=grade(f), kennung=verdict(ids.get(a, {}), ids.get(b, {})),
                 gold=(a, b) in gold)
        rows.append(f)
    rows.sort(key=lambda r: (r["a"], r["b"]))
    with (d / "kandidaten.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    rep = {}
    for g in ("stark", "mittel", "schwach"):
        sel = [r for r in rows if r["stufe"] == g]
        ja, nein = sum(r["kennung"] == "ja" for r in sel), sum(r["kennung"] == "nein" for r in sel)
        new = [r for r in sel if not r["kennung"]]
        rep[g] = {"paare": len(sel), "gepruefte": ja + nein, "ja": ja, "nein": nein,
                  "praezision": round(ja / (ja + nein), 3) if ja + nein else None, "ohne_kennung": len(new),
                  "je_paar_ohne_kennung": dict(Counter("–".join(sorted((holding(r["a"]), holding(r["b"])))) for r in new).most_common(8))}
    hit = sum(r["gold"] for r in rows)
    rep["gold_in_kandidaten"] = f"{hit}/{len(gold)}"
    rep["gold_stark_oder_mittel"] = sum(r["gold"] and r["stufe"] != "schwach" for r in rows)
    (d / "stufen.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


def _rows(d: Path) -> list[dict]:
    return [json.loads(l) for l in (d / "kandidaten.jsonl").open(encoding="utf-8")]


def ask(text: str) -> dict:
    url = os.environ["GPUSTACK_BASE_URL"].rstrip("/") + "/chat/completions"
    body = json.dumps({"model": MODEL, "temperature": 0, "max_tokens": 200,
                       "chat_template_kwargs": {"enable_thinking": False},
                       "messages": [{"role": "user", "content": text}]}).encode()
    head = {"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['GPUSTACK_API_KEY']}"}
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, body, head), timeout=120) as r:
                out = json.loads(r.read())["choices"][0]["message"]["content"]
            m = re.search(r"\{.*\}", out, re.S)
            return json.loads(m.group(0)) if m else {"urteil": "unklar", "grund": out[:200]}
        except Exception as e:          # noqa: BLE001
            if attempt == 3:
                return {"urteil": "fehler", "grund": str(e)[:200]}
            time.sleep(10 * (attempt + 1))


def richter(d: Path, n: int, seed: int = 7) -> dict:
    """Stichprobe aus «mittel» und «schwach» mit Kennungsurteil (damit messbar), dazu Paare ohne Kennung."""
    cards, _ = load(d)
    by = {c["p"]: c for c in cards}
    rows = _rows(d)
    rnd = random.Random(seed)
    zone = [r for r in rows if r["stufe"] in ("mittel", "schwach") and r["name"] >= 0.88]
    checked = [r for r in zone if r["kennung"]]
    ja = [r for r in checked if r["kennung"] == "ja"]
    nein = [r for r in checked if r["kennung"] == "nein"]
    sample = rnd.sample(ja, min(n // 2, len(ja))) + rnd.sample(nein, min(n // 2, len(nein)))
    out, conf = [], Counter()
    for r in sample:
        res = ask(PROMPT.format(ha=holding(r["a"]), hb=holding(r["b"]), a=card_text(by[r["a"]]), b=card_text(by[r["b"]])))
        r = {**r, "richter": res.get("urteil"), "grund": res.get("grund")}
        out.append(r)
        conf[(r["kennung"], r["richter"])] += 1
    (d / "richter.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out), encoding="utf-8")
    said_same = conf[("ja", "gleich")] + conf[("nein", "gleich")]
    rep = {"stichprobe": len(out), "matrix": {f"{k[0]}→{k[1]}": v for k, v in sorted(conf.items())},
           "praezision_gleich": round(conf[("ja", "gleich")] / said_same, 3) if said_same else None,
           "recall_gleich": round(conf[("ja", "gleich")] / max(1, sum(v for k, v in conf.items() if k[0] == "ja")), 3)}
    (d / "richter.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


def lesen(d: Path, n: int, seed: int = 11) -> None:
    """Paare ohne Kennungsurteil je Stufe, zum Lesen von Hand: ``lesen.tsv``."""
    cards, _ = load(d)
    by = {c["p"]: c for c in cards}
    rnd = random.Random(seed)
    rows = [r for r in _rows(d) if not r["kennung"]]
    with (d / "lesen.tsv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["stufe", "a", "b", "karte_a", "karte_b", "name", "urteil"])
        for g in ("stark", "mittel", "schwach"):
            sel = [r for r in rows if r["stufe"] == g]
            for r in rnd.sample(sel, min(n, len(sel))):
                w.writerow([g, r["a"], r["b"], card_text(by[r["a"]]), card_text(by[r["b"]]), r["name"], ""])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("ids", "stufen", "richter", "lesen"))
    ap.add_argument("--endpoint", default="http://127.0.0.1:7019/")
    ap.add_argument("--dir", type=Path, required=True)
    ap.add_argument("--n", type=int, default=100)
    a = ap.parse_args(argv)
    if a.cmd == "ids":
        fetch_ids(a.endpoint, a.dir)
    elif a.cmd == "stufen":
        print(json.dumps(stufen(a.dir), ensure_ascii=False, indent=1))
    elif a.cmd == "richter":
        print(json.dumps(richter(a.dir, a.n), ensure_ascii=False, indent=1))
    else:
        lesen(a.dir, a.n)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
