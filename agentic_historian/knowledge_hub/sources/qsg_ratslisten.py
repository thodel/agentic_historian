"""qsg_ratslisten.py — die Zürcher Ratslisten 1473–1491 (QSG NF II/2, Nr. 1) als Liste im Graphen.

    python -m knowledge_hub.sources.qsg_ratslisten --tei B.xml --out build/qsg_ratslisten.nt --validate
    python -m knowledge_hub.sources.qsg_ratslisten --fetch-register crosswalks/qsg_nf2_2_b_register.json

Proof of Concept für «Listen als Eingang» (``listen.py``). Quelle: die Neulesung der
*Quellen zur Schweizer Geschichte*, NF II/2 (Gagliardi, Dokumente zur Geschichte des
Bürgermeisters Hans Waldmann), Stück B, S. 292–318, TEI von
``thodel.github.io/qsg_print_pages/v/QSG_NF_II_2/tei/B.xml``.

**Was die Liste ist.** Für jedes Halbjahr — *Natales* (Natalrat) und *Baptistales*
(Baptistalrat) — der Bürgermeister, die Räte (*consules*, ohne Nummer) und die zwölf
Zunftmeister (*scabini*, mit der Nummer ihrer Zunft, Schlüssel in der Vorbemerkung
S. 292; «*» = neu gewählt). Der Druck setzt Räte und Zunftmeister in zwei Spalten,
die Lesung verschränkt sie Zeile für Zeile: die Nummer, nicht die Stelle, trennt sie.
1483–1485 sind auch die Räte nummeriert (Rang), 1489 steht dazwischen die Liste des
*hörnenen Rats* nach Zünften. Zeilen, die keine Regel trifft (Kommentar des
Schreibers, Archivangaben, ‹…› der Edition), gehen nicht ein und werden gezählt.

**Wie Namen auf Personen kommen.** Kandidaten sind nur die Personen, die das Register
der Edition diesem Stück zuweist (die ``persName`` des Stücks; eine Momentaufnahme mit
Seiten und Links liegt in ``crosswalks/qsg_nf2_2_b_register.json``). Verknüpft wird,
wenn Vorname und Familienname (Schreibweisen angenähert: Swend/Schwend, Röichly/
Reichli) eindeutig auf eine Registerperson passen; die Seite hebt einen Kandidaten
nur über einen anderen. Kein Vorname, nur eine Initiale, zwei gleich gute Kandidaten
→ nichts. «der elter/jung» schliesst einen Registereintrag der anderen Generation
aus. Eine Person hat je Halbjahr einen Sitz: stehen zwei Einträge desselben Halbjahrs
auf derselben Registerperson, behält nur der den Link, dessen Zunft der Registerkopf
nennt («Werder, Hans, Zunftmeister der Zimmerleute»), sonst keiner.

**Probe**, die nicht in die Verknüpfung eingeht: wo der Registerkopf eine Zunft
nennt, muss sie die Zunft des Zunftmeister-Eintrags sein (``probe_guild``).

**Graph.** Gruppen: Kleiner Rat, darin Natal- und Baptistalrat, der hörnene Rat 1489,
die Constaffel und die zwölf Zünfte. Jeder Eintrag eine Mitgliedschaft je Amtszeit
(``listen.add_list``), der Zunftmeister dazu in seiner Zunft. Zeit = die Amtszeit nach
Weihnachtsstil (``term_days``): Natalrat «1473» = 25.12.1472–24.06.1473, Baptistalrat
= 24.06.–25.12., der hörnene Rat 01.04.–24.06.1489. Anmerkungen der Edition zum Eintrag
(Laufbahn) stehen an der Mitgliedschaft. ‹…› sind gestrichene oder nachgetragene Namen: sie gehen nicht ein.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import unicodedata
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

from knowledge_hub import bestandsgraph as bg
from knowledge_hub.sources import listen
from knowledge_hub.sources._common import (
    ExportReport, git_commit, now, validate_graph, write_manifest, write_sorted_ntriples,
)

BASE = "https://thodel.github.io/qsg_print_pages"
VOLUME = "QSG_NF_II_2"
ITEM = "B"
ITEM_URL = f"{BASE}/v/{VOLUME}/d/{ITEM}.html"
TEI_URL = f"{BASE}/v/{VOLUME}/tei/{ITEM}.xml"
REGISTER = Path(__file__).resolve().parent.parent / "crosswalks" / "qsg_nf2_2_b_register.json"
LABEL = "Quellen zur Schweizer Geschichte (Neulesung qsg_print)"
DOC_LABEL = "QSG NF II/2, Nr. 1: Ratslisten von 1473–1491"
FIRST_PAGE = 292

# ── die Liste lesen ───────────────────────────────────────────────────────

#: Aus der Vorbemerkung des Herausgebers (S. 292).
GUILDS = {1: "Saffran", 2: "Meise", 3: "Schmiden", 4: "Weggen", 5: "Gerwe", 6: "Widder",
          7: "Schuhmacher", 8: "Zimmerleute", 9: "Schneider", 10: "Schiffleute",
          11: "Kämbel", 12: "Waag"}
#: Zunftüberschriften des hörnenen Rats (S. 312–315) → Zunftnummer (0 = Constaffel).
#: Gesellschaften der Handwerke stehen für ihre Zunft: die Metzger beim Widder, die
#: Grempler beim Kämbel (so auch Schnyders Register, Staatsarchiv Zürich, Ratseinsitze).
GUILD_HEADS = {"safrat": 1, "safran": 1, "winlut": 2, "schmid": 3, "pfister": 4, "gerwer": 5,
               "widder": 6, "metzger": 6, "schuchmacher": 7, "schumacher": 7, "zimberlut": 8,
               "zimmerlut": 8, "schnider": 9, "schnyder": 9, "schifflut": 10, "schiflut": 10,
               "kembel": 11, "kambel": 11, "grempler": 11, "weber": 12, "waag": 12, "constafel": 0}

SECTION = re.compile(r"^(\d{4})\.?\s*(Natales|Nates|Baptistales)\s*:", re.I)
HOERNEN = re.compile(r"^(\d{4})\.\s*April.*hörnenen Rats", re.I)
SKIP = re.compile(r"^(Ib\.|St\.-A\.|Consules:|Scabini:|Rät(e)?:|Zunftmeister:|Dis naͧch|Wiederhergestellte)", re.I)
SUB = re.compile(r"^(Die\s+)?(vier\s+)?(des\s+kle[iy]nen\s+ra\S*ts|zů?ū?gesetzten)\s*:", re.I)
NUM = re.compile(r"^(?P<flags>[*§]*)\s*(?P<no>\d{1,2})\.\s+(?P<rest>.+)$")
ARCHIVE = re.compile(r"\s*\b(Ib\.|St\.-A\.).*$")
ALT_BM = re.compile(r"^(rit+er,\s*)?(a?l+t\s+)?burgermeister$", re.I)
HEADER_ZM = re.compile(r"^(Die\s+nüwen\s+)?(zunftmeister|Scabini)\s*:$", re.I)
HEADER_ANY = re.compile(r":\s*$")
PROSE = re.compile(r"\b(sind|ist|von dem|statt|erwelt|geben|genomen|tod)\b")


def fold(s: str) -> str:
    s = s.replace("ß", "ss").replace("ů", "u").replace("ū", "u").replace("ā", "a").replace("ē", "e")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z ]", " ", s)


def read_tei(tei: str) -> tuple[list[tuple[int, str, list[str]]], dict[str, tuple[str, str]]]:
    """TEI des Stücks → Zeilen (Seite, Text, Anmerkungs-Ids) und Anmerkungen {id: (Art, Text)}."""
    notes = {m.group(2): (m.group(1), " ".join(html.unescape(re.sub(r"<[^>]+>", " ", m.group(3))).split()))
             for m in re.finditer(r'<note type="(\w+)"[^>]*xml:id="([^"]+)"[^>]*>(.*?)</note>', tei, re.S)}
    body = tei[tei.find('<div type="text">'):]
    body = re.sub(r'<div type="(apparatus|commentary|names)".*', "", body, flags=re.S)
    page, out = None, []
    for tok in re.split(r'(<pb n="\d+"/>|<lb/>|</p>)', body):
        m = re.match(r'<pb n="(\d+)"/>', tok)
        if m:
            page = int(m.group(1))
            continue
        if tok in ("<lb/>", "</p>"):
            out.append([page, "", []])
            continue
        if not out:
            out.append([page, "", []])
        out[-1][2] += re.findall(r'target="#([^"]+)"', tok)
        out[-1][1] += html.unescape(re.sub(r"<ref[^>]*>.*?</ref>\)?|<[^>]+>", " ", tok))
    lines = [(p or FIRST_PAGE, " ".join(x.split()), n) for p, x, n in out if x.strip()]
    return lines, notes


@dataclass
class Row:
    page: int
    year: int
    half: str              # natales | baptistales | hoernen
    role: str              # buergermeister | rat | zunftmeister | kleiner_rat | zugesetzt | constaffel
    guild: Optional[str]
    name: str
    raw: str
    new: bool = False
    herr: bool = False
    ritter: bool = False
    marker: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def term(self) -> str:
        return f"{self.year} {self.half}"


def clean_name(text: str) -> tuple[str, dict]:
    flags = {"new": "*" in text, "marker": "§" if "§" in text else ""}
    t = text.replace("*", "").replace("§", "").strip(" ,.")
    t = re.sub(r"\s*,\s*", ", ", t)
    flags["herr"] = bool(re.match(r"^(Herr?|Her)\s", t))
    t = re.sub(r"^(Herr?|Her)\s+", "", t)
    flags["ritter"] = bool(re.search(r",?\s*rit+er\b", t))
    t = re.sub(r",?\s*rit+er\b", "", t)
    t = re.sub(r",?\s*burgermeister\b", "", t, flags=re.I)
    t = re.sub(r"\s*-\s+", "", t)          # «Schwartz - murer» → «Schwartzmurer»
    return t.strip(" ,."), flags


def split_columns(text: str) -> list[str]:
    """«Jo. Vinck 3. Jo. Röichly» → zwei Teile: die Nummer beginnt die zweite Spalte."""
    out = []
    for p in (x.strip() for x in text.split("|") if x.strip()):
        m = re.search(r"\s(?=[*§]*\d{1,2}\.\s)", p)
        out += [p[:m.start()].strip(), p[m.start():].strip()] if m and m.start() > 0 else [p]
    return out


def _sections(lines):
    cur, out = None, []
    for p, text, notes in lines:
        m = SECTION.match(text)
        if m:
            cur = [int(m.group(1)), "natales" if m.group(2).lower().startswith("nat") else "baptistales", []]
            out.append(cur)
            continue
        m = HOERNEN.match(text)
        if m:
            cur = [int(m.group(1)), "hoernen", []]
            out.append(cur)
            continue
        if cur is not None:
            cur[2].append((p, text, notes))
    return out


def parse(lines) -> tuple[list[Row], Counter]:
    rows: list[Row] = []
    dropped: Counter = Counter()

    def add(p, year, half, role, part, notes, guild=None):
        name, fl = clean_name(part)
        if not name:
            dropped["leerer Name"] += 1
            return None
        r = Row(p, year, half, role, guild, name, part, notes=list(notes), **fl)
        rows.append(r)
        return r

    def continue_row(r, part):
        """«ritter, alt burgermeister», «murur», «Knonow»: gehört zum Eintrag davor."""
        if r is None:
            return False
        if ALT_BM.match(part):
            if not re.search(r"a?l+t\b", part) and not re.search(r",\s*a?l+t$", r.name):
                return False
            r.marker = (r.marker + " alt-burgermeister").strip()
            r.ritter = r.ritter or part.lower().startswith("rit")
            r.name = re.sub(r",?\s*a?l+t$", "", r.name).strip(" ,")
            return True
        if re.fullmatch(r"rit+er\.?", part):
            r.ritter = True
            return True
        if re.fullmatch(r"[a-zäöüůA-ZÄÖÜŮ][\wäöüů]*", part) and (r.raw.rstrip().endswith(("-", "von")) or part[0].islower()):
            r.name = re.sub(r"\s*-$", "", r.name) + ("" if r.name.endswith("-") or part[0].islower() else " ") + part
            r.name = r.name.replace("- ", "").replace(" -", "")
            return True
        return False

    for year, half, sec in _sections(lines):
        if half == "hoernen":
            guild_no, prev_guild, sub, seen = None, None, None, set()
            for i, (p, text, notes) in enumerate(sec):
                if SKIP.match(text):
                    continue
                # Zunftüberschrift: mit Punkt («Metzger.»), oder ohne, wenn gleich ein
                # Block folgt («Schůmacher» / «Die vier des kleinen raͧts:»). «Wēber»
                # ohne Punkt und ohne Block ist ein Name (bei den Pfistern).
                head = fold(text.rstrip(".")).strip()
                follows = i + 1 < len(sec) and bool(SUB.match(sec[i + 1][1]))
                if head in GUILD_HEADS and (text.endswith(".") or follows):
                    prev_guild, guild_no, sub, seen = guild_no, GUILD_HEADS[head], None, set()
                    continue
                if SUB.match(text) or text.endswith(":") and re.search(r"gesetzt", text):
                    sub = "zugesetzt" if re.search(r"gesetzt", text) else "kleiner_rat"
                    # Derselbe Block ein zweites Mal unter einer Überschrift: zweispaltiger
                    # Druck (S. 312, Constaffel neben Saffran), er gehört zur Nachbarspalte;
                    # die nächste Wiederholung führt zurück. Es zählen nur die Blöcke der
                    # Liste («Die vier zůgesetzten:»), nicht «Us dem grosen rāt zūgesetzt:».
                    if SUB.match(text):
                        if sub in seen and prev_guild is not None:
                            guild_no, prev_guild, seen = prev_guild, guild_no, set()
                        seen.add(sub)
                    continue
                if text.startswith("<"):            # ‹…›: gestrichen oder nachgetragen (Textkritik)
                    dropped["hörnener Rat: ‹…› gestrichen/nachgetragen"] += 1
                    continue
                # «Meister Niclas Metzger us dem / grosen rät»: der Zusatz ist ein Merkmal
                from_great = re.search(r"\s+us\s+dem\b.*$", text)
                name = text[:from_great.start()] if from_great else text
                first = name.lstrip("§*")[:1]
                if len(name.split()) > 4 or not first.isalpha() or not first.isupper() or ARCHIVE.match(name):
                    dropped["hörnener Rat: Kommentar"] += 1
                    continue
                role = sub or ("constaffel" if guild_no == 0 else "kleiner_rat")
                r = add(p, year, half, role, name, notes,
                        guild="Constaffel" if guild_no == 0 else GUILDS.get(guild_no))
                if r and from_great:
                    r.marker = (r.marker + " aus-dem-grossen-rat").strip()
            continue
        texts = [ARCHIVE.sub("", t).strip() for _, t, _ in sec]
        # Nummerierte Räte (1483–1485 Baptistales): die erste Namenszeile nach dem
        # Bürgermeister beginnt mit «1.». Sonst tragen nur die Zunftmeister Nummern.
        numbered = next((bool(re.match(r"^[*§]*1\.\s", t)) for t in texts
                         if t and not SKIP.match(t) and "burgermeister" not in t.lower()
                         and not HEADER_ANY.search(t)), False)
        state, last_no, last_rat = "rat", 0, None
        for (p, _raw, notes), text in zip(sec, texts):
            if not text or SKIP.match(text) and not HEADER_ZM.match(text):
                continue
            if HEADER_ZM.match(text):
                state = "zm"
                continue
            if re.match(r"^Die\s+nüwen\s+rät", text) or HEADER_ANY.search(text) and len(text.split()) <= 4:
                continue
            parts = split_columns(text)
            for k, part in enumerate(parts):
                m = NUM.match(part)
                if part.endswith(":"):          # Spaltenkopf «Der zunftmeister namen:»
                    if re.search(r"zunftmeister", part, re.I):
                        state = "zm"
                    continue
                if ALT_BM.match(part) and continue_row(last_rat, part):
                    continue
                if "burgermeister" in part.lower() and not ALT_BM.match(part) and not re.search(r"\ba?l+t\b", part):
                    add(p, year, half, "buergermeister", part, notes)
                    continue
                if not numbered:
                    if m:
                        no = int(m.group("no"))
                        if no not in GUILDS:
                            dropped["Zunftnummer ausserhalb 1–12"] += 1
                            continue
                        add(p, year, half, "zunftmeister", m.group("flags") + m.group("rest"), notes, guild=GUILDS[no])
                    elif continue_row(last_rat, part):
                        pass
                    elif PROSE.search(part) or len(part.split()) > 7:
                        dropped["keine Namenszeile"] += 1
                    else:
                        last_rat = add(p, year, half, "rat", part, notes)
                    continue
                if m:
                    no = int(m.group("no"))
                    if len(parts) == 2:
                        role = "rat" if k == 0 else "zunftmeister"
                    else:
                        if state == "rat" and no <= last_no:
                            state = "zm"
                        role = "rat" if state == "rat" else "zunftmeister"
                    if role == "rat":
                        last_no = no
                        last_rat = add(p, year, half, "rat", m.group("flags") + m.group("rest"), notes)
                        if last_rat:
                            last_rat.marker = (last_rat.marker + f" rang-{no}").strip()
                    elif no in GUILDS:
                        add(p, year, half, "zunftmeister", m.group("flags") + m.group("rest"), notes, guild=GUILDS[no])
                    else:
                        dropped["Zunftnummer ausserhalb 1–12"] += 1
                elif not continue_row(last_rat, part):
                    dropped["nummerierter Abschnitt: Zeile ohne Nummer"] += 1
    return rows, dropped


# ── Namen → Registerpersonen ──────────────────────────────────────────────

FORENAMES = {
    "johans": "hans", "johanns": "hans", "johanss": "hans", "jo": "hans", "hans": "hans", "hanns": "hans",
    "johann": "hans", "joh": "hans", "johannes": "hans", "hensli": "hans",
    "cunrat": "konrad", "cunratt": "konrad", "cunrad": "konrad", "conrad": "konrad", "conrat": "konrad",
    "konrad": "konrad", "konr": "konrad",
    "rudolff": "rudolf", "rudolf": "rudolf", "rud": "rudolf",
    "niclaus": "niklaus", "niclas": "niklaus", "niklaus": "niklaus", "klas": "niklaus", "clas": "niklaus",
    "klawi": "niklaus",
    "jacob": "jakob", "jakob": "jakob", "jak": "jakob",
    "petter": "peter", "peter": "peter",
    "lienhart": "lienhard", "liennhart": "lienhard", "lienhard": "lienhard", "leonhard": "lienhard",
    "jorg": "jorg", "jerg": "jorg", "georg": "jorg",
    "thoman": "thomas", "thomas": "thomas",
    "lasarus": "lazarus", "lassarus": "lazarus", "lazarus": "lazarus",
    "gerolt": "gerold", "gerold": "gerold",
    "matys": "mathias", "mathias": "mathias", "matthias": "mathias",
    "bastion": "sebastian", "bastian": "sebastian", "sebastian": "sebastian",
    "tony": "anton", "toni": "anton", "anton": "anton",
    "wignand": "wignand", "winant": "wignand", "wigand": "wignand",
    "eberhart": "eberhard", "eberhartt": "eberhard", "eberhard": "eberhard",
    "fridly": "friedrich", "fridlin": "friedrich", "fridli": "friedrich", "friedrich": "friedrich",
    "heiny": "heini", "heini": "heini", "heinrich": "heinrich",
    "marx": "marx", "markus": "marx", "caspar": "kaspar", "kaspar": "kaspar",
    "erhart": "erhard", "erhard": "erhard", "herman": "hermann", "hermann": "hermann",
    "bernhart": "bernhard", "burkhart": "burkhard", "burkhardt": "burkhard",
    "hartman": "hartmann", "michel": "michael", "uly": "ulrich", "ulrich": "ulrich",
}

#: Zunftnamen in den Registerköpfen («Zunftmeister der Gerber») → Zunft der Liste.
HEAD_GUILDS = {"saffran": "Saffran", "safran": "Saffran", "meise": "Meise", "wirte": "Meise",
               "schmid": "Schmiden", "weggen": "Weggen", "pfister": "Weggen", "bäcker": "Weggen",
               "gerber": "Gerwe", "gerwe": "Gerwe", "widder": "Widder", "metzger": "Widder",
               "schuhmacher": "Schuhmacher", "schuster": "Schuhmacher", "zimmerleute": "Zimmerleute",
               "schneider": "Schneider", "schiffleute": "Schiffleute", "fischer": "Schiffleute",
               "kämbel": "Kämbel", "kämmel": "Kämbel", "gremp": "Kämbel", "waag": "Waag", "weber": "Waag"}


def surname_key(s: str) -> str:
    """Schreibweisen der Familiennamen einander annähern (Swend/Schwend, Röichly/Reichli)."""
    s = fold(s).replace(" ", "")
    s = re.sub(r"^sw", "schw", s)
    s = s.replace("y", "i").replace("ph", "f").replace("tz", "z").replace("ck", "k").replace("dt", "t")
    s = s.replace("ae", "e").replace("oe", "e").replace("oi", "ei").replace("ei", "e")
    s = re.sub(r"(.)\1+", r"\1", s)
    return re.sub(r"lin$", "li", s)


def split_name(name: str) -> tuple[str, str]:
    """«Johans Meyer von Knonow» → (hans, Meyer von Knonow); «Goman» → ("", Goman); «F. Swarzmurer» → (f., …)."""
    t = re.sub(r",.*$", "", name)
    t = re.sub(r"\s+der\s+(elter|alt|jung|jünger|lang)\b.*$", "", t)
    t = re.sub(r"^Meister\s+", "", t)
    words = t.replace(".", ". ").split()
    if not words:
        return "", ""
    fn = fold(words[0]).strip()
    if len(words) > 1 and words[1].lower() not in ("von", "vom", "zum", "zur"):
        if re.fullmatch(r"[A-ZÄÖÜ]\.", words[0]) and fn != "jo":
            return fn[0] + ".", " ".join(words[1:])
        return FORENAMES.get(fn, fn), " ".join(words[1:])
    if len(words) > 2:
        return FORENAMES.get(fn, fn), " ".join(words[1:])
    return "", t


def split_register(label: str) -> tuple[str, str]:
    """«Waldmann, Hans» → (hans, Waldmann); «Cappel, Jörg v» → (jorg, von Cappel)."""
    if "," not in label:
        return "", label
    sur, fn = [x.strip() for x in label.split(",", 1)]
    sur = re.sub(r"\s+b\.\s.*$", "", sur)
    m = re.match(r"^(\S+)\s+(von|vom|zum|zur|v|in der)$", fn)
    if m:
        fn, sur = m.group(1), f"{'von' if m.group(2) == 'v' else m.group(2)} {sur}"
    f = fold(fn.split()[0]).strip() if fn else ""
    return FORENAMES.get(f, f), sur


def head_guild(heads: list[str]) -> Optional[str]:
    for h in heads:
        m = re.search(r"Zunftmeister\s+(?:der|zur|zum|zu)\s+(\w+)", h)
        if m:
            w = m.group(1).lower()
            for k, v in HEAD_GUILDS.items():
                if w.startswith(k[:5]):
                    return v
    return None


def generation(text: str) -> str:
    if re.search(r"\bd\.\s?ä\b|\bder\s+(elter|alt)\b|\bd\.\s?ält", text):
        return "ä"
    if re.search(r"\bd\.\s?j|\bder\s+(jung|jünger)\b", text):
        return "j"
    return ""


def similarity(a: str, b: str) -> float:
    ka, kb = surname_key(a), surname_key(b)
    if not ka or not kb:
        return 0.0
    r = SequenceMatcher(None, ka, kb).ratio()
    if ka.startswith(kb) or kb.startswith(ka):      # «Meyer von Knonow» gegen «Meyer»
        r = max(r, 0.9)
    return r


@dataclass
class Link:
    status: str                          # verknüpft | kein Kandidat | mehrdeutig | nur Familienname oder Initiale | zwei Sitze im selben Halbjahr
    key: Optional[str] = None
    evidence: str = ""


def link(rows: list[Row], register: list[dict]) -> tuple[list[Link], Counter]:
    reg = []
    for r in register:
        fn, sur = split_register(r["label"])
        reg.append({**r, "fn": fn, "sur": sur, "pageset": set(r["pages"]),
                    "gen": generation(" ".join([r["label"]] + r["heads"][:1])),
                    "guild_head": head_guild(r["heads"])})
    out: list[Link] = []
    for row in rows:
        fn, sur = split_name(row.name)
        g = generation(row.name)
        cands = []
        for r in reg:
            s = similarity(sur, r["sur"])
            if s < 0.8:
                continue
            if fn and r["fn"] and fn != r["fn"] and {fn, r["fn"]} != {"heini", "heinrich"} \
                    and not (fn.endswith(".") and r["fn"].startswith(fn[0])):
                continue
            if g and r["gen"] and g != r["gen"]:
                continue
            on_page = bool({row.page - 1, row.page, row.page + 1} & r["pageset"])
            cands.append((round(s + (0.5 if on_page else 0) + (0.2 if fn == r["fn"] else 0), 3), on_page, r["key"]))
        cands.sort(reverse=True)
        if not cands:
            out.append(Link("kein Kandidat"))
        elif not fn or fn.endswith("."):
            out.append(Link("nur Familienname oder Initiale"))
        elif len(cands) > 1 and cands[0][0] - cands[1][0] < 0.1:
            out.append(Link("mehrdeutig"))
        else:
            out.append(Link("verknüpft", cands[0][2],
                            "Name + Seite" if cands[0][1] else "Name im Register des Stücks"))
    # Ein Sitz je Person und Halbjahr: Doppelbelegung löst nur die Zunft im Registerkopf.
    heads = {r["key"]: r["guild_head"] for r in reg}
    by_term = defaultdict(list)
    for row, lk in zip(rows, out):
        if lk.key:
            by_term[(row.term, lk.key)].append((row, lk))
    for (_, k), xs in by_term.items():
        if len(xs) < 2:
            continue
        keep = [lk for row, lk in xs if heads[k] and row.role == "zunftmeister" and row.guild == heads[k]]
        for _row, lk in xs:
            if len(keep) == 1 and lk is keep[0]:
                lk.evidence += " + Zunft im Registerkopf"
            else:
                lk.status, lk.key, lk.evidence = "zwei Sitze im selben Halbjahr", None, ""
    probe: Counter = Counter()
    for row, lk in zip(rows, out):
        if lk.key and row.role == "zunftmeister" and heads[lk.key]:
            probe["stimmt" if heads[lk.key] == row.guild else "weicht ab"] += 1
    return out, probe


# ── Register der Edition (Momentaufnahme) ────────────────────────────────

def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "agentic-historian-kg"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def fetch_register(tei: str, base: str = BASE, volume: str = VOLUME) -> list[dict]:
    """Die Registerpersonen des Stücks mit Kopfzeilen, Seiten im Band und Links
    — aus dem gemeinsamen Register der Neulesung (``g/idx.json`` + ``g/data/<x>.json``)."""
    names = tei[tei.find('<div type="names">'):]
    persons = re.findall(r'<persName key="([^"]+)" ref="([^"]+)"(?: cert="([^"]+)")?>(.*?)</persName>', names, re.S)
    idx = json.loads(_get(f"{base}/g/idx.json"))
    shard_of = {r[0]: r[3] for r in idx["rows"]}
    shards: dict[str, dict] = {}
    out = []
    for key, ref, cert, label in persons:
        s = shard_of[key]
        if s not in shards:
            shards[s] = json.loads(_get(f"{base}/g/data/{s}.json"))
        occ = shards[s][key][0]
        pages = set()
        for _vol, _reg, _pdf, _head, refs, subs in occ:
            for text, href in refs + [r for sub in subs for r in sub[1]]:
                m = re.match(r"(\d+)", text)
                if f"{volume}/" in href and m:
                    pages.add(int(m.group(1)))
        out.append({"key": key, "label": " ".join(label.split()), "cert": cert or "",
                    "heads": [o[3] for o in occ], "pages": sorted(pages), "links": ref.split()[1:]})
    return out


def load_register(path: Path = REGISTER) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["persons"]


# ── Graph ─────────────────────────────────────────────────────────────────

ROLE = {"buergermeister": "Bürgermeister", "rat": "Ratsherr", "zunftmeister": "Zunftmeister",
        "kleiner_rat": "Ratsherr", "constaffel": "Ratsherr", "zugesetzt": "Zugesetzter"}
HALF_GROUP = {"natales": "zh-natalrat", "baptistales": "zh-baptistalrat", "hoernen": "zh-hoernener-rat-1489"}
HALF_LABEL = {"natales": "Natalhalbjahr", "baptistales": "Baptistalhalbjahr", "hoernen": "hörnener Rat"}
SAME_AS = ("hls-dhs-dss.ch/de/articles/", "www.wikidata.org/entity/", "d-nb.info/gnd/")


#: Der hörnene Rat: Liste «1489. April—Mai», abgelöst von der wiederhergestellten
#: Regierung an Johannis 1489 (Baptistales).
HOERNEN_DAYS = ("1489-04-01", "1489-06-24")


def term_days(row: Row) -> tuple[str, str]:
    """Die Amtszeit nach Weihnachtsstil (Entscheid 20.12.2026): der Natalrat «Y»
    sitzt von Weihnachten Y−1 bis Johannis Y, der Baptistalrat von Johannis bis
    Weihnachten Y. Die Grenztage stehen in beiden Hälften: Begin of the begin
    und End of the end sind die äussersten Grenzen."""
    if row.half == "natales":
        return f"{row.year - 1:04d}-12-25", f"{row.year:04d}-06-24"
    if row.half == "baptistales":
        return f"{row.year:04d}-06-24", f"{row.year:04d}-12-25"
    return HOERNEN_DAYS


def groups() -> dict[str, listen.ListGroup]:
    gs = [listen.ListGroup("zh-kleiner-rat", "Kleiner Rat der Stadt Zürich", "Rat"),
          listen.ListGroup("zh-natalrat", "Natalrat (Zürich)", "Rat", part_of="zh-kleiner-rat"),
          listen.ListGroup("zh-baptistalrat", "Baptistalrat (Zürich)", "Rat", part_of="zh-kleiner-rat"),
          listen.ListGroup("zh-hoernener-rat-1489", "Hörnener Rat (Zürich, 1489)", "Rat"),
          listen.ListGroup("zh-constaffel", "Constaffel (Zürich)", "Gesellschaft")]
    gs += [listen.ListGroup(f"zh-zunft-{bg.slug(n)}", f"Zunft {n} (Zürich)", "Zunft") for n in GUILDS.values()]
    return {g.key: g for g in gs}


def register_url(key: str) -> str:
    """Die Adresse eines Eintrags im gemeinsamen Register der Neulesung («g/#pefbe3421»):
    die Kennung, über die andere Bestände (Schnyders Ratseinsitze) dieselbe Person finden."""
    return f"{BASE}/g/#{key}"


def guild_group(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    return "zh-constaffel" if name == "Constaffel" else f"zh-zunft-{bg.slug(name)}"


def list_person_keys(rows: list[Row], links: list[Link]) -> list[Optional[str]]:
    """Schlüssel der Personen, die nur aus der Liste kommen: gleicher Name (angenähert)
    in derselben Liste = dieselbe Person; ohne Vornamen zählt die Zunft mit. Hätte so
    eine Person zwei Sitze im selben Halbjahr, wird sie nach Rolle und Zunft geteilt."""
    keys: list[Optional[str]] = []
    for row, lk in zip(rows, links):
        if lk.key:
            keys.append(None)
            continue
        fn, sur = split_name(row.name)
        k = "-".join(x for x in (fn.rstrip("."), surname_key(sur), generation(row.name)) if x)
        if not fn or fn.endswith("."):
            k += f"-{bg.slug(row.guild or row.role)}"
        keys.append(f"liste-nf2-2-b-{k}")
    seats = Counter((row.term, k) for row, k in zip(rows, keys) if k)
    split = {k for (_, k), n in seats.items() if n > 1}
    return [f"{k}-{bg.slug(row.role)}-{bg.slug(row.guild or '')}".rstrip("-") if k in split else k
            for row, k in zip(rows, keys)]


def assemble(rows: list[Row], links: list[Link], register: list[dict],
             notes: dict[str, tuple[str, str]]) -> tuple[list[listen.ListEntry], dict[str, listen.ListPerson]]:
    reg = {r["key"]: r for r in register}
    persons: dict[str, listen.ListPerson] = {}
    entries = []
    for row, lk, local in zip(rows, links, list_person_keys(rows, links)):
        if lk.key:
            r = reg[lk.key]
            pkey = lk.key
            if pkey not in persons:
                persons[pkey] = listen.ListPerson(
                    pkey, r["label"], True,
                    same_as=[register_url(pkey)] + sorted(u for u in r["links"] if any(s in u for s in SAME_AS)),
                    notes=[f"Register der QSG: {h}" for h in r["heads"]]
                    + [f"Verknüpft über das gemeinsame Register der Neulesung (Stufe «{r['cert']}»)"
                       for _ in [1] if r["links"]])
        else:
            pkey = local
            if pkey not in persons:
                persons[pkey] = listen.ListPerson(
                    pkey, row.name, False,
                    notes=["Nur aus der Liste QSG NF II/2 Nr. 1: gleiche Namen der Liste zusammengefasst, "
                           f"kein Registereintrag ({lk.status})"])
        persons[pkey].names[row.name] += 1
        flags = tuple(f for f, on in (("neu gewählt", row.new), ("Herr", row.herr), ("Ritter", row.ritter)) if on)
        flags += tuple(m.replace("rang-", "Rang ").replace("alt-burgermeister", "alt Bürgermeister")
                       .replace("aus-dem-grossen-rat", "aus dem Grossen Rat")
                       for m in row.marker.split() if m != "§")
        flags += (("§ in der Liste 1489",) if "§" in row.marker else ())
        if lk.key:
            flags += (f"Zuordnung: {lk.evidence}",)
        ed = [f"{'Textkritik' if notes[n][0] == 'apparatus' else 'Anm. der Edition'}: {notes[n][1]}"
              for n in row.notes if n in notes]
        entries.append(listen.ListEntry(
            section=f"{row.year} {HALF_LABEL[row.half]}", group=HALF_GROUP[row.half], role=ROLE[row.role],
            name=row.name, person=pkey, begin=term_days(row)[0], end=term_days(row)[1], page=row.page,
            subgroup=guild_group(row.guild) if row.role != "buergermeister" else None,
            flags=flags, note=" | ".join(ed) or None))
    for p in persons.values():
        if not p.linked:
            p.label = p.names.most_common(1)[0][0]
    return entries, persons


def export(tei_path: str, out: Path, *, register_path: Path = REGISTER, validate: bool = False,
           shacl: bool = False, commit: Optional[str] = None) -> ExportReport:
    t0 = time.monotonic()
    tei = _get(tei_path).decode("utf-8") if tei_path.startswith("http") else Path(tei_path).read_text(encoding="utf-8")
    snap = json.loads(register_path.read_text(encoding="utf-8"))
    rep = ExportReport(source="qsg-ratslisten", built_at=now(), db=tei_path, destination=str(out),
                       commit=commit or git_commit())
    lines, notes = read_tei(tei)
    rows, dropped = parse(lines)
    links, probe = link(rows, snap["persons"])
    entries, persons = assemble(rows, links, snap["persons"], notes)
    b = bg.Build(bg.Dataset("qsg", LABEL, f"TEI {VOLUME}/{ITEM}.xml; Register-Stand {snap['fetched']}", uri=BASE))
    doc = b.document(f"{VOLUME}-{ITEM}", DOC_LABEL, same_as=[ITEM_URL], begin=1473, end=1491)
    counts = listen.add_list(b, doc, entries, persons, groups())
    status = Counter(lk.status for lk in links)
    counts.update({"rows": len(rows), "sections": len({r.term for r in rows}), "linked": status["verknüpft"]})
    counts.update({f"probe_guild_{k}": v for k, v in probe.items()})
    b.activity("QSG-Ratslisten-Export", commit=rep.commit or None, started=rep.built_at, ended=now())
    rep.counts = dict(counts)
    rep.withheld = {**{f"line: {k}": v for k, v in dropped.items()},
                    **{f"link: {k}": v for k, v in status.items() if k != "verknüpft"}}
    if validate:
        rep.validation = validate_graph(b.g, shacl=shacl)
    rep.triples = write_sorted_ntriples(b.g, out)
    rep.seconds = time.monotonic() - t0
    write_manifest(rep, out)
    return rep


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tei", default=TEI_URL, help="TEI des Stücks: Pfad oder URL")
    ap.add_argument("--out", type=Path, default=Path("build/qsg_ratslisten.nt"))
    ap.add_argument("--register", type=Path, default=REGISTER)
    ap.add_argument("--fetch-register", type=Path, metavar="OUT",
                    help="nur die Momentaufnahme des Registers neu holen und schreiben")
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--shacl", action="store_true")
    ap.add_argument("--commit", default=None, help="Commit, den der nächtliche Bau mitgibt")
    args = ap.parse_args(argv)
    if args.fetch_register:
        tei = _get(args.tei).decode("utf-8") if args.tei.startswith("http") else Path(args.tei).read_text(encoding="utf-8")
        persons = fetch_register(tei)
        args.fetch_register.write_text(json.dumps(
            {"source": f"{BASE}/g/ (Register des Stücks {VOLUME}/{ITEM})", "fetched": date.today().isoformat(),
             "persons": persons}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{len(persons)} Registerpersonen → {args.fetch_register}")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    rep = export(args.tei, args.out, register_path=args.register, validate=args.validate, shacl=args.shacl,
                 commit=args.commit)
    print(rep.render())
    return 0 if (not args.validate or rep.validation.get("ok")) else 1


if __name__ == "__main__":
    sys.exit(main())
