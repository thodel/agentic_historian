# QSG, Register und Stücke — Bestand `qsgreg`

## Quelle und Rechte

*Quellen zur Schweizer Geschichte*, neu gelesen in `thodel/qsg_print`, veröffentlicht unter
<https://thodel.github.io/qsg_print_pages/>. Im Graphen stehen nur die freigegebenen Bände: Alte Folge
ohne Bd. 11, 12, 19 (nach 1798) und 15/2 (Rechte ungeklärt), Neue Folge I/1–2, II/1–2, III/5–6
(gemeinfrei laut Rechteblatt). Die Bände sind gemeinfrei, die Aufbereitung steht unter CC BY 4.0
(Tobias Hodel, 17.12.2026).

Eingabe ist `vernetzte-vormoderne` (vv) `data/norm/qsg/` (aus `g/register.json` und `s/stuecke.json`
eines festen Commits von qsg_print_pages), dazu `mentions.json` aus `python -m vv.mentions`. Auf idhefix:
`{db_dir}/vv/qsg/` und `{db_dir}/vv/mentions.json`.

## Modell

| vv | Graph |
|---|---|
| Person | E21 `…/qsgreg/person/<p…>`, E41 std + Formen, P3 Notiz, E67/E69 (Lebensjahre aus dem Register) |
| Ort | E53 `…/qsgreg/place/<p…|n…>`, `geo:lat/long`, wo qsg_print Koordinaten hat (mit `coord_grade` nur «sicher», seit 22.12.2026) |
| Stück | E31 `…/qsgreg/document/<Band-Nr>`, Gattung P2, Band und Nummer E42, Datierung an der E65 |
| Erwähnung | P67 Stück → Person/Ort (Registerseite → Stück auf dieser Seite) |
| `ids` | `owl:sameAs` HLS, GND, Wikidata, SSRQ-Register |
| Registerseite | `owl:sameAs` `https://thodel.github.io/qsg_print_pages/g/#<key>`, **dieselbe Form wie `qsg_ratslisten`** |

Die Brücke zum Bestand `qsg` (Zürcher Ratslisten) ist die Register-URI: Alle 143 Register-URIs des
Live-Teils `qsg_ratslisten.nt` kommen in `qsgreg` vor (gemessen 20.12.2026).

## Zahlen (vv b0ef739, 20.12.2026)

| | |
|---|---:|
| Tripel | 399 396 |
| Personen / mit Brücke | 11 315 / 420 |
| Orte / mit Brücke / mit Koordinaten | 6 515 / 1 839 / 2 708 |
| Stücke / datiert | 7 581 / 6 294 |
| Erwähnungen | 36 582 |
| Lebensdaten | 353 |
| Laufzeit, Prüfung | 7 s, VALIDE (SHACL auf der Fixture) |

## Zurückgehalten

- 1 196 Koordinaten der Stufe «wahrscheinlich» (seit 22.12.2026, mit `ssrqdruck`): nicht gebaut. Davor standen sie im Graphen; der Teil hat seither 395 808 Tripel und 1 512 Orte mit Koordinaten.
- 1 271 Orte mit einem Vorschlag von vv (`cands`, «wahrscheinlich»/«möglich»), der von der eigenen Kennung abweicht: nicht gebaut.
- 34 341 Registerverweise, die vv keinem Stück zuordnen kann (Seite ohne eindeutiges Stück, oder ein zurückgehaltener Band); sie fehlen schon in `mentions.json`.

## Stichprobe der Brücken

12 zufällige Personen mit Wikidata-Kennung, verglichen mit Label und Lebensdaten in Wikidata: 11 stimmen.
**Rudolf Brun** (Q117092, † 1360) hat im QSG-Register Belege bis 1388. Vermutlich fasst der Eintrag zwei
Personen zusammen; das ist eine Frage an qsg_print und nicht an den Graphen.

## Offene Fragen

- Schlüssel `qsgreg` neben `qsg` (Ratslisten), oder die Ratslisten unter `qsgreg` zusammenlegen?
- Kommt die Neue Folge nach der Einigung mit der SGG dazu, folgt sie über einen neuen vv-Stand ohne Änderung am Code.
