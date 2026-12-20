"""Namen falten und vergleichen.

``fold`` ist die Faltung von vernetzte-vormoderne (``vv.common.fold``): klein, ohne Diakritika, die
historischen Varianten zusammengelegt (ſ/s, v/u, y/i, j/i, w/u, th/t, ck/k, …). ``variants`` macht aus
einem Registernamen die Formen, die verglichen werden: «Aberli, Hans Reinhart (Eberli)» →
«hans reinhart aberli», «hans reinhart eberli». ``similarity`` ist das Maximum über die Paare der
Varianten, mit rapidfuzz ``token_sort_ratio`` (Reihenfolge der Wörter egal), 0–1.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from rapidfuzz import fuzz

_PAIRS = (("tz", "z"), ("th", "t"), ("ck", "k"), ("dt", "t"), ("ph", "f"), ("y", "i"), ("j", "i"),
          ("v", "u"), ("w", "u"), ("z", "s"), ("c", "k"))
#: Wörter, die keinen Namen tragen
STOP = {"von", "vom", "de", "der", "die", "das", "zum", "zur", "in", "im", "am", "an", "und", "genannt", "gen",
        "herr", "her", "frau", "meister", "junker", "ritter", "sankt", "st", "le", "la", "du", "des", "di", "da"}


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").replace("ſ", "s").replace("ß", "ss"))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z ]+", " ", s)
    for a, b in _PAIRS:
        s = s.replace(a, b)
    s = re.sub(r"(.)\1+", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


_STOP = {fold(w) for w in STOP}


def _one(name: str) -> list[str]:
    name = name or ""
    out = []
    inner = re.findall(r"\(([^)]*)\)", name)
    base = re.sub(r"\([^)]*\)", " ", name)
    if "," in base:
        head, tail = base.split(",", 1)
        base = f"{tail} {head}"
    out.append(base)
    for alt in inner:                      # «Aberli (Eberli)»: die Klammer als andere Form des Nachnamens
        if alt.strip() and len(alt.split()) == 1:
            toks = base.split()
            if toks:
                out.append(" ".join(toks[:-1] + [alt]))
    return out


def variants(names: Iterable[str]) -> set[str]:
    out = set()
    for n in names:
        for v in _one(n):
            f = " ".join(t for t in fold(v).split() if t not in _STOP)
            if f:
                out.add(f)
    return out


#: Ein gleicher Vorname darf keinen Nachnamen tragen: «Martin Bucer» ≠ «Martin Luther».
SURNAME_MIN = 0.75


def _surname_sim(x: str, y: str) -> float:
    """Die Nachnamen beider Formen: das letzte Wort, oder irgendein Wort der anderen Form
    («Peter Imhag» / «Hag Peter» nach dem Umstellen); 0–1."""
    sx, sy = x.split()[-1], y.split()[-1]
    best = fuzz.ratio(sx, sy) / 100
    for t in y.split():
        best = max(best, fuzz.ratio(sx, t) / 100 if len(t) > 2 else 0)
    for t in x.split():
        best = max(best, fuzz.ratio(t, sy) / 100 if len(t) > 2 else 0)
    return best


def similarity(a: set[str], b: set[str]) -> float:
    """Ähnlichkeit der Formen (Wortreihenfolge egal), aber 0, wo die Nachnamen nicht zusammenpassen."""
    best = 0.0
    for x in a:
        for y in b:
            s = fuzz.token_sort_ratio(x, y) / 100
            if s > best and (len(x.split()) < 2 or len(y.split()) < 2 or _surname_sim(x, y) >= SURNAME_MIN):
                best = s
    return best


def surname_key(v: str) -> str:
    """Der Nachname als Schlüssel (letztes Wort der gefalteten Form, ohne Endung -s/-en, solange drei
    Buchstaben bleiben: «hos» aus Hotz bleibt «hos»)."""
    toks = v.split()
    if not toks:
        return ""
    cut = re.sub(r"(en|s)$", "", toks[-1])
    return cut if len(cut) >= 3 else toks[-1]


def informative(vs: set[str]) -> bool:
    """Ein Name mit mindestens zwei Wörtern. «Hans» allein trägt keine Zuordnung."""
    return any(len(v.split()) >= 2 for v in vs)


def card_variants(label: str, forms) -> set[str]:
    """Die Varianten einer Registerperson ohne Teilformen der Bezeichnung: SSRQ und MLS führen den Vornamen
    allein als Namensform («Johann Jakob» zu «Johann Jakob Wick»), und der träfe sonst jeden Johann Jakob."""
    lab = variants([label])
    lab_tokens = set(" ".join(lab).split())
    out = set(lab)
    for f in forms or []:
        for v in variants([f]):
            toks = v.split()
            if lab_tokens and set(toks) < lab_tokens:
                continue
            if len(toks) < 2 and lab:
                continue
            out.add(v)
    return out or variants(list(forms or []))
