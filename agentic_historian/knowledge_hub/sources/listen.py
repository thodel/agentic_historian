"""listen.py — Listen aus Editionen und Forschung als Eingang des Bestandsgraphen.

Eine Liste (Ratsliste, Ämterbuch, Mitgliederverzeichnis, Steuerrodel, die Tabelle
einer Dissertation) sagt immer dasselbe: *in Abschnitt A — meist eine Zeit — hatte
der Name N die Rolle R in der Gruppe G*. Dieses Modul macht daraus Graph; was eine
bestimmte Liste ist (wie sie gedruckt ist, wie ihre Namen auf Personen kommen),
weiss ihr Adapter (zuerst ``qsg_ratslisten``).

**Die Liste → E31**, mit ``owl:sameAs`` auf ihre Ausgabe. Sie nennt jede Person
(``P67``) und weist ihr die Rolle zu (E13 über ``Build.role``; mit ``KG_FACTOIDS=1``
dazu das Factoid der Quelle).

**Jeder Eintrag → sdh-slc:C5 Membership**: Person P1, Gruppe P2, Rolle als
Mitgliedschaftstyp P3, Zeit P4 — **eine Mitgliedschaft je Amtszeit** (``key`` = der
Abschnitt der Liste), weil dieselbe Person Jahr für Jahr neu gewählt wird. Hat der
Eintrag eine zweite Gruppe (der Zunftmeister vertritt seine Zunft im Rat), bekommt
er dort eine zweite Mitgliedschaft derselben Zeit. Gedruckte Form, Seite und
Merkmale (neu gewählt, Ritter, Rang) stehen als Notiz an der Mitgliedschaft.

**Personen** kommen in zwei Arten:

- *verknüpft*: der Adapter hat den Namen einer Person eines Registers zugeordnet
  (mit Beleg, nie über den Namen allein); sie trägt dessen Schlüssel und dessen
  ``owl:sameAs`` (HLS, Wikidata, GND) — darüber fällt sie mit den anderen Beständen
  in eine Gruppe;
- *nur aus der Liste*: kein Register kennt sie; der Adapter fasst gleiche Namen
  derselben Liste zu einer Person zusammen und sagt das in einer Notiz. Sie bekommt
  kein ``sameAs`` — wer sie mit einem anderen Bestand gleichsetzt, tut das später
  mit eigenem Beleg.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Optional

from rdflib import URIRef

from knowledge_hub import bestandsgraph as bg
from knowledge_hub.bestandsgraph import CRM


@dataclass
class ListGroup:
    key: str
    label: str
    group_type: Optional[str] = None
    part_of: Optional[str] = None        # Schlüssel der umfassenden Gruppe (Natalrat → Kleiner Rat)


@dataclass
class ListPerson:
    key: str
    label: str
    linked: bool                         # einem Register zugeordnet (True) oder nur aus der Liste
    same_as: list[str] = field(default_factory=list)
    names: Counter = field(default_factory=Counter)   # gedruckte Formen
    notes: list[str] = field(default_factory=list)


@dataclass
class ListEntry:
    section: str                         # «1473 Natales» — trennt die Amtszeiten
    group: str                           # Schlüssel einer ListGroup
    role: str                            # «Zunftmeister», «Bürgermeister»
    name: str                            # wie gedruckt
    person: Optional[str] = None         # Schlüssel einer ListPerson
    begin: Optional[int | str] = None     # Jahr oder Tag («1472-12-25»)
    end: Optional[int | str] = None
    page: Optional[int] = None
    subgroup: Optional[str] = None       # zweite Gruppe derselben Amtszeit (die Zunft)
    flags: tuple[str, ...] = ()
    note: Optional[str] = None


def add_list(b: bg.Build, doc: URIRef, entries: Iterable[ListEntry],
             persons: dict[str, ListPerson], groups: dict[str, ListGroup]) -> Counter:
    """Schreibt Gruppen, Personen und Einträge in ``b``; gibt die Zählung zurück."""
    counts: Counter = Counter()
    g_uri: dict[str, URIRef] = {}
    for gr in groups.values():
        g_uri[gr.key] = b.group(gr.key, gr.label, group_type=gr.group_type)
        counts["groups"] += 1
    for gr in groups.values():
        if gr.part_of:
            b.g.add((g_uri[gr.part_of], CRM["P107_has_current_or_former_member"], g_uri[gr.key]))

    p_uri: dict[str, URIRef] = {}
    for p in persons.values():
        u = b.person(p.key, p.label, same_as=p.same_as)
        p_uri[p.key] = u
        for form in sorted(p.names):
            b.name(u, form, kind="Liste")
        for n in p.notes:
            b.note(u, n)
        counts["persons_linked" if p.linked else "persons_list_only"] += 1
        counts["same_as"] += len(p.same_as)

    for e in entries:
        if not e.person:
            counts["entries_without_person"] += 1
            continue
        u = p_uri[e.person]
        b.mention(doc, u)
        b.role(doc, u, e.role)
        bits = [f"«{e.name}»", f"{e.section}"] + ([f"S. {e.page}"] if e.page else []) + list(e.flags)
        for grp in (e.group, e.subgroup):
            if not grp:
                continue
            m = b.membership(u, g_uri[grp], e.role, begin=e.begin, end=e.end, key=e.section)
            b.note(m, "Liste: " + ", ".join(bits))
            if e.note:
                b.note(m, e.note)
            counts["memberships"] += 1
        counts["entries"] += 1
    return counts
