"""_common.py — was alle Bestandsexporte teilen: Ausgabe, Manifest, Prüfung.

**GND und Wikidata über die HLS-Kennung (20.12.2026).** Jeder Export geht
durch ``write_sorted_ntriples``; dort bekommt jede Person (E21) mit genau einer
HLS-Kennung und weder GND noch Wikidata die beiden aus
``crosswalks/hls_wikidata.json`` (Wikidata P902 → P227, gebaut von
``crosswalks/hls_wikidata.py``). Eine Person, die schon eine GND oder ein
Wikidata-Item hat, bleibt, wie die Quelle sie gibt — auch wenn Wikidata etwas
anderes sagt (gemessen 20.12.2026: 45 solche Fälle; sie sind ein Befund, keine
Korrektur). Die Zahlen stehen im Manifest unter ``hls_wikidata``.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import re

from rdflib import Graph, URIRef, RDF

#: Die Konkordanz HLS → Wikidata, GND; ``None`` baut ohne.
HLS_WIKIDATA: Optional[Path] = Path(__file__).resolve().parents[1] / "crosswalks" / "hls_wikidata.json"
_OWL_SAME = URIRef("http://www.w3.org/2002/07/owl#sameAs")
_E21 = URIRef("http://www.cidoc-crm.org/cidoc-crm/E21_Person")
_HLS_ARTICLE = re.compile(r"^https?://(?:www\.)?hls-dhs-dss\.ch/\w+/articles/(\d{6})/?$")
WIKIDATA_ENTITY = "https://www.wikidata.org/entity/{}"
GND = "https://d-nb.info/gnd/{}"
#: Was ``link_hls_authorities`` je Ausgabedatei ergänzt hat — fürs Manifest.
_LINKED: dict[str, dict] = {}
_CROSSWALK: dict[str, dict] = {}


@dataclass
class ExportReport:
    source: str = ""
    built_at: str = ""
    db: str = ""
    destination: str = ""
    commit: str = ""
    triples: int = 0
    counts: dict = field(default_factory=dict)      # was gebaut wurde, je Art
    withheld: dict = field(default_factory=dict)    # was die Quelle nicht hergab
    validation: dict = field(default_factory=dict)  # Befunde der Prüfung, wenn gelaufen
    seconds: float = 0.0

    def as_dict(self) -> dict:
        return asdict(self)

    def render(self) -> str:
        lines = [f"{self.source} → {self.destination}",
                 f"  built at    {self.built_at}  ({self.seconds:.0f} s)",
                 f"  triples     {self.triples}"]
        for k, v in self.counts.items():
            lines.append(f"  {k:<11} {v}")
        held = {k: v for k, v in self.withheld.items() if v}
        if held:
            lines.append("  withheld    " + ", ".join(f"{k}={v}" for k, v in sorted(held.items())))
        if self.validation:
            lines.append("  validation  " + ", ".join(f"{k}={v}" for k, v in sorted(self.validation.items()))
                         + ("  VALIDE" if self.validation.get("ok") else "  NICHT VALIDE"))
        return "\n".join(lines)


def git_commit() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"],
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except Exception:
        return ""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _crosswalk(path: Optional[Path]) -> dict:
    if path is None or not Path(path).exists():
        return {}
    key = str(path)
    if key not in _CROSSWALK:
        _CROSSWALK[key] = json.loads(Path(path).read_text(encoding="utf-8")).get("persons", {})
    return _CROSSWALK[key]


def link_hls_authorities(g: Graph, crosswalk: Optional[Path] = HLS_WIKIDATA) -> dict:
    """GND und Wikidata für Personen, die nur eine HLS-Kennung haben.

    Nichts für eine Person mit zwei HLS-Kennungen (welche gälte?), mit einer
    GND oder einem Wikidata-Item (die Quelle hat entschieden), oder mit einer
    Kennung, die die Konkordanz nicht eindeutig kennt.
    """
    persons = _crosswalk(crosswalk)
    counts = {"persons_with_hls": 0, "wikidata": 0, "gnd": 0, "kept_own": 0, "unknown": 0,
              "several_hls": 0}
    if not persons:
        return counts
    for p in set(g.subjects(RDF.type, _E21)):
        same = [str(o) for o in g.objects(p, _OWL_SAME)]
        hls = {m.group(1) for u in same if (m := _HLS_ARTICLE.match(u))}
        if not hls:
            continue
        counts["persons_with_hls"] += 1
        if len(hls) > 1:
            counts["several_hls"] += 1
            continue
        if any(u.startswith("https://d-nb.info/gnd/") or "wikidata.org/entity/" in u for u in same):
            counts["kept_own"] += 1
            continue
        row = persons.get(next(iter(hls)))
        if not row:
            counts["unknown"] += 1
            continue
        g.add((p, _OWL_SAME, URIRef(WIKIDATA_ENTITY.format(row["wikidata"]))))
        counts["wikidata"] += 1
        if row.get("gnd"):
            g.add((p, _OWL_SAME, URIRef(GND.format(row["gnd"]))))
            counts["gnd"] += 1
    return counts


def write_sorted_ntriples(g: Graph, out: Path, *, hls_wikidata: Optional[Path] = HLS_WIKIDATA) -> int:
    """Sortierte N-Tripel: dieselbe Eingabe ergibt dieselben Bytes, was den
    Diff zwischen zwei Bauten lesbar macht (die Regel aus KG-2/KG-4). Turtle
    wäre kürzer, aber rdflib sortiert dort nicht verlässlich.

    Vorher ergänzt ``link_hls_authorities`` GND und Wikidata (Modul-Docstring)."""
    _LINKED[str(out)] = link_hls_authorities(g, hls_wikidata)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = g.serialize(format="nt").splitlines()
    lines = sorted(l for l in lines if l.strip())
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(lines)


def write_manifest(report: ExportReport, out: Path) -> Path:
    p = Path(str(out) + ".manifest.json")
    doc = report.as_dict()
    if _LINKED.get(str(out)):
        doc["hls_wikidata"] = _LINKED[str(out)]
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                 encoding="utf-8")
    return p


def validate_graph(g: Graph, *, shacl: bool) -> dict:
    """Die KG-6-Prüfung als Zahlen fürs Manifest. SHACL ist auf einem
    Millionen-Tripel-Graphen Stunden; darum schaltbar — im Test läuft es auf
    der Fixture mit, im Vollbau ohne."""
    from knowledge_hub.ontology import validate as v
    rep = v.validate(g, shacl=shacl)
    out = {"ok": rep.ok, "checked": rep.checked_properties, "shacl": shacl}
    out.update(rep.counts())
    return out
