# HBLS im Bestandsgraphen — Abbildung Feld für Feld

Gilt für den Exporter `hbls.py` daneben. Quelle ist die Datenbank des HBLS-MCP (`hbls.db` auf
idhefix, Neubau aus den DigiBern-Scans, OCR mit qwen3.8, `data_version` 2026.12-ocr2).

Gemessen am 20.12.2026 an der ganzen Datenbank:
- **21'632 Artikel:** 9'921 Familien, 4'939 Orte, 2'989 Personen, 2'071 Themen und
  1'712 Verweisartikel.
- **69'124 Familienmitglieder.**
- **8'906 «sichere» Links ins HLS.**

Der Bau ergibt 2'875'487 Tripel, braucht 73 s und ist valide. Die ersten 3'000 Artikel sind
zusätzlich mit SHACL geprüft.

## Wofür

Das HLS löst das HBLS ab. Der Graph soll zeigen, wo beide dieselbe Person, Familie oder
denselben Ort behandeln (ch-h-bot `docs/SOURCE_GATING.md`, Phase 4, und
`docs/KG_SICHERUNG.md`). Die Brücke sind die «sicheren» Links: Der Gegenstand trägt
`owl:sameAs` dieselbe HLS-Adresse `https://hls-dhs-dss.ch/de/articles/<Nummer>/`, die der
HLS-Bestand seinen Gegenständen gibt.

## Feld für Feld

| Feld in `hbls.db` | Geht ein? | Als was | Warum |
|---|---|---|---|
| `articles.stable_id` | ja | Kennung (E42) am Dokument («hbls-artikel») und am Gegenstand («hbls»); Schlüssel der URI | Die numerische `id` wird bei jedem Neubau neu vergeben, `stable_id` nicht. `#` und `~` werden zu `-m` und `-v`, sonst fielen zwei Mitglieder zusammen. |
| `articles.type` = `fam` | ja | Gruppe (E74), Gruppentyp «Familie» | 9'921 Artikel |
| `articles.type` = `geo` | ja | Ort (E53), ohne Koordinate | 4'939 Artikel; das HBLS hat keine Koordinaten. |
| `articles.type` = `bio` | ja | Person (E21) | 2'989 Artikel |
| `articles.type` = `tem` | ja | Thema (E55) | 2'071 Artikel |
| `articles.type` = `verweis` | nein, gezählt | — | 1'712 Verweisartikel («AABERLI s. ABERLI»): ein Hinweis auf einen anderen Artikel, kein Gegenstand. |
| `articles.headword` | ja | Name des Gegenstands; «HBLS: Stichwort» als Name des Dokuments | Aus den Versalien lesbar gemacht: «GRAFFENRIED, von» → «von Graffenried», «LA PALUD, LOUIS DE» → «Louis de La Palud». Schreibvarianten nach dem Komma («SCHMID, SCHMIDT») fallen weg. |
| `articles.volume` | ja | Teil-Datensatz je Band (wie die Lexika des Musiklexikons); Jahr der Erstellung des Dokuments | Erscheinungsjahr aus dem Impressum der Titelseite: 1921, 1924, 1926, 1927, 1929, 1931, 1934, Supplement 1934. |
| `articles.pdf_url` | ja | `owl:sameAs` des Dokuments (Seite im Scan); ohne `#page` am Band | Die Adresse, unter der man den Artikel liest. Dafür kennt die SHACL-Prüfung jetzt `biblio.unibe.ch`. |
| `article_links`, Stufe «sicher» | ja | `owl:sameAs` des Gegenstands oder Mitglieds auf die HLS-Adresse | 8'906 Links: 5'336 Mitglieder, 1'969 Orte, 1'379 Familien, 222 Personen. Über das HLS schliessen 2'412 davon an andere Bestände an (gemessen auf :7019: Escher 1'000, SSRQ 628, Dodis 412, SIKART 400, Musiklexikon 125, Bullinger 124, Königsfelden 71). |
| `article_links`, andere Stufen | nein | — | Live steht nur «sicher» (Entscheid Tobias, 05.12.2026). |
| `members` (Quelle `llm`, `rule`) | ja | Person (E21) mit Mitgliedschaft «Familie» (sdh-slc C5) in der Familie des Artikels; der Artikel nennt sie (P67) | 66'502 Personen. Name: Vorname + Familienname; ausserhalb eines Familienartikels Vorname + «(HBLS: Stichwort)». |
| `members` (Quelle `bio`) | ja | Lebensjahre und Ämter des Personenartikels selbst | Die Zeile beschreibt den Gegenstand des Personenartikels, keine zweite Person. |
| `members.birth_year`, `death_year` | ja, wenn plausibel | Geburt (E67), Tod (E69), je ein Jahr | Nur 500–1934, Tod nicht vor Geburt, höchstens 110 Jahre. 37 Mitglieder fallen weg, darunter «† 8470». Stichprobe am Text (je 400 vor und nach 1500): Lebensdatenmuster 287 bzw. 213, Erwähnungsmuster 0 bzw. 1, Rest unklar. |
| `members.offices` | ja | Social Role Embodiment (sdh-slc C13) mit Zeit; Ort als Notiz «in …» | 131'065 Ämter. Kommt ein Amt bei einer Person mehrfach vor («Herr» zu Billens, zu Palézieux), gibt es einen Knoten ohne Zeit und je Vorkommen eine Notiz. Zwei Zeitspannen an einem Knoten wären falsch. 28 unplausible Amtsjahre fallen weg. |
| `members.kin` | nein, gezählt | — | 24'077 Mitglieder. «Sohn von Nr. 25» zeigt auf eine Nummer im Artikel, die je Zweig neu zählt; eine sichere Zuordnung braucht noch Arbeit. |
| `members.branch_id`, `branches` | nein, gezählt | — | 33'769 Mitglieder in Zweigen. Die Zweige tragen Text («Ein Zweig … verpflanzte sich nach Luzern»), keinen Gegenstand. |
| `members.epithet`, `review`, `text_start`, `text_end` | nein | — | Prüfvermerke des Neubaus und Stellen im Text. |
| `article_text`, `snippet`, `page_texts`, `chunks`, `embeddings` | **nein** | — | Der Graph trägt keine Volltexte. |
| `printed_page`, `column_no` | nein | — | Die Seite steht in der Scan-Adresse; die gedruckte Seitenzahl ist nicht überall gesetzt. |

## Offene Fragen

- **Verwandtschaft.** Die `kin`-Angaben würden Eltern und Kinder (P152) ergeben. Dafür muss
  die Nummer im Artikel sicher auf ein Mitglied zeigen, auch über Zweige hinweg.
- **Ablösung als eigene Kante.** Heute treffen sich HBLS und HLS nur über `owl:sameAs` des
  Gegenstands. Eine Kante «HLS-Artikel löst HBLS-Artikel ab» zwischen den Dokumenten gibt es
  im Vokabular noch nicht.
- **Falsch eingeordnete Artikel.** Einzelne Stichwörter stehen unter der falschen Art,
  etwa «ABSTIMMUNGEN, EIDGENÖSSISCHE» als Person. Der Exporter übernimmt die Art der Quelle.
