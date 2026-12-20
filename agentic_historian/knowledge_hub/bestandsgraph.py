"""bestandsgraph.py — die Bausteine des Bestandsgraphen (KG-6, #650).

Ein ``Build`` hält einen rdflib-Graphen und prägt Knoten für Dokumente,
Personen, Orte, Gruppen, Themen und ihre Beziehungen — mit genau den Begriffen
aus ``knowledge_hub.ontology.registry``. Die Exporte KG-7/8/9 rufen diese
Methoden und schreiben keine Tripel von Hand; so kann kein Export einen
Begriff einführen, den das Register nicht kennt.

Drei Regeln:

1. **Jeder Knoten trägt seine Herkunft.** ``prov:wasDerivedFrom`` zeigt auf den
   Datensatz, aus dem er stammt (Dodis Open-Data 2024, SSRQ-Dump, KF-Edition,
   beim MLS das Lexikon des Artikels).
   Der Graph sagt nicht, was wahr ist, sondern was welche Quelle behauptet.
2. **Keine Blank Nodes.** Alle URIs kommen aus stabilen Schlüsseln, damit zwei
   Läufe byteidentisch sind und ein Diff etwas bedeutet (die Regel aus KG-2).
3. **Nichts wird erfunden.** Eine öffentliche URI wird ``owl:sameAs``; eine
   quellenlokale Id wird E42 Identifier mit Literal; ein Ort ohne Namen bekommt
   keinen; ein Typ ohne Quelle keinen Namen.

URIs liegen unter ``https://tei.dh.unibe.ch/id/<quelle>/<art>/<schlüssel>``.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Optional

from rdflib import Graph, Literal, Namespace, URIRef, RDF, RDFS, XSD

from knowledge_hub.ontology.registry import (
    CRM, SDH, SDH_SLC, SDH_INFO, CRM_SUP, PROV, OWL, GEO, PREFIXES,
)

AH = Namespace("https://tei.dh.unibe.ch/id/")


def slug(value: str) -> str:
    s = (value or "").translate(str.maketrans(
        {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"}))
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return re.sub(r"-+", "-", s).strip("-") or "x"


def _kind_key(entity: URIRef) -> str:
    """«person-123» aus «…/dodis/person/123»: Art **und** Schlüssel. Nur der
    Schlüssel genügt nicht — Person 123 und Ort 123 im selben Dokument ergaben
    dieselbe Reference (gemessen am Dodis-Fixture: 104 P67, 103 Reference)."""
    teile = str(entity).rstrip("/").rsplit("/", 2)
    return slug("-".join(teile[-2:])) if len(teile) >= 2 else slug(str(entity))


@dataclass(frozen=True)
class Dataset:
    """Der Datensatz, aus dem ein Bestand stammt — als prov:Entity im Graphen."""
    key: str          # «dodis», «ssrq», «kf»
    label: str
    version: str      # «Open-Data-Export 2024», «ssrq__fuseki_042810.ttl (28.06.2026)»
    uri: Optional[str] = None   # die Quelle, wenn sie eine URI hat


class Build:
    def __init__(self, dataset: Dataset, ns: Namespace = AH,
                 factoids: Optional[bool] = None):
        """``factoids``: die Faktoid-Ebene **zusätzlich** bauen (Anforderungen
        an den Wissensgraphen, 18.12.2026, M-1/M-4). Ohne Angabe gilt
        ``KG_FACTOIDS=1`` aus der Umgebung — so lässt sie sich an einem
        Bestand messen, ohne einen Exporter anzufassen. Der bisherige Graph
        bleibt unverändert daneben stehen (P67, E13), damit die festen
        Abfragen und der Bot weiterlaufen."""
        self.factoids = (os.environ.get("KG_FACTOIDS") == "1"
                         if factoids is None else factoids)
        self.g = Graph()
        for pre, uri in PREFIXES.items():
            self.g.bind(pre, uri)
        self.g.bind("ah", ns)
        self.ns = ns
        self.ds = dataset
        self.dataset_uri = ns[f"dataset/{slug(dataset.key)}"]
        g = self.g
        g.add((self.dataset_uri, RDF.type, PROV["Entity"]))
        g.add((self.dataset_uri, RDFS.label, Literal(dataset.label)))
        g.add((self.dataset_uri, PROV["value"], Literal(dataset.version)))
        if dataset.uri:
            g.add((self.dataset_uri, OWL["sameAs"], URIRef(dataset.uri)))

    # ── Prägen ────────────────────────────────────────────────────────────
    def _uri(self, kind: str, key: str) -> URIRef:
        return self.ns[f"{slug(self.ds.key)}/{kind}/{slug(key)}"]

    def _node(self, kind: str, key: str, cls: URIRef, label: Optional[str],
              derived_from: Optional[URIRef] = None) -> URIRef:
        u = self._uri(kind, key)
        self.g.add((u, RDF.type, cls))
        if label:
            self.g.add((u, RDFS.label, Literal(label)))
        self.g.add((u, PROV["wasDerivedFrom"], derived_from or self.dataset_uri))
        return u

    def sub_dataset(self, key: str, label: str, *, version: Optional[str] = None,
                    uri: Optional[str] = None, comment: Optional[str] = None) -> URIRef:
        """Ein Datensatz innerhalb des Bestands (KG-13): die 27 Lexika des
        Musiklexikons der Schweiz sind je eine Quelle mit eigener Zitierform.
        Ein Dokument, das aus einem davon stammt, zeigt mit
        ``prov:wasDerivedFrom`` auf ihn und nur auf ihn; er selbst zeigt auf
        den Bestand."""
        u = self.ns[f"dataset/{slug(self.ds.key)}/{slug(key)}"]
        g = self.g
        g.add((u, RDF.type, PROV["Entity"]))
        g.add((u, RDFS.label, Literal(label)))
        g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        if version:
            g.add((u, PROV["value"], Literal(version)))
        if uri:
            g.add((u, OWL["sameAs"], URIRef(uri)))
        if comment:
            g.add((u, RDFS.comment, Literal(comment)))
        return u

    def type_(self, label: str, scheme: str = "type") -> URIRef:
        """Ein E55 Type aus dem Vokabular der Quelle (Rolle, Thema, Namenstyp,
        Id-Quelle). Geschlüsselt nach Schema + Label, einmal je Build."""
        u = self.ns[f"{slug(self.ds.key)}/{slug(scheme)}/{slug(label)}"]
        if (u, RDF.type, CRM["E55_Type"]) not in self.g:
            self.g.add((u, RDF.type, CRM["E55_Type"]))
            self.g.add((u, RDFS.label, Literal(label)))
            self.g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        return u

    def identifier(self, subject: URIRef, source: str, value: str) -> URIRef:
        """Quellenlokale Id als E42 mit Literal — nie als erfundene URI."""
        u = self.ns[f"{slug(self.ds.key)}/identifier/{slug(source)}/{slug(value)}"]
        self.g.add((subject, CRM["P1_is_identified_by"], u))
        self.g.add((u, RDF.type, CRM["E42_Identifier"]))
        self.g.add((u, CRM["P190_has_symbolic_content"], Literal(value)))
        self.g.add((u, CRM["P2_has_type"], self.type_(source, "identifier-source")))
        return u

    def same_as(self, subject: URIRef, uris: Iterable[str]) -> None:
        for uri in uris:
            if uri:
                self.g.add((subject, OWL["sameAs"], URIRef(uri)))

    # ── Entitäten ─────────────────────────────────────────────────────────
    def document(self, key: str, label: str, *, same_as: Iterable[str] = (),
                 identifier: Optional[tuple[str, str]] = None,
                 begin: Optional[int] = None, end: Optional[int] = None,
                 derived_from: Optional[URIRef] = None) -> URIRef:
        """Die Datierung hängt **nicht** am Dokument: P4 verlangt eine E2 Temporal
        Entity, und ein Dokument ist keine. Sie hängt an seiner E65 Creation —
        dem Ausstellen der Urkunde, dem Schreiben des Regests. Die Prüfung hat
        das beim ersten Bau gemeldet (``domain E31 → E2``); so ist es richtig.

        ``derived_from`` ersetzt den Bestand als Herkunft, wo ein Dokument aus
        einem Teil-Datensatz stammt (``sub_dataset``) — für das Dokument und
        seine Creation, damit keine Antwortzeile zwei Quellen nennt."""
        u = self._node("document", key, CRM["E31_Document"], label, derived_from)
        self.same_as(u, same_as)
        if identifier:
            self.identifier(u, *identifier)
        if begin is not None or end is not None:
            self.timespan(self.creation(u, derived_from), begin, end)
        return u

    def creation(self, doc: URIRef, derived_from: Optional[URIRef] = None) -> URIRef:
        """Die eine E65 Creation je Dokument — Datierung und Autorschaft teilen sie."""
        u = URIRef(str(doc) + "/creation")
        if (u, RDF.type, CRM["E65_Creation"]) not in self.g:
            self.g.add((u, RDF.type, CRM["E65_Creation"]))
            self.g.add((u, CRM["P94_has_created"], doc))
            self.g.add((u, PROV["wasDerivedFrom"], derived_from or self.dataset_uri))
        return u

    def person(self, key: str, label: str, *, same_as: Iterable[str] = (),
               identifier: Optional[tuple[str, str]] = None) -> URIRef:
        u = self._node("person", key, CRM["E21_Person"], label)
        self.same_as(u, same_as)
        if identifier:
            self.identifier(u, *identifier)
        return u

    def place(self, key: str, label: Optional[str], *, lat: Optional[float] = None,
              lon: Optional[float] = None, same_as: Iterable[str] = (),
              identifier: Optional[tuple[str, str]] = None) -> URIRef:
        u = self._node("place", key, CRM["E53_Place"], label)
        self.same_as(u, same_as)
        if identifier:
            self.identifier(u, *identifier)
        if lat is not None and lon is not None:
            self.g.add((u, GEO["lat"], Literal(lat, datatype=XSD.decimal)))
            self.g.add((u, GEO["long"], Literal(lon, datatype=XSD.decimal)))
            self.g.add((u, CRM["P168_place_is_defined_by"], Literal(f"POINT({lon} {lat})")))
        return u

    def group(self, key: str, label: str, *, group_type: Optional[str] = None,
              same_as: Iterable[str] = (), identifier: Optional[tuple[str, str]] = None) -> URIRef:
        u = self._node("group", key, CRM["E74_Group"], label)
        self.same_as(u, same_as)
        if identifier:
            self.identifier(u, *identifier)
        if group_type:
            t = self.ns[f"{slug(self.ds.key)}/group-type/{slug(group_type)}"]
            if (t, RDF.type, CRM_SUP["C9"]) not in self.g:
                self.g.add((t, RDF.type, CRM_SUP["C9"]))
                self.g.add((t, RDFS.label, Literal(group_type)))
                self.g.add((t, PROV["wasDerivedFrom"], self.dataset_uri))
            self.g.add((u, SDH["P99"], t))
        return u

    def topic(self, key: str, label: str, *, same_as: Iterable[str] = ()) -> URIRef:
        u = self._node("topic", key, CRM["E55_Type"], label)
        self.same_as(u, same_as)
        return u

    # ── Namen, Zeit, Notizen ──────────────────────────────────────────────
    def name(self, subject: URIRef, text: str, *, lang: Optional[str] = None,
             kind: str = "std", key: Optional[str] = None) -> URIRef:
        """E41 Appellation mit dem Text als P190, der Art als P2 (std/orig)."""
        u = self.ns[f"{slug(self.ds.key)}/name/{slug(key or (str(subject).rsplit('/', 1)[1] + '-' + text))}"]
        self.g.add((subject, CRM["P1_is_identified_by"], u))
        self.g.add((u, RDF.type, CRM["E41_Appellation"]))
        self.g.add((u, CRM["P190_has_symbolic_content"],
                    Literal(text, lang=lang) if lang else Literal(text)))
        self.g.add((u, CRM["P2_has_type"], self.type_(kind, "name-type")))
        return u

    def timespan(self, subject: URIRef, begin: Optional[int | str], end: Optional[int | str]) -> URIRef:
        """Jahre (1473 → 1473-01-01 … 1473-12-31) oder Tage als ISO-Text
        («1472-12-25»): ein Natalrat «1473» beginnt nach Weihnachtsstil an
        Weihnachten 1472, und ein Jahr wäre dort falsch."""
        u = URIRef(str(subject) + "/time-span")
        self.g.add((subject, CRM["P4_has_time-span"], u))
        self.g.add((u, RDF.type, CRM["E52_Time-Span"]))

        def day(v, first: bool) -> str:
            if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                return v
            return f"{int(v):04d}-01-01" if first else f"{int(v):04d}-12-31"

        if begin is not None:
            self.g.add((u, CRM["P82a_begin_of_the_begin"], Literal(day(begin, True), datatype=XSD.date)))
        if end is not None or begin is not None:
            self.g.add((u, CRM["P82b_end_of_the_end"],
                        Literal(day(end if end is not None else begin, False), datatype=XSD.date)))
        return u

    def note(self, subject: URIRef, text: str) -> None:
        self.g.add((subject, CRM["P3_has_note"], Literal(text)))

    # ── Dokument ↔ Entität ────────────────────────────────────────────────
    def mention(self, doc: URIRef, entity: URIRef) -> None:
        """Die Erwähnung: das Dokument verweist auf die Entität. P67 vom
        Dokument, weil es hier keine Lesung gibt — der Datensatz selbst
        verweist."""
        self.g.add((doc, CRM["P67_refers_to"], entity))
        if self.factoids:
            self.reference(doc, entity)

    def reference(self, doc: URIRef, entity: URIRef) -> URIRef:
        """sdh-info:C15 Reference — die Nennung als eigener Knoten, die
        Umschreibung von P67, die SDHSS dafür vorsieht: P21 das Dokument,
        P23 die Entität. Hier hängen später Wortlaut (P24) und Stelle (P25),
        wo ein Bestand sie hergibt (M-2); und die Zuordnung «diese Nennung
        meint diese Person» bleibt so ein eigener Schritt (M-5)."""
        u = URIRef(f"{doc}/reference/{_kind_key(entity)}")
        g = self.g
        g.add((u, RDF.type, SDH_INFO["C15"]))
        g.add((u, SDH_INFO["P21"], doc))
        g.add((u, SDH_INFO["P23"], entity))
        g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        return u

    def about(self, doc: URIRef, topic: URIRef) -> None:
        self.g.add((doc, CRM["P129_is_about"], topic))

    def author(self, doc: URIRef, person: URIRef) -> URIRef:
        u = self.creation(doc)
        self.g.add((u, CRM["P14_carried_out_by"], person))
        return u

    def role(self, doc: URIRef, person: URIRef, role: str) -> URIRef:
        """«Der Datensatz weist Person P für Dokument D die Rolle R zu» — E13,
        zugewiesen und nicht behauptet. Für Dodis signatory/adressee/
        address_of_copy; Autorschaft ist E65 (``author``)."""
        u = URIRef(f"{doc}/role/{slug(role)}/{str(person).rsplit('/', 1)[1]}")
        self.g.add((u, RDF.type, CRM["E13_Attribute_Assignment"]))
        self.g.add((u, CRM["P140_assigned_attribute_to"], doc))
        self.g.add((u, CRM["P141_assigned"], person))
        self.g.add((u, CRM["P177_assigned_property_of_type"], self.type_(role, "role")))
        self.g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        if self.factoids:
            self.role_factoid(doc, person, role)
        return u

    def factoid(self, doc: URIRef, kind: str, key: str) -> URIRef:
        """sdh-info:C23 Factoid — eine Aussage des Dokuments, Teil von ihm
        (P148), mit dem Typ der Aussage (P2, M-3) und seiner Herkunft."""
        u = URIRef(f"{doc}/factoid/{slug(kind)}/{slug(key)}")
        g = self.g
        g.add((u, RDF.type, SDH_INFO["C23"]))
        g.add((doc, CRM["P148_has_component"], u))
        g.add((u, CRM["P2_has_type"], self.type_(kind, "factoid-type")))
        g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        return u

    def role_factoid(self, doc: URIRef, person: URIRef, role: str) -> URIRef:
        """«Das Dokument nennt Person P in der Rolle R» als Factoid: C23 mit
        einer sdh-info:C4 Asserted Actor's Role als Teil (P148), P6 der
        Akteur, P9 die Rolle als sdh-slc:C12. Dasselbe, was ``role`` als E13
        sagt — aber als Aussage der Quelle, an der weitere Rollen desselben
        Vorgangs hängen können (M-4)."""
        local = _kind_key(person)
        g = self.g
        if not any((person, RDF.type, c) in g
                   for c in (CRM["E21_Person"], CRM["E74_Group"])):
            # Kein Akteur: Bullinger gibt auch Orten eine «Rolle» (Empfangsort).
            # C4 verlangt einen Akteur (P6 → E39) — die Prüfung hat das beim
            # ersten Bau gemeldet. Hier sagt das Factoid «das Dokument nennt X
            # als R»: der Typ ist R, die Nennung (C15) sein Teil.
            f = self.factoid(doc, role, local)
            g.add((f, CRM["P148_has_component"], self.reference(doc, person)))
            return f
        f = self.factoid(doc, "rolle", f"{role}-{local}")
        r = URIRef(f"{f}/actor-role")
        g.add((r, RDF.type, SDH_INFO["C4"]))
        g.add((f, CRM["P148_has_component"], r))
        g.add((r, SDH_INFO["P6"], person))
        g.add((r, SDH_INFO["P9"], self._social_role(role)))
        g.add((r, PROV["wasDerivedFrom"], self.dataset_uri))
        return f

    def _social_role(self, role: str) -> URIRef:
        """Die sdh-slc:C12, die auch ``occupation`` prägt — eine Rolle, ein Knoten."""
        r = self.ns[f"{slug(self.ds.key)}/social-role/{slug(role)}"]
        if (r, RDF.type, SDH_SLC["C12"]) not in self.g:
            self.g.add((r, RDF.type, SDH_SLC["C12"]))
            self.g.add((r, RDFS.label, Literal(role)))
            self.g.add((r, PROV["wasDerivedFrom"], self.dataset_uri))
        return r

    # ── Beziehungen zwischen Personen und Gruppen ─────────────────────────
    def parent(self, child: URIRef, parent: URIRef) -> None:
        self.g.add((child, CRM["P152_has_parent"], parent))

    def partnership(self, a: URIRef, b: URIRef, kind: str, *, note: Optional[str] = None) -> URIRef:
        """sdh-slc:C9 Relationship mit genau zwei P20-Partnern und der Art als
        C10 (Ehe, Verlobung, Scheidung …). Symmetrisch: dieselbe URI für (a,b)
        und (b,a)."""
        x, y = sorted((str(a), str(b)))
        u = self.ns[f"{slug(self.ds.key)}/partnership/{slug(kind)}/{x.rsplit('/', 1)[1]}--{y.rsplit('/', 1)[1]}"]
        self.g.add((u, RDF.type, SDH_SLC["C9"]))
        self.g.add((u, SDH_SLC["P20"], a))
        self.g.add((u, SDH_SLC["P20"], b))
        t = self.ns[f"{slug(self.ds.key)}/interaction-type/{slug(kind)}"]
        if (t, RDF.type, SDH_SLC["C10"]) not in self.g:
            self.g.add((t, RDF.type, SDH_SLC["C10"]))
            self.g.add((t, RDFS.label, Literal(kind)))
            self.g.add((t, PROV["wasDerivedFrom"], self.dataset_uri))
        self.g.add((u, SDH_SLC["P21"], t))
        self.g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        if note:
            self.note(u, note)
        return u

    def relation(self, source: URIRef, target: URIRef, kind: str, *, note: Optional[str] = None) -> URIRef:
        """sdh-slc:C3 Social Relationship, gerichtet (Quelle → Ziel), Art als C4."""
        u = self.ns[f"{slug(self.ds.key)}/relation/{slug(kind)}/{str(source).rsplit('/', 1)[1]}--{str(target).rsplit('/', 1)[1]}"]
        self.g.add((u, RDF.type, SDH_SLC["C3"]))
        self.g.add((u, SDH_SLC["P17"], source))
        self.g.add((u, SDH_SLC["P18"], target))
        t = self.ns[f"{slug(self.ds.key)}/relationship-type/{slug(kind)}"]
        if (t, RDF.type, SDH_SLC["C4"]) not in self.g:
            self.g.add((t, RDF.type, SDH_SLC["C4"]))
            self.g.add((t, RDFS.label, Literal(kind)))
            self.g.add((t, PROV["wasDerivedFrom"], self.dataset_uri))
        self.g.add((u, SDH_SLC["P16"], t))
        self.g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        if note:
            self.note(u, note)
        return u

    def membership(self, person: URIRef, group: URIRef, kind: str, *,
                   begin: Optional[int] = None, end: Optional[int] = None,
                   key: Optional[str] = None) -> URIRef:
        """sdh-slc:C5 Membership (memberOf, citizenOf, Familie) — mit Zeit, wo
        die Quelle eine hat. Dazu immer P107 an der Gruppe, damit die einfache
        Frage «wer gehört dazu» ohne den Umweg über C5 geht.

        ``key`` trennt Amtszeiten: eine Ratsliste setzt dieselbe Person Jahr für
        Jahr in denselben Rat, und jede Wahl ist eine eigene Mitgliedschaft mit
        eigener Zeit (ohne Schlüssel fielen sie in einen Knoten mit vielen P4)."""
        u = self.ns[f"{slug(self.ds.key)}/membership/{slug(kind)}/{str(person).rsplit('/', 1)[1]}--{str(group).rsplit('/', 1)[1]}"
                    + (f"/{slug(key)}" if key else "")]
        self.g.add((u, RDF.type, SDH_SLC["C5"]))
        self.g.add((u, SDH_SLC["P1"], person))
        self.g.add((u, SDH_SLC["P2"], group))
        t = self.ns[f"{slug(self.ds.key)}/membership-type/{slug(kind)}"]
        if (t, RDF.type, SDH_SLC["C6"]) not in self.g:
            self.g.add((t, RDF.type, SDH_SLC["C6"]))
            self.g.add((t, RDFS.label, Literal(kind)))
            self.g.add((t, PROV["wasDerivedFrom"], self.dataset_uri))
        self.g.add((u, SDH_SLC["P3"], t))
        self.g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        self.g.add((group, CRM["P107_has_current_or_former_member"], person))
        if begin is not None or end is not None:
            self.timespan(u, begin, end)
        return u

    def residence(self, person: URIRef, place: URIRef) -> None:
        self.g.add((person, CRM["P74_has_current_or_former_residence"], place))

    def birth(self, person: URIRef, *, when: Optional[str] = None,
              place: Optional[URIRef] = None) -> URIRef:
        u = URIRef(str(person) + "/birth")
        self.g.add((u, RDF.type, CRM["E67_Birth"]))
        self.g.add((u, CRM["P98_brought_into_life"], person))
        self.g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        if when:
            self._date_span(u, when)
        if place is not None:
            self.g.add((u, CRM["P7_took_place_at"], place))
        return u

    def death(self, person: URIRef, *, when: Optional[str] = None,
              place: Optional[URIRef] = None) -> URIRef:
        u = URIRef(str(person) + "/death")
        self.g.add((u, RDF.type, CRM["E69_Death"]))
        self.g.add((u, CRM["P100_was_death_of"], person))
        self.g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        if when:
            self._date_span(u, when)
        if place is not None:
            self.g.add((u, CRM["P7_took_place_at"], place))
        return u

    def occupation(self, person: URIRef, role: str, *, begin: Optional[int] = None,
                   end: Optional[int] = None, group: Optional[URIRef] = None,
                   note: Optional[str] = None) -> URIRef:
        """sdh-slc:C13 Social Role Embodiment: diese Person in dieser Rolle
        (C12), mit Zeit. Ein Beruf aus KF ist ein String, einer aus SSRQ ein
        Schlüssel mit Zeitraum und Institution — beide landen hier."""
        u = self.ns[f"{slug(self.ds.key)}/embodiment/{str(person).rsplit('/', 1)[1]}/{slug(role)}"]
        self.g.add((u, RDF.type, SDH_SLC["C13"]))
        self.g.add((u, SDH_SLC["P26"], person))
        r = self.ns[f"{slug(self.ds.key)}/social-role/{slug(role)}"]
        if (r, RDF.type, SDH_SLC["C12"]) not in self.g:
            self.g.add((r, RDF.type, SDH_SLC["C12"]))
            self.g.add((r, RDFS.label, Literal(role)))
            self.g.add((r, PROV["wasDerivedFrom"], self.dataset_uri))
        self.g.add((u, SDH_SLC["P33"], r))
        self.g.add((u, PROV["wasDerivedFrom"], self.dataset_uri))
        if begin is not None or end is not None:
            self.timespan(u, begin, end)
        if note:
            self.note(u, note)
        if group is not None:
            self.note(u, f"in {group}")
        return u

    def _date_span(self, subject: URIRef, when: str) -> None:
        """«1505-02-05», «1342», «1289-1321» — so genau wie die Quelle."""
        u = URIRef(str(subject) + "/time-span")
        self.g.add((subject, CRM["P4_has_time-span"], u))
        self.g.add((u, RDF.type, CRM["E52_Time-Span"]))
        m = re.fullmatch(r"(\d{3,4})-(\d{3,4})", when.strip())
        if m:
            self.g.add((u, CRM["P82a_begin_of_the_begin"], Literal(f"{int(m.group(1)):04d}-01-01", datatype=XSD.date)))
            self.g.add((u, CRM["P82b_end_of_the_end"], Literal(f"{int(m.group(2)):04d}-12-31", datatype=XSD.date)))
            return
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", when.strip()):
            self.g.add((u, CRM["P82a_begin_of_the_begin"], Literal(when.strip(), datatype=XSD.date)))
            self.g.add((u, CRM["P82b_end_of_the_end"], Literal(when.strip(), datatype=XSD.date)))
            return
        if re.fullmatch(r"\d{3,4}", when.strip()):
            y = int(when.strip())
            self.g.add((u, CRM["P82a_begin_of_the_begin"], Literal(f"{y:04d}-01-01", datatype=XSD.date)))
            self.g.add((u, CRM["P82b_end_of_the_end"], Literal(f"{y:04d}-12-31", datatype=XSD.date)))
            return
        # Alles andere bleibt, was es ist: eine Notiz, keine erfundene Zahl.
        self.g.add((u, CRM["P3_has_note"], Literal(when)))

    # ── Abschluss ─────────────────────────────────────────────────────────
    def activity(self, label: str, *, commit: Optional[str] = None,
                 started: Optional[str] = None, ended: Optional[str] = None) -> URIRef:
        """Der Bau als prov:Activity — der Datensatz wurde durch ihn in den
        Graphen überführt."""
        u = self.ns[f"{slug(self.ds.key)}/build/{slug(commit or 'local')}"]
        self.g.add((u, RDF.type, PROV["Activity"]))
        self.g.add((u, RDFS.label, Literal(label)))
        if started:
            self.g.add((u, PROV["startedAtTime"], Literal(started, datatype=XSD.dateTime)))
        if ended:
            self.g.add((u, PROV["endedAtTime"], Literal(ended, datatype=XSD.dateTime)))
        if commit:
            self.g.add((u, PROV["value"], Literal(commit)))
        return u
