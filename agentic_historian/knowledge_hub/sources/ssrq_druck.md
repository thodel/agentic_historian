# SSRQ, Druckbände — Bestand `ssrqdruck`

## Quelle und Rechte

Die gedruckten Bände der *Sammlung Schweizerischer Rechtsquellen*, neu gelesen in `thodel/ssrq_print`
(privat), veröffentlicht unter <https://thodel.github.io/ssrq_print_pages/>. Die Editionstexte stehen unter
CC BY-NC-SA 4.0. Im Graphen stehen deshalb **keine Texte**, nur Register, Titel und Datierung (Entscheid
Tobias Hodel, 22.12.2026, `docs/KG_EDITIONEN_PLAN.md` §4.2). Das Regest eines Stücks wird nicht gebaut.

Eingabe ist `vernetzte-vormoderne` (vv) `data/norm/ssrq/`, gelesen aus einem festen Commit von
ssrq_print_pages (`r/data/persons-*.json`, `r/data/places-*.json`, `k/places.json`, `s/documents.json`),
dazu `mentions.json` aus `python -m vv.mentions`. Auf idhefix liegt sie unter `{db_dir}/vv/ssrq/` und
`{db_dir}/vv/mentions.json`.

**Ohne die TEI-Bände.** Die 5 577 Stücke aus editio-data (`extra.edition == "digital"`) sind schon im
Bestand `ssrq` und werden hier nicht noch einmal gebaut. Ihre 40 861 Erwähnungen fehlen deshalb, siehe
«Offene Fragen».

## Modell

| vv | Graph |
|---|---|
| Person | E21 `…/ssrqdruck/person/<person…>`, E41 std + Formen, P3 Notiz (Beschreibung im gedruckten Register) |
| Ort | E53 `…/ssrqdruck/place/<place…>`, `geo:lat/long` **nur mit `coord_grade` «sicher»** |
| Stück | E31 `…/ssrqdruck/document/<Band-Nr>`, Gattung P2, Band und Nummer E42, Datierung an der E65 |
| Erwähnung | P67 Stück → Person/Ort (der Registereintrag nennt seine Stücke) |
| `ids.ssrq` | `owl:sameAs` `http://ssrq-sds-fds.ch/Register/#per…`, **dieselbe URI wie `ssrq` und `kf`** |
| `ids.hls` | `owl:sameAs` HLS-Artikel |
| Registerseite | `owl:sameAs` `https://thodel.github.io/ssrq_print_pages/r/eintrag.html#<key>` |

Die Brücke zum Bestand `ssrq` ist die Register-URI. Über sie hängen 9 155 Personen der Druckbände an
den Registerpersonen.

**URIs, die sich nur in der Schreibung unterscheiden.** `bg.slug` macht Grossbuchstaben klein und setzt
für `_` einen Bindestrich. Ohne Gegenmassnahme würden 85 Paare von Stücken zu je einem Knoten verschmelzen,
etwa BE II/11 Nr. 178a und 178A oder BE I/5 «1-2» und «1_2». Der Exporter hat das gemeldet, weil die
Zeitspanne zwei Datierungen bekam. Bei solchen Paaren hängt `_editionen.uri_keys` an beide Kennungen die
ersten acht Zeichen ihres SHA-1 an, das betrifft 170 Stücke. Alle übrigen URIs bleiben lesbar. Personen
und Orte haben keine solchen Paare.

**Tage, die es im Kalender nicht gibt.** BE II/9 Nr. 440 ist «1358 Februar 29» datiert, GR B II/2
Nr. 487 «1550 Februar 29». `xsd:date` kann diese Tage nicht tragen; sie gelten deshalb als ihr Jahr.

## Zahlen (vv b0ef739, ssrq_print_pages 6ba76a6, 22.12.2026)

| | |
|---|---:|
| Tripel | 2 337 396 |
| Personen / mit Brücke | 93 180 / 10 118 (SSRQ-Register 9 155, HLS 1 269) |
| Orte / mit Brücke / mit Koordinaten | 33 247 / 2 335 / 2 880 |
| Stücke / datiert | 43 883 / 42 706 |
| Erwähnungen | 212 391 |
| Laufzeit, Prüfung | 85 s, VALIDE mit SHACL (1 837 547 Eigenschaften geprüft) |

## Zurückgehalten

- 5 577 Stücke der TEI-Bände (schon im Bestand `ssrq`) und ihre 40 861 Erwähnungen.
- 8 118 Regeste (Editionstext, NC).
- 2 559 Koordinaten «wahrscheinlich» und 1 475 «möglich»: Zuordnungen über Ortsnamen, nicht sicher.
- 80 513 Ortsangaben bei Personen (Kanton des Bandes, kein Registerort).
- 136 Datierungen ohne lesbares Jahr, als Notiz an der E65.

## Stichprobe der Brücken

10 zufällige Personen mit `ids.ssrq` (Seed 964), verglichen mit dem SSRQ-Register (`ssrq.get_person`):
Bei allen 10 stimmt der Name, bei 8 sind die Jahre verträglich. Bei zweien weichen sie ab:

- **Heinrich Andres** (per011351): im Druck 1491, im Register 1465.
- **Agnes von Sulz** (per017728): im Druck 1441–1540, im Register 1465. Ein Zeitraum von 100 Jahren
  spricht dafür, dass der Eintrag im Superregister mehrere Personen zusammenfasst. Das ist eine Frage an
  ssrq_print, nicht an den Graphen.

Das Personenregister der SSRQ hat selbst Dubletten (ssrq_print#6, Prüfung vom 21.12.2026: 3 sichere
Paare). Über die Brücke erscheinen sie im Graphen, bis das Register bereinigt ist.

## Offene Fragen

- Die Erwähnungen in den TEI-Bänden könnten auf die E31 des Bestands `ssrq` zeigen statt wegzufallen.
  Dazu müssten die vv-Kennungen («SSRQ-FR-I_2_8-1-1») auf die Dokument-URIs von `ssrq.py` abgebildet
  werden, auch bei weiteren Überlieferungen.
- Familien, Organisationen, Ämterlisten und die strukturierten Registeraussagen (Rolle, Herkunft,
  Verwandtschaft) aus ssrq_print fehlen in vv und hier.
- Die Ebene `links` liest `ssrqdruck` mit. Kandidaten für diese Personen gibt es aber erst, wenn
  `ebene.tsv` neu gerechnet ist.
