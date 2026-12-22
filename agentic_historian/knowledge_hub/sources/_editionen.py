"""_editionen.py — der gemeinsame Kern für die Quellen aus ``vernetzte-vormoderne`` (vv).

vv (``thodel/vernetzte-vormoderne``) bringt die neu gelesenen Druckeditionen (SSRQ-Druck,
QSG, QW, EA) und die übrigen vormodernen Quellen (Missiven St. Gallen und Thun,
Turmbücher) in **ein** Format, je Quelle an einen Commit gebunden:

* ``persons.jsonl`` — ``id`` («qsg:p93b53886»), ``local_id``, ``name``, ``forms``, ``note``,
  ``birth``/``death`` (Text wie «1737»), ``occupation``, ``roles``, ``ids`` (Kennungen,
  die die Quelle selbst gibt: hls, gnd, wikidata, ssrq, histhub, viaf, …), ``url``;
* ``places.jsonl`` — dazu ``lat``/``lon``; ``cands`` sind Vorschläge von vv, keine Kennungen;
* ``documents.jsonl`` — ``id``, ``title``/``regest``, ``kind``, ``date``/``year``/``year_to``,
  ``date_text``, ``extra`` (Band, Nummer, Kanton, Edition), ``url``;
* ``mentions.json`` (``python -m vv.mentions``) — ``{record id: [document ids]}``, nur was die
  Quelle selbst zuweist (Register mit Stück- oder Seitenangabe, ``@ref`` im TEI).

Was hier gebaut wird, ist für alle Quellen gleich (Modell in ``docs/KG_EDITIONEN_PLAN.md``):

* Person E21, Ort E53 (mit Koordinaten, wo die Quelle sie hat; mit ``coord_grade`` nur «sicher»), Stück E31 mit der
  Datierung an seiner E65 und der Gattung als P2 E55; Erwähnung P67 Stück → Person/Ort.
* ``owl:sameAs`` nur aus ``ids`` (sicher, aus der Quelle) und auf die eigene Registerseite der
  Edition; ``cands`` (wahrscheinlich, möglich) werden **nicht** gebaut, nur gezählt.
* Was ein Modul ausschliesst (``Edition.skip_document``), wird mit Grund in ``withheld`` gezählt.

Ein Bestand ist ein dünnes Modul, das eine :class:`Edition` beschreibt und :func:`main` ruft.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional

from rdflib import URIRef

from knowledge_hub import bestandsgraph as bg
from knowledge_hub.sources._common import (
    ExportReport, git_commit, now, validate_graph, write_manifest, write_sorted_ntriples,
)

#: Kennung der Quelle → URI. Was hier fehlt, wird E42 ohne owl:sameAs.
ID_URIS: dict[str, str] = {
    "hls": "https://hls-dhs-dss.ch/de/articles/{}/",
    "gnd": "https://d-nb.info/gnd/{}",
    "wikidata": "https://www.wikidata.org/entity/{}",
    "ssrq": "http://ssrq-sds-fds.ch/Register/#{}",     # dieselbe Form wie ssrq.py und kf.py
    "histhub": "https://data.histhub.ch/person/{}",
    "viaf": "https://viaf.org/viaf/{}",
}
_HLS = re.compile(r"^\d{6}$")
_QID = re.compile(r"^Q\d+$")
_SSRQ = re.compile(r"^(per|org|loc)\d{6}$")
_CHECK: dict[str, re.Pattern] = {"hls": _HLS, "wikidata": _QID, "ssrq": _SSRQ,
                                 "gnd": re.compile(r"^[0-9X-]+$"), "viaf": re.compile(r"^\d+$"),
                                 "histhub": re.compile(r"^\d+$")}


@dataclass(frozen=True)
class Edition:
    key: str                 # Schlüssel in den URIs: https://tei.dh.unibe.ch/id/<key>/…
    label: str
    source: str              # Name der Quelle in vv (data/norm/<source>)
    uri: Optional[str] = None
    licence: str = ""
    #: die Registerseite einer Person/eines Orts, wie sie andere Bestände schon nennen;
    #: ohne Angabe die ``url`` aus vv
    register_url: Optional[Callable[[dict], Optional[str]]] = None
    #: ein Grund, ein Stück auszulassen (gezählt), oder None
    skip_document: Optional[Callable[[dict], Optional[str]]] = None
    #: Kennungsschemata der Quelle, die als sameAs gelten (Teilmenge von ID_URIS)
    same_as_ids: tuple[str, ...] = ("hls", "gnd", "wikidata", "ssrq", "histhub", "viaf")
    extra_note: dict = field(default_factory=dict)
    #: das Regest eines Stücks als Notiz (Editionstext); aus, wo die Lizenz der Edition keine
    #: Texte im Graphen zulässt (SSRQ-Druck: nur Register, Titel, Datierung)
    with_regest: bool = True
    #: Stufen von ``coord_grade``, deren Koordinaten gebaut werden; eine Koordinate ohne Stufe
    #: ist die der Quelle selbst. «wahrscheinlich»/«möglich» sind Zuordnungen von vv, nicht sicher.
    coord_grades: tuple[str, ...] = ("sicher",)


def read_jsonl(path: Path) -> Iterator[dict]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def id_uris(ed: Edition, ids: dict, counts: Counter) -> tuple[list[str], list[tuple[str, str]]]:
    """Kennungen → (sameAs-URIs, übrige als (Schema, Wert)). Ein Wert, der nicht wie eine
    Kennung seines Schemas aussieht, wird keine URI (gezählt)."""
    same, local = [], []
    for scheme, value in sorted(ids.items()):
        for v in (value if isinstance(value, list) else [value]):
            v = str(v).strip()
            if not v:
                continue
            if scheme in ed.same_as_ids and scheme in ID_URIS:
                if _CHECK.get(scheme) and not _CHECK[scheme].match(v):
                    counts[f"Kennung {scheme} unlesbar"] += 1
                    local.append((scheme, v))
                    continue
                same.append(ID_URIS[scheme].format(v))
            else:
                local.append((scheme, v))
    return same, local


def _span(doc: dict) -> tuple[Optional[str], Optional[str]]:
    """Datierung eines Stücks: ein Tag, sonst Jahr bis Jahr. ``date_text`` ohne Zahl bleibt Notiz.
    Ein Tag, den es im Kalender nicht gibt («1358 Februar 29» im Druck), gilt als sein Jahr:
    ``xsd:date`` darf ihn nicht tragen."""
    d = doc.get("date")
    if d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        try:
            date.fromisoformat(d)
            return d, d
        except ValueError:
            pass
    y, y2 = doc.get("year"), doc.get("year_to")
    if y:
        y2 = y2 if (y2 and int(y2) >= int(y)) else y
        return f"{int(y):04d}-01-01", f"{int(y2):04d}-12-31"
    return None, None


def _doc_label(doc: dict) -> str:
    vol = (doc.get("extra") or {}).get("volume")
    no = (doc.get("extra") or {}).get("no")
    head = " ".join(x for x in (vol, f"Nr. {no}" if no and not str(no).startswith("Nr") else no) if x)
    text = doc.get("title") or doc.get("regest") or ""
    text = " ".join(text.split())
    if len(text) > 200:
        text = text[:199].rstrip() + "…"
    return f"{head}: {text}" if head and text else (text or head or doc["local_id"])


def uri_keys(local_ids: Iterable[str], counts: Counter, what: str) -> dict[str, str]:
    """Schlüssel für die URIs: ``bg.slug`` faltet Gross-/Kleinschreibung und ``_``/``-``, so dass
    «BE_II_11-178a» und «…-178A» oder «BE_I_5-1-2» und «BE_I_5-1_2» ein Knoten würden. Wer
    mit einem anderen zusammenfiele, bekommt die ersten acht Zeichen des SHA-1 seiner Kennung
    angehängt; alle anderen behalten die lesbare Form."""
    ids = list(dict.fromkeys(local_ids))
    by_slug: dict[str, list[str]] = {}
    for i in ids:
        by_slug.setdefault(bg.slug(i), []).append(i)
    keys = {}
    for group in by_slug.values():
        for i in group:
            if len(group) > 1:
                keys[i] = f"{i}-{hashlib.sha1(i.encode('utf-8')).hexdigest()[:8]}"
                counts[f"{what}: URI mit Zusatz (Kennung nur in der Schreibung verschieden)"] += 1
            else:
                keys[i] = i
    return keys


def build(ed: Edition, norm: Path, mentions: Optional[Path], b: bg.Build,
          counts: Counter, withheld: Counter) -> None:
    docs: dict[str, URIRef] = {}
    rows = []
    for doc in read_jsonl(norm / "documents.jsonl"):
        why = ed.skip_document(doc) if ed.skip_document else None
        if why:
            withheld[f"Stück: {why}"] += 1
            continue
        rows.append(doc)
    keys = uri_keys((d["local_id"] for d in rows), counts, "Stücke")
    for doc in rows:
        u = b.document(keys[doc["local_id"]], _doc_label(doc), same_as=[doc["url"]] if doc.get("url") else [])
        extra = doc.get("extra") or {}
        if extra.get("volume"):
            b.identifier(u, "Band", str(extra["volume"]))
        if extra.get("no"):
            b.identifier(u, "Nummer", f"{extra.get('volume', '')} {extra['no']}".strip())
        if doc.get("kind"):
            b.g.add((u, bg.CRM["P2_has_type"], b.type_(doc["kind"], "document-kind")))
        begin, end = _span(doc)
        if begin:
            b.timespan(b.creation(u), begin, end)
            counts["Stücke datiert"] += 1
        elif doc.get("date_text"):
            b.note(b.creation(u), f"Datierung: {doc['date_text']}")
            withheld["Stück: Datierung ohne lesbares Jahr (als Notiz)"] += 1
        if doc.get("regest") and doc.get("title"):
            if ed.with_regest:
                b.note(u, " ".join(doc["regest"].split()))
            else:
                withheld["Stück: Regest (Editionstext, nicht gebaut)"] += 1
        docs[doc["id"]] = u
    counts["Stücke"] = len(docs)

    records: dict[str, URIRef] = {}
    for kind in ("persons", "places"):
        rows = list(read_jsonl(norm / f"{kind}.jsonl"))
        keys = uri_keys((r["local_id"] for r in rows), counts, "Personen" if kind == "persons" else "Orte")
        for r in rows:
            same, local = id_uris(ed, r.get("ids") or {}, withheld)
            reg = ed.register_url(r) if ed.register_url else r.get("url")
            if reg:
                same.append(reg)
            label = r.get("name") or (r.get("forms") or [None])[0] or r["local_id"]
            if kind == "persons":
                u = b.person(keys[r["local_id"]], label, same_as=same)
                for when, ev in ((r.get("birth"), b.birth), (r.get("death"), b.death)):
                    if when:
                        ev(u, when=str(when))
                        counts["Lebensdaten"] += 1
                if r.get("occupation"):
                    b.occupation(u, str(r["occupation"]))
                for role in r.get("roles") or []:
                    b.note(u, f"Rolle in der Quelle: {role}")
                if r.get("places"):
                    withheld["Person: Ortsangabe ohne Register-Ort (nicht gebaut)"] += 1
            else:
                lat, lon = r.get("lat"), r.get("lon")
                grade = r.get("coord_grade")
                if lat is not None and grade is not None and grade not in ed.coord_grades:
                    withheld[f"Ort: Koordinate {grade} (nicht sicher, nicht gebaut)"] += 1
                    lat = lon = None
                u = b.place(keys[r["local_id"]], label, lat=lat, lon=lon, same_as=same)
                if lat is not None and lon is not None:
                    counts["Orte mit Koordinaten"] += 1
                own = r.get("ids") or {}
                if any(own.get(k) != v for c in r.get("cands") or [] for k, v in (c.get("ids") or {}).items()):
                    withheld["Ort: Vorschlag von vv (nicht sicher, nicht gebaut)"] += 1
            for scheme, value in local:
                b.identifier(u, scheme, value)
            b.name(u, label, kind="std")
            for form in r.get("forms") or []:
                if form and form != label:
                    b.name(u, form, kind="Form")
            if r.get("note"):
                b.note(u, str(r["note"]))
            if any(s for s in same if s != reg):
                counts[f"{'Personen' if kind == 'persons' else 'Orte'} mit Brücke"] += 1
            records[r["id"]] = u
            counts["Personen" if kind == "persons" else "Orte"] += 1

    if mentions and mentions.exists():
        prefix = f"{ed.source}:"
        found = json.loads(mentions.read_text(encoding="utf-8"))
        for rid, dids in found.items():
            if not rid.startswith(prefix):
                continue
            ent = records.get(rid)
            if ent is None:
                withheld["Erwähnung: Eintrag fehlt"] += len(dids)
                continue
            for did in dids:
                doc = docs.get(did)
                if doc is None:
                    withheld["Erwähnung: Stück fehlt oder ausgelassen"] += 1
                    continue
                b.mention(doc, ent)
                counts["Erwähnungen"] += 1


def export(ed: Edition, norm: Path, out: Path, *, mentions: Optional[Path] = None,
           version: str = "", validate: bool = False, shacl: bool = False,
           commit: Optional[str] = None) -> ExportReport:
    t0 = time.time()
    rep = ExportReport(source=ed.key, built_at=now(), db=str(norm), destination=str(out),
                       commit=commit or git_commit())
    b = bg.Build(bg.Dataset(ed.key, ed.label, version or _version(norm), uri=ed.uri))
    counts, withheld = Counter(), Counter()
    build(ed, norm, mentions, b, counts, withheld)
    b.activity(f"{ed.label}: Export aus vernetzte-vormoderne", commit=rep.commit or None,
               started=rep.built_at, ended=now())
    rep.counts, rep.withheld = dict(sorted(counts.items())), dict(sorted(withheld.items()))
    if validate:
        rep.validation = validate_graph(b.g, shacl=shacl)
    rep.triples = write_sorted_ntriples(b.g, out)
    rep.seconds = round(time.time() - t0, 1)
    write_manifest(rep, out)
    return rep


def _version(norm: Path) -> str:
    """Stand der Eingabe: die Datei ``VERSION`` neben den JSONL (vv-Commit), sonst der Ordner."""
    v = norm / "VERSION"
    return v.read_text(encoding="utf-8").strip() if v.exists() else f"vernetzte-vormoderne, {norm.name}"


def main(ed: Edition, argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=f"{ed.label} in den Bestandsgraphen (aus vernetzte-vormoderne)")
    ap.add_argument("--norm", type=Path, required=True, help=f"vv data/norm/{ed.source}")
    ap.add_argument("--mentions", type=Path, default=None, help="vv mentions.json (python -m vv.mentions)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--shacl", action="store_true")
    ap.add_argument("--commit", default=None)
    a = ap.parse_args(argv)
    rep = export(ed, a.norm, a.out, mentions=a.mentions, validate=a.validate, shacl=a.shacl, commit=a.commit)
    print(rep.render())
    return 0 if (not a.validate or rep.validation.get("ok")) else 1
