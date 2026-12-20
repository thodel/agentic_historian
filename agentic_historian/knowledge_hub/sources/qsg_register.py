"""qsg_register.py — die Quellen zur Schweizer Geschichte (Neulesung qsg_print) als Bestand «qsgreg».

    python -m knowledge_hub.sources.qsg_register --norm vv/qsg --mentions vv/mentions.json --out build/qsg_register.nt --validate

Register (Personen, Orte) und Stücke der veröffentlichten Bände — Alte Folge ohne 11, 12, 19
und 15/2, Neue Folge I/1–2, II/1–2, III/5–6 —, wie ``vernetzte-vormoderne`` sie aus
``thodel/qsg_print_pages`` (``g/register.json``, ``s/stuecke.json``) liest. Die Erwähnungen
kommen aus den gedruckten Registern: eine Seite zählt für das Stück auf ihr (``vv.mentions``).

**Brücke zu den Ratslisten.** Die Personen tragen als ``owl:sameAs`` dieselbe Register-URI
(``…/qsg_print_pages/g/#p…``), die ``qsg_ratslisten`` (Bestand «qsg») seinen Personen gibt;
darüber fallen sie im Bot zusammen. Ein eigener Schlüssel statt «qsg», weil zwei Teile mit
demselben Knoten doppelte Tripel ergäben (die Prüfung «Endpunkt = Manifest» zählt sie einmal).

Abbildung, Zahlen und offene Fragen: ``qsg_register.md``.
"""

from __future__ import annotations

import re
import sys
from typing import Optional

from knowledge_hub.sources import _editionen as ed_
from knowledge_hub.sources.qsg_ratslisten import BASE

_KEY = re.compile(r"#([a-z][0-9a-f]{8})$")


def register_url(record: dict) -> Optional[str]:
    """Dieselbe Form wie ``qsg_ratslisten.register_url`` («…/g/#p…»), nicht die ``url`` von vv
    («…/g/index.html#p…»): sonst sähe der Bot zwei Kennungen."""
    m = _KEY.search(record.get("url") or "") or _KEY.search("#" + record.get("local_id", ""))
    return f"{BASE}/g/#{m.group(1)}" if m else record.get("url")


EDITION = ed_.Edition(
    key="qsgreg",
    label="Quellen zur Schweizer Geschichte, Register und Stücke (Neulesung qsg_print)",
    source="qsg",
    uri=BASE + "/",
    licence="Aufbereitung CC BY 4.0 (Tobias Hodel, 17.12.2026); Bände gemeinfrei",
    register_url=register_url,
)


def export(*args, **kw):
    return ed_.export(EDITION, *args, **kw)


def main(argv: Optional[list[str]] = None) -> int:
    return ed_.main(EDITION, argv)


if __name__ == "__main__":
    sys.exit(main())
