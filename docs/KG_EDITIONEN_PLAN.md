# Die neu gelesenen Editionen im Bestandsgraphen — Plan

Stand 20.12.2026. Ziel: die Druckeditionen (SSRQ-Druck, QSG, QW, EA) und die übrigen Quellen von
`vernetzte-vormoderne` (Missiven St. Gallen und Thun, Turmbücher) nach dem Verfahren von
`KG_BESTAND_PUBLIZIEREN.md` (Anleitung vom 20.12.2026) in den Bestandsgraphen bringen.

## 1. Ansatz: ein Eingang, ein Exporter-Kern

`thodel/vernetzte-vormoderne` (vv) bringt alle diese Quellen schon in **ein** Format:
`data/norm/<quelle>/{persons,places,documents}.jsonl`, an einen Commit der Quelle gebunden
(`config/sources.toml`), dazu die Erwähnungen Person/Ort → Stück aus `python -m vv.mentions`
(nur was die Quelle selbst zuweist, nichts nach Namen).

Darum **ein** gemeinsamer Kern `sources/_editionen.py` und je Bestand ein dünnes Modul
(`qsg_register.py`, `ssrq_druck.py`, …), das nur Schlüssel, Bezeichnung, Lizenz und die URI-Regeln
seiner Brücken festlegt. Gleiches Modell für alle:

| vv | Graph |
|---|---|
| Person (`persons.jsonl`) | E21, Name std + Formen als E41, `note` P3, Geburt/Tod E67/E69, `occupation` |
| Ort (`places.jsonl`) | E53 mit `geo:lat/long`, wenn die Quelle Koordinaten hat |
| Stück (`documents.jsonl`) | E31, Datierung an der E65, Gattung (`kind`) als P2 E55, Band/Nr. als E42 |
| Erwähnung (`mentions.json`) | P67 Stück → Person/Ort |
| `ids` (aus der Quelle, «sicher») | `owl:sameAs` (HLS, GND, Wikidata, SSRQ-Register, histhub, VIAF) |
| `cands` (wahrscheinlich/möglich) | **nicht** gebaut, gezählt in `withheld` |
| `url` der Edition | `owl:sameAs` auf die Registerseite (thodel.github.io, schon zugelassen) |

Die Eingabe auf idhefix: `{db_dir}/vv/<quelle>/` (die drei JSONL-Dateien) und
`{db_dir}/vv/mentions.json`, erzeugt lokal in einem vv-Checkout und mit `sha256sum` geprüft abgelegt.
Bullinger und Königsfelden sind schon eigene Bestände und werden **nicht** ein zweites Mal gebaut.

## 2. Die Bestände

Gemessen am vv-Stand b0ef739 (20.12.2026).

| Bestand | Schlüssel (Vorschlag) | Personen | Orte | Stücke | Erwähnungen | Brücken (Personen) | Rechte | Reihenfolge |
|---|---|---:|---:|---:|---:|---|---|---|
| QSG, Register + Stücke (AF + 6 freie NF-Bände) | `qsgreg` | 11 315 | 6 515 | 7 581 | 36 582 | GND 346, WD 410, HLS 337, SSRQ 36; dazu die Register-URI → Ratslisten (`qsg`) | Aufbereitung CC BY 4.0 (Tobias 17.12.) | **1** |
| SSRQ, Druckbände (ohne die 5 577 Stücke aus editio-data, die schon im Bestand `ssrq` sind) | `ssrqdruck` | 93 180 | 33 247 | 43 883 | 253 252 | SSRQ-Register 9 155, HLS 1 269 | Editionstexte CC BY-NC-SA; Register/Verknüpfung ssrq_print | 2 — **Entscheid** |
| EA, Stücke | `ea` | – | – | 12 840 | – | keine (kein Register in vv) | gemeinfrei | 3, Register später aus `ea_print_pages/r/` |
| QW, Stücke | `qw` | – | – | 5 060 | – | keine (Superregister `g/` noch nicht in vv) | SGG, Datenlizenz **offen** | 4 — **Entscheid** |
| Missiven St. Gallen | `sgmissiven` | 1 187 | 449 | 4 089 | 10 058 | SSRQ 486, histhub 387, GND 176, HLS 112 | Register CC BY-NC 4.0 (Stadtarchiv) | 5 — **Entscheid** |
| Missiven Thun | `thun` | 4 123 | 1 210 | 2 549 | 8 920 | HLS 15 | CC BY-SA 4.0 → **Ebene** (eigener Graph) | 6 |
| Berner Turmbücher | `turm` | 12 523 | 0 | 8 689 | 13 167 | keine | Register ungeprüft; GT gesperrt bis 1.7.2027 | 7 — **Entscheid** |
| FRB | – | | | | | | privat, nicht öffentlich | nicht jetzt |

