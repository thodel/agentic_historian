"""zh_rat.py — Der Kleine Rat von Zürich 1225–1798 (Schnyders Register) als Bestand «zhrat».

Quelle: die Excel-Tabelle «Zürcher Rat 1225 bis 1798» des Staatsarchivs des Kantons
Zürich (``Zuercher_Rat_1225_1798.xls``, Blatt «Einsitze»). Martin Leonhard hat sie im
Auftrag der Gesellschaft zur Constaffel aus dem Register von Werner Schnyder, *Die
Zürcher Ratslisten 1225–1798* (Zürich 1962), erstellt; Kommentar von Reto Weiss
(August 2003, aktualisiert Januar 2026). Beschreibung und offene Fragen in
``zh_rat.md``.

**Eingang.** Der Bau liest die Tabelle als UTF-8-TSV (``--tsv``), damit er kein
Excel-Paket braucht; ``--from-xls`` wandelt die .xls einmal um (dafür braucht es
``xlrd``, nur dort, wo umgewandelt wird). Die Kopfzeile muss genau stimmen.

**Modell** (über ``listen.add_list``, wie die Ratslisten der QSG):

- eine Zeile = ein ununterbrochener Einsitz in derselben Ratsrotte in derselben
  Funktion (Kommentar des Staatsarchivs) → eine ``sdh-slc:C5``-Mitgliedschaft im
  Halbjahres- bzw. Drittelsrat, mit Funktion als Typ, und eine zweite in der Zunft
  oder der Constaffel, beide mit derselben Zeit;
- die Zeit nach Weihnachtsstil wie bei den QSG-Ratslisten (Entscheid 20.12.2026):
  Natalrat ab 25.12. des Vorjahrs bis 24.06. des Austrittsjahrs, Baptistalrat
  24.06.–25.12., der hörnene Rat 01.04.–24.06.1489; die Drittelsräte vor 1336
  (Fasten-, Sommer-, Herbstrat) ganzjährig, ihr Wechseltag ist nicht angegeben;
- eine Person je ``Personen-Id`` (die Zuordnung von Schnyder und Leonhard), mit
  Lebensjahren und Beruf.

**Brücke zu den QSG-Ratslisten** (``--qsg-tei``, optional): wo Schnyders Sitz und ein
Eintrag der Liste QSG NF II/2 Nr. 1 (1473–1491) im selben Halbjahr, derselben Rolle
und mit ähnlichem Namen zusammenfallen, und das für eine Registerperson der QSG
eindeutig ist, bekommt die Person das ``owl:sameAs`` des QSG-Registers (seine Adresse
und, wo vorhanden, HLS, Wikidata, GND). Darüber fallen beide Bestände im Bot in eine
Person.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from knowledge_hub import bestandsgraph as bg
from knowledge_hub.sources import listen
from knowledge_hub.sources import qsg_ratslisten as Q
from knowledge_hub.sources._common import (
    ExportReport, git_commit, now, validate_graph, write_manifest, write_sorted_ntriples,
)

LABEL = "Zürcher Rat 1225–1798 (Staatsarchiv Zürich, nach Schnyder)"
SOURCE_URL = ("https://www.zh.ch/de/politik-staat/recherche-im-staatsarchiv/zuercher-geschichte.html")
DOC_LABEL = ("Werner Schnyder, Die Zürcher Ratslisten 1225–1798 (Zürich 1962): Register, "
             "digitalisiert von Martin Leonhard (Staatsarchiv Zürich, Excel «Zürcher Rat 1225 bis 1798»)")

HEADER = ["Personen-Id", "Familienname", "Vorname", "Geburtsjahr", "Todesjahr", "Beruf",
          "Jahr Eintritt", "Ratsperiode", "Funktion", "Zunft", "Jahr Austritt", "Seitenzahlen Schnyder"]

#: Ratsperiode der Tabelle → (Schlüssel, Gruppe, Bezeichnung im Abschnitt)
ROTTE = {"Nat.": "natales", "Nat": "natales", "Bapt.": "baptistales", "Hörnerner  Rat": "hoernen",
         "Hörnerner Rat": "hoernen", "Fastenrat": "fastenrat", "Sommerrat": "sommerrat",
         "Herbstrat": "herbstrat"}
ROTTE_GROUP = {"natales": "zh-natalrat", "baptistales": "zh-baptistalrat",
               "hoernen": "zh-hoernener-rat-1489", "fastenrat": "zh-fastenrat",
               "sommerrat": "zh-sommerrat", "herbstrat": "zh-herbstrat"}
ROTTE_LABEL = {"natales": "Natalrat", "baptistales": "Baptistalrat", "hoernen": "hörnener Rat",
               "fastenrat": "Fastenrat", "sommerrat": "Sommerrat", "herbstrat": "Herbstrat"}

#: Zunft der Tabelle → Zunft (Gruppe). Wo die Tabelle das Handwerk nennt (Kommentar:
#: «Teilweise ist das Handwerk anstelle der Zunft angegeben»), die Zunft des Handwerks.
GUILD = {"Constaffel": "Constaffel", "Saffran": "Saffran", "Meisen": "Meise", "Schmiden": "Schmiden",
         "Weggen": "Weggen", "Gerwe": "Gerwe", "Widder": "Widder", "Schuhmachern": "Schuhmacher",
         "Zimmerleuten": "Zimmerleute", "Schneidern": "Schneider", "Schiffleuten": "Schiffleute",
         "Kämbel": "Kämbel", "Waag": "Waag", "Wollenweber": "Wollenweber", "Leinenweber": "Leinenweber",
         "Grempler (Kämbel)": "Kämbel", "Gerber (Gerwe)": "Gerwe", "Metzger": "Widder",
         "Pfister": "Weggen", "Weinleute": "Meise", "Weber": "Waag", "Krämer": "Saffran"}

FUNCTION = {"": "Ratsmitglied", "Bürgermeister, angeblicher": "Bürgermeister"}

#: Rolle der QSG-Liste → Funktionen der Tabelle, die denselben Sitz meinen: zuerst die
#: gleiche Funktion, nur ohne Treffer dort die verwandte (die Liste und Schnyder teilen
#: Zunftmeister und Zunft-Ratsherren nicht immer gleich zu).
QSG_ROLE = {"buergermeister": ({"Bürgermeister"}, set()),
            "zunftmeister": ({"Zunftmeister"}, {"Ratsherr"}),
            "rat": ({"Ratsherr", "Ratsherr von freier Wahl", "Constaffelherr"}, {"Zunftmeister"}),
            "kleiner_rat": ({"Vertreter"}, set()),
            "constaffel": ({"Vertreter", "Zugesetzter"}, set()),
            "zugesetzt": ({"Zugesetzter"}, {"Vertreter"})}
PARTICLES = ("von", "vom", "zum", "zur", "am", "im", "de", "ab")
#: In der Spalte «Beruf», aber ein Vorname (Hans Balthasar Keller): kein Beruf.
NOT_OCCUPATION = {"Balthasar"}


@dataclass
class Seat:
    pid: str
    surname: str
    forename: str
    born: str
    died: str
    job: str
    begin: int
    rotte: str
    function: str
    guild_raw: str
    end: int
    pages: str

    @property
    def guild(self) -> Optional[str]:
        return GUILD.get(self.guild_raw)

    @property
    def kind(self) -> str:
        return FUNCTION.get(self.function, self.function)

    @property
    def display_surname(self) -> str:
        """«Will, von» → «von Will»; «Meyer von Knonau» bleibt."""
        a, _, b = self.surname.partition(",")
        return f"{b.strip()} {a.strip()}" if b.strip() in PARTICLES else self.surname.strip()

    @property
    def given(self) -> str:
        """«Felix, der elter» → «Felix»; der Zusatz steht in ``epithet``."""
        return self.forename.split(",")[0].strip()

    @property
    def epithet(self) -> str:
        return ", ".join(x.strip() for x in self.forename.split(",")[1:] if x.strip())

    @property
    def label(self) -> str:
        return " ".join(x for x in (self.given, self.display_surname) if x and x != "N.N.") + \
            (f", {self.epithet}" if self.epithet else "")


def from_xls(xls: Path, tsv: Path) -> int:
    import xlrd   # nur zum Umwandeln, nicht im Bau
    sh = xlrd.open_workbook(str(xls)).sheet_by_name("Einsitze")

    def cell(v):
        if isinstance(v, float):
            return str(int(v)) if v == int(v) else str(v)
        return str(v).strip()
    with tsv.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        for r in range(sh.nrows):
            w.writerow([cell(v) for v in sh.row_values(r)])
    return sh.nrows - 1


def read_tsv(path: Path) -> list[Seat]:
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f, delimiter="\t"))
    if rows[0] != HEADER:
        raise SystemExit(f"{path}: Kopfzeile weicht ab: {rows[0]}")
    out = []
    for r in rows[1:]:
        d = dict(zip(HEADER, r))
        out.append(Seat(d["Personen-Id"], d["Familienname"], d["Vorname"], d["Geburtsjahr"],
                        d["Todesjahr"], d["Beruf"], int(d["Jahr Eintritt"]), d["Ratsperiode"].strip(),
                        d["Funktion"].strip(), d["Zunft"].strip(), int(d["Jahr Austritt"]),
                        d["Seitenzahlen Schnyder"].strip().rstrip(".")))
    return out


def term_days(s: Seat) -> tuple[int | str, int | str]:
    r = ROTTE.get(s.rotte)
    if r == "natales":
        return f"{s.begin - 1:04d}-12-25", f"{s.end:04d}-06-24"
    if r == "baptistales":
        return f"{s.begin:04d}-06-24", f"{s.end:04d}-12-25"
    if r == "hoernen":
        return Q.HOERNEN_DAYS
    return s.begin, s.end


def groups() -> dict[str, listen.ListGroup]:
    gs = [listen.ListGroup("zh-kleiner-rat", "Kleiner Rat der Stadt Zürich", "Rat")]
    gs += [listen.ListGroup(ROTTE_GROUP[k], f"{ROTTE_LABEL[k][0].upper()}{ROTTE_LABEL[k][1:]} (Zürich"
                            + (", 1489)" if k == "hoernen" else ")"), "Rat",
                            part_of=None if k == "hoernen" else "zh-kleiner-rat") for k in ROTTE_GROUP]
    gs += [listen.ListGroup("zh-constaffel", "Constaffel (Zürich)", "Gesellschaft")]
    gs += [listen.ListGroup(f"zh-zunft-{bg.slug(n)}", f"Zunft {n} (Zürich)", "Zunft")
           for n in sorted(set(GUILD.values()) - {"Constaffel"})]
    return {g.key: g for g in gs}


# ── Brücke zu den QSG-Ratslisten 1473–1491 ──────────────────────────────────

def match_qsg(seats: list[Seat], tei: str, register: list[dict]) -> tuple[dict[str, str], Counter]:
    """Personen-Id → Schlüssel des QSG-Registers. Je Eintrag der Liste: Sitze Schnyders
    im selben Halbjahr und Jahr, mit passender Funktion, ähnlichem Familiennamen (≥ 0,66),
    gleichem Vornamen und ohne Widerspruch «der elter/jung»; nur ein Kandidat zählt. Eine
    Registerperson wird zugeordnet, wenn mindestens vier Fünftel ihrer Einträge auf
    dieselbe Person Schnyders fallen und keine andere Registerperson diese beansprucht."""
    lines, _ = Q.read_tei(tei)
    rows, _ = Q.parse(lines)
    links, _ = Q.link(rows, register)
    by_term: dict[tuple[int, str], list[Seat]] = defaultdict(list)
    for s in seats:
        r = ROTTE.get(s.rotte)
        if r in ("natales", "baptistales", "hoernen"):
            for y in range(max(s.begin, 1473), min(s.end, 1491) + 1):
                by_term[(y, r)].append(s)
    votes: dict[str, Counter] = defaultdict(Counter)
    stats: Counter = Counter()
    for row, lk in zip(rows, links):
        fn, sur = Q.split_name(row.name)
        fn = Q.FORENAMES.get(fn, fn)
        gen = Q.generation(row.name)
        best: list[tuple[str, float]] = []
        for functions in QSG_ROLE[row.role]:
            cand: dict[str, float] = {}
            same_guild: set[str] = set()
            for s in by_term.get((row.year, row.half), []):
                if s.function not in functions:
                    continue
                g = Q.generation(s.forename.replace(",", ""))
                if gen and g and gen != g:
                    continue
                given = Q.fold(s.given.split()[0]).strip() if s.given.split() else ""
                if fn and len(fn) > 2 and Q.FORENAMES.get(given, given) != fn:
                    continue
                sim = Q.similarity(sur, s.display_surname)
                if sim >= 0.66:
                    cand[s.pid] = max(sim, cand.get(s.pid, 0.0))
                    if row.guild and s.guild == row.guild:
                        same_guild.add(s.pid)
            if len(cand) > 1 and same_guild:          # bei mehreren entscheidet die Zunft
                cand = {k: v for k, v in cand.items() if k in same_guild}
            best = sorted(cand.items(), key=lambda kv: -kv[1])
            if best:
                break
        if len(best) > 1 and best[0][1] - best[1][1] < 0.1:
            stats["eintrag: mehrere Kandidaten"] += 1
            continue
        if not best:
            stats["eintrag: kein Sitz"] += 1
            continue
        stats["eintrag: ein Sitz"] += 1
        if lk.key:
            votes[lk.key][best[0][0]] += 1
    choice: dict[str, str] = {}
    for key, v in votes.items():
        pid, n = v.most_common(1)[0]
        if n / sum(v.values()) >= 0.8:
            choice[key] = pid
        else:
            stats["register: gespalten"] += 1
    claimed = Counter(choice.values())
    out = {}
    for key, pid in choice.items():
        if claimed[pid] > 1:
            stats["register: dieselbe Person zweimal"] += 1
        else:
            out[pid] = key
    stats["personen verbunden"] = len(out)
    return out, stats


def assemble(seats: list[Seat], bridge: dict[str, str], register: list[dict]
             ) -> tuple[list[listen.ListEntry], dict[str, listen.ListPerson], Counter]:
    reg = {r["key"]: r for r in register}
    persons: dict[str, listen.ListPerson] = {}
    entries: list[listen.ListEntry] = []
    held: Counter = Counter()
    for s in seats:
        key = f"p{s.pid}"
        if key not in persons:
            same, notes = [], [f"Personen-Id {s.pid} (Zuordnung der Namen nach Schnyder und Leonhard)"]
            if s.pid in bridge:
                r = reg[bridge[s.pid]]
                same = [Q.register_url(r["key"])] + sorted(
                    u for u in r["links"] if any(x in u for x in Q.SAME_AS))
                notes.append(f"Dieselbe Person wie im Register der QSG: {r['label']} "
                             "(Sitze der Liste QSG NF II/2 Nr. 1 decken sich mit Schnyders)")
            persons[key] = listen.ListPerson(key, s.label, s.pid in bridge, same_as=same, notes=notes)
        persons[key].names[f"{s.surname}, {s.forename}".strip(", ")] += 1
        rotte = ROTTE.get(s.rotte)
        if rotte is None:
            held["unbekannte Ratsperiode"] += 1
            continue
        guild = s.guild
        if s.guild_raw and guild is None:
            held[f"Zunft unklar: {s.guild_raw}"] += 1
        flags = [f"Schnyder S. {s.pages}"] if s.pages else []
        if s.function == "Bürgermeister, angeblicher":
            flags.append("angeblicher Bürgermeister (Schnyder)")
        if s.guild_raw and s.guild_raw != (guild or ""):
            flags.append(f"Zunft in der Tabelle: {s.guild_raw}")
        begin, end = term_days(s)
        span = f"{s.begin}" if s.begin == s.end else f"{s.begin}–{s.end}"
        entries.append(listen.ListEntry(
            section=f"{span} {ROTTE_LABEL[rotte]} {s.kind}", group=ROTTE_GROUP[rotte], role=s.kind,
            name=s.label, person=key, begin=begin, end=end, page=None,
            subgroup=Q.guild_group(guild) if guild else None, flags=tuple(flags)))
    return entries, persons, held


def export(tsv: Path, out: Path, *, qsg_tei: Optional[str] = None, validate: bool = False,
           shacl: bool = False, commit: Optional[str] = None) -> ExportReport:
    t0 = time.monotonic()
    seats = read_tsv(tsv)
    digest = hashlib.sha256(tsv.read_bytes()).hexdigest()[:12]
    rep = ExportReport(source="zhrat", built_at=now(), db=str(tsv), destination=str(out),
                       commit=commit or git_commit())
    register = json.loads(Q.REGISTER.read_text(encoding="utf-8"))["persons"]
    bridge, bstats = ({}, Counter())
    if qsg_tei:
        tei = Q._get(qsg_tei).decode("utf-8") if qsg_tei.startswith("http") \
            else Path(qsg_tei).read_text(encoding="utf-8")
        bridge, bstats = match_qsg(seats, tei, register)
    entries, persons, held = assemble(seats, bridge, register)
    b = bg.Build(bg.Dataset("zhrat", LABEL, f"{tsv.name} (sha256 {digest}), Stand Staatsarchiv Januar 2026"))
    doc = b.document("schnyder-ratslisten-1962", DOC_LABEL, begin=1225, end=1798)
    b.note(doc, f"Excel-Tabelle «Zürcher Rat 1225 bis 1798», Staatsarchiv des Kantons Zürich: {SOURCE_URL}")
    counts = listen.add_list(b, doc, entries, persons, groups())
    by_pid = {f"p{s.pid}": s for s in seats}
    for key, p in persons.items():
        s, u = by_pid[key], b.ns[f"zhrat/person/{bg.slug(key)}"]
        if s.born:
            b.birth(u, when=s.born)
            counts["births"] += 1
        if s.died:
            b.death(u, when=s.died)
            counts["deaths"] += 1
        if s.job in NOT_OCCUPATION:
            held[f"Beruf ist ein Vorname: {s.job}"] += 1
        elif s.job:
            b.occupation(u, s.job)
            counts["occupations"] += 1
    counts.update({"seats": len(seats), "persons": len(persons)})
    counts.update({f"qsg_{k}": v for k, v in bstats.items()})
    b.activity("Zürcher-Rat-Export", commit=rep.commit or None, started=rep.built_at, ended=now())
    rep.counts = dict(counts)
    rep.withheld = dict(held)
    if validate:
        rep.validation = validate_graph(b.g, shacl=shacl)
    rep.triples = write_sorted_ntriples(b.g, out)
    rep.seconds = time.monotonic() - t0
    write_manifest(rep, out)
    return rep


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tsv", type=Path, help="die Tabelle als UTF-8-TSV (siehe --from-xls)")
    ap.add_argument("--qsg-tei", default=None, help="TEI der QSG-Ratslisten für die Brücke (optional)")
    ap.add_argument("--out", type=Path, default=Path("build/zh_rat.nt"))
    ap.add_argument("--from-xls", type=Path, metavar="XLS", help="nur die .xls in --tsv umwandeln")
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--shacl", action="store_true")
    ap.add_argument("--commit", default=None, help="Commit, den der nächtliche Bau mitgibt")
    args = ap.parse_args(argv)
    if not args.tsv:
        ap.error("--tsv fehlt")
    if args.from_xls:
        print(f"{from_xls(args.from_xls, args.tsv)} Einsitze → {args.tsv}")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    rep = export(args.tsv, args.out, qsg_tei=args.qsg_tei, validate=args.validate, shacl=args.shacl,
                 commit=args.commit)
    print(rep.render())
    return 0 if (not args.validate or rep.validation.get("ok")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
