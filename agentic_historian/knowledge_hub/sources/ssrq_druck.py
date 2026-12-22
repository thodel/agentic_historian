"""ssrq_druck.py — die Druckbände der SSRQ (Neulesung ssrq_print) als Bestand «ssrqdruck».

    python -m knowledge_hub.sources.ssrq_druck --norm vv/ssrq --mentions vv/mentions.json --out build/ssrq_druck.nt --validate

Superregister (Personen, Orte) und Stücke der gedruckten Bände, wie ``vernetzte-vormoderne``
sie aus ``thodel/ssrq_print_pages`` liest (``r/data``, ``k/places.json``, ``s/documents.json``).
Die Erwähnungen kommen aus den gedruckten Registern: ein Eintrag nennt seine Stücke.

**Ohne editio-data.** Die Stücke der TEI-Bände (``extra.edition == "digital"``) sind schon im
Bestand «ssrq» (``ssrq.py``) und werden hier nicht ein zweites Mal gebaut; ihre Erwähnungen
werden gezählt (``withheld``).

**Keine Texte** (Entscheid Tobias, 22.12.2026, KG_EDITIONEN_PLAN §4.2): die Editionstexte stehen
unter CC BY-NC-SA 4.0. Im Graphen stehen Register, Titel und Datierung, kein Regest.

**Brücken.** Personen mit der Kennung des SSRQ-Personenregisters (``ids.ssrq``) tragen dieselbe
URI wie ``ssrq.py`` und ``kf.py`` (``http://ssrq-sds-fds.ch/Register/#per…``); darüber hängen die
Druckbände an den Registerpersonen des Bestands «ssrq». Dazu HLS-Artikel bei Personen und Orten.
Koordinaten nur mit der Stufe «sicher» (``Edition.coord_grades``).

Abbildung, Zahlen und offene Fragen: ``ssrq_druck.md``.
"""

from __future__ import annotations

import sys
from typing import Optional

from knowledge_hub.sources import _editionen as ed_

BASE = "https://thodel.github.io/ssrq_print_pages"


def skip_document(doc: dict) -> Optional[str]:
    if (doc.get("extra") or {}).get("edition") == "digital":
        return "TEI-Band, schon im Bestand ssrq (editio-data)"
    return None


EDITION = ed_.Edition(
    key="ssrqdruck",
    label="Sammlung Schweizerischer Rechtsquellen, Druckbände: Register und Stücke (Neulesung ssrq_print)",
    source="ssrq",
    uri=BASE + "/",
    licence="Register und Verknüpfung: ssrq_print (Tobias Hodel); Editionstexte SSRQ CC BY-NC-SA 4.0, "
            "im Graphen keine Texte",
    skip_document=skip_document,
    with_regest=False,
)


def export(*args, **kw):
    return ed_.export(EDITION, *args, **kw)


def main(argv: Optional[list[str]] = None) -> int:
    return ed_.main(EDITION, argv)


if __name__ == "__main__":
    sys.exit(main())