Tripel geschätzt: SSRQ-Druck 3–4 Mio., alle übrigen zusammen unter 2 Mio. Platz auf idhefix reicht (95 GB frei).

## 3. Vorgehen je Bestand (nach KG_BESTAND_PUBLIZIEREN §4)

1. Modul + `sources/<name>.md` (Quelle, Rechte, Modell, Zahlen, Zurückgehaltenes, offene Fragen).
2. Eintrag in `bestand_build.SOURCES`, Test `tests/test_kg_<n>_<name>.py` mit Fixture in den Zeilenformen von vv, Gegenprobe.
3. Voller Lauf lokal mit `--validate` (SHACL auf der Fixture), Zahlen festhalten, schwächste Brücken lesen.
4. PR, CI, **Go von Tobias**, Eingabe ablegen, `plan()` ohne `missing`, Bau, `--status`, Stichprobe.
5. ch-h-bot `HOLDINGS` + Test, Deploy mit Go.

## 4. Was Tobias entscheiden muss

1. **Schlüssel.** `qsg` gehört schon den Ratslisten. Vorschlag: neuer Bestand `qsgreg`; die Personen
   beider tragen dieselbe Register-URI und fallen im Bot darüber zusammen. (Ein gemeinsamer Schlüssel
   ergäbe doppelte Tripel über zwei Teile, und die Prüfung «Endpunkt = Manifest» schlüge fehl.)
2. **SSRQ-Druck öffentlich im Graphen?** *Entschieden 22.12.2026: ja, ohne Texte (kein Regest).* NC-Lizenz der Editionstexte; der Graph enthält keine Texte,
   nur Register, Titel und Datierung.
3. **QW:** erst nach Einigung mit der SGG über die Datenlizenz — oder jetzt schon, weil die Website öffentlich ist?
4. **Missiven SG (NC)** und **Turmbücher (ungeprüftes Modellregister)**: hinein, als Ebene, oder draussen?
5. **vv-«sicher»-Zusammenführungen** (1 239 + 111 über Konkordanz) als eigene `owl:sameAs`-Ebene? Vorschlag: später, als Layer.

## 5. Stand der Umsetzung

- [x] Bestandsaufnahme, Erwähnungen gemessen (dieser Plan)
- [x] `_editionen.py` + `qsg_register.py`, Fixture-Test (Gegenproben bestanden), voller Lauf QSG: 399 396 Tripel, VALIDE, Brücke zu den Ratslisten 143/143 (`sources/qsg_register.md`)
- [x] SSRQ-Druck: Entscheid 2 am 22.12.2026 (hinein, ohne Texte); `ssrq_druck.py`, voller Lauf 2 337 396 Tripel, VALIDE mit SHACL (`sources/ssrq_druck.md`). Dabei im Kern: nur sichere Koordinaten (`coord_grades`), Regest abschaltbar (`with_regest`), URIs bei Kennungen, die sich nur in der Schreibung unterscheiden (`uri_keys`), Tage, die es nicht gibt. Für `qsgreg` heisst das: 1 196 «wahrscheinliche» Koordinaten fallen weg.
- [ ] EA, QW, Missiven, Thun, Turm (nach Entscheiden)
