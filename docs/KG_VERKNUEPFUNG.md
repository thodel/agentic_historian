# Verknüpfungen zwischen den Beständen: Schritte 1–4, gemessen

Stand 20.12.2026, Live-Graph Bau 0ef6928 (12 003 753 Tripel, 238 956 Personen in 12 Beständen).
Code in `agentic_historian/knowledge_hub/verknuepfung/`, Tests in `tests/test_kg_23_verknuepfung.py`.
Die Schritte 1–4 erzeugen Kandidaten mit Stufe und Belegen und messen sie. Schritt 5 schreibt `stark` und
`mittel` als eigene Ebene `links` in einen eigenen benannten Graphen, **nie als `owl:sameAs`**; im Bau aus,
bis `KG_LINKS=1` gesetzt ist.

Regel (vv, Tobias 18.11.2026): «sicher» bleibt einer gemeinsamen Kennung aus der Quelle vorbehalten.
Die Stufen hier heissen darum `stark`, `mittel` und `schwach`.

## Ausgangslage

Heute teilen 23 196 Personenpaare aus zwei Beständen ein `owl:sameAs`-Ziel (das **Gold**), ohne die
Registerseiten von qsg_print. Die Suche nach Kandidaten sieht diese Kennungen nie. Gemessen wird erstens,
wie viele Goldpaare sie allein aus Namen und Jahren wiederfindet (**Recall**). Zweitens: Wo beide
Personen eine Kennung desselben Schemas haben (HLS, GND, Wikidata, SSRQ-Register, VIAF, histhub), sagt
diese, ob ein Kandidat stimmt (**Präzision**, auf diesem Teil).

## Schritt 1: Nennungen in Stücken mit gleichem Wortlaut (`wortlaut.py`)

Eingang: vv `links/same_documents.csv`, nur Stufe «sicher» (2 052 Stückpaare über Editionen hinweg),
dazu `mentions.json`. Wer in beiden Fassungen eines Stücks genannt ist, wird nach Namen 1:1 zugeordnet.

| | |
|---|---:|
| Stückpaare mit Nennungen auf beiden Seiten | 709 von 2 052 (QW und EA haben noch kein Register) |
| Kandidaten | 224 (Bullinger–QSG 138, KF–SSRQ 44, QSG–SSRQ 34, …) |
| `stark` | 158; davon 46 über Kennungen prüfbar: **46 richtig, 0 falsch** → 112 neue Brücken |
| `mittel` / `schwach` | 36 / 30 |

Nebenbefund: Ulrich Klingenfuss (KF `per000604`, SSRQ `per026001`) steht offenbar zweimal im SSRQ-Register.

## Schritt 2: Wirkungsfenster aus datierten Erwähnungen (`fenster.py`)

Je Person das früheste und späteste datierte Stück, das sie nennt, von ihr ist oder an sie geht (P67,
P14, E13). Zwei Fallen, beide gemessen und behoben:

- **Lexika datieren Artikel mit dem Erscheinungsjahr.** Das HBLS lieferte für alle 66 502 Personen
  Jahre um 1921–1934, das HLS Jahre ab 2000. Für HLS, HBLS, MLS und SIKART zählen darum nur Lebensdaten.
- **Listen haben ein Dokument für alle Jahre.** Für den Zürcher Rat (`zhrat`) und die Ratslisten (`qsg`)
  zählen darum die Amtszeiten (C5).

| Bestand | Personen | mit Lebensdaten | mit Jahresangabe (Lebensdaten oder Fenster) |
|---|---:|---:|---:|
| dodis | 64 352 | 7 138 | **52 346** |
| bullinger | 6 043 | 0 | **5 966** |
| escher | 3 710 | 0 | **3 570** |
| kf | 5 260 | 311 | **5 049** |
| ssrq | 27 996 | 2 421 | **8 948** |
| qsgreg | 11 315 | 181 | **4 879** |
| zhrat | 2 064 | 1 147 | 2 064 |

**Ein Fenster ist keine Lebenszeit.** Bullinger nennt 1541 Dagobert I. (†638), Dodis 2005 Jacques de
Saussure (†1969). Eine Nennung sagt nur: Die Person war vor dem letzten Beleg geboren
(`karten.compatible`, Toleranz 5 Jahre vor der Geburt). Für Karten ganz ohne Jahre gilt die **Epoche des
Bestands** (2.–98. Perzentil seiner Jahre): Dodis beginnt 1848, das SSRQ-Register endet um 1850.

## Schritt 3: Personenkarten, Namensschlüssel, Embeddings, Recall (`karten.py`)

Karte = Bezeichnung, Namensformen, Jahre, Rolle. Erster Weg zu Kandidaten: Blöcke nach gefaltetem
Nachnamen, dann Paare aus verschiedenen Beständen mit verträglicher Zeit und Namensähnlichkeit ≥ 0.85
(`namen.similarity`).

Recall der Namensschlüssel, Schritt für Schritt (jeder Schritt ein gemessener Fehler):

| Fassung | Kandidaten | Gold gefunden | Recall |
|---|---:|---:|---:|
| erste | 97 568 | 13 601 | 58,6 % |
| Vorauswahl über die Bezeichnung statt die kürzeste Form; `@de` aus den SSRQ-Namen | 164 657 | 18 751 | 80,8 % |
| Nennung ≠ Lebenszeit (Dagobert) | 169 680 | 19 609 | 84,5 % |
| Nachnamensschlüssel nicht unter 3 Buchstaben (Hotz); Stoppwörter gefaltet («uon») | 174 865 | 19 922 | 85,9 % |
| Vornamen allein keine Namensform; Epoche des Bestands | **144 151** | **19 849** | **85,6 %** |

Recall je Bestandspaar (letzte Fassung, Namen allein): HLS–Dodis 92 %, KF–SSRQ 94 %, HLS–MLS 90 %,
HLS–Escher 89 %, HLS–SIKART 87 %, HLS–HBLS 84 %, HLS–SSRQ 84 %, Bullinger–HLS 74 %.

**Embeddings** (qwen3-embedding-4b über GPUStack, auf 256 Dimensionen gekürzt, top-20 aus anderen
Beständen mit verträglicher Zeit). Rechenzeit: 238 956 Karten in rund 50 Minuten mit einem einzigen
Arbeiter (≈ 80 Karten/s), die Nachbarsuche ≈ 10 Minuten auf dem Mac.

| Weg | Kandidaten | Gold gefunden | Recall |
|---|---:|---:|---:|
| Namen | 144 170 | 19 842 | 85,5 % |
| Embeddings | 3 890 250 | 22 478 | **96,9 %** |
| vereinigt | 3 924 275 | 22 682 | **97,8 %** |

Je Bestandspaar (vereinigt): HBLS–HLS 100 %, Dodis–HLS 100 %, HLS–MLS 99 %, HLS–SIKART 98 %, HLS–SSRQ 98 %,
KF–SSRQ 97 %, Bullinger–HLS 97 %, Dodis–Escher 94 %. Embeddings sind ein **Netz für den Recall**: Sie
finden fast alles, schlagen dafür aber 27-mal mehr Paare vor. Ihre Ähnlichkeit ist zugleich das beste
einzelne Merkmal für die Bewertung (Schritt 4).

**Das Gold hat selbst Fehler:** Bullingers «Lelio Sozzini» teilt eine Kennung mit HLS «Mino Celsi».

## Schritt 4: Bewerten (`bewerten.py`)

Merkmale: Namensähnlichkeit, Häufigkeit des Nachnamens, gleiche Geburt/Tod (±1), Widerspruch in den
Jahren, Abstand einer Nennung vom Tod (über 60 Jahre: nie `mittel`), Zeitverträglichkeit, gleiche Rolle.

Ohne Embeddings (nur Namen):

| Stufe | Paare | über Kennung geprüft | richtig | falsch | **Präzision** | ohne Kennung (neu) |
|---|---:|---:|---:|---:|---:|---:|
| `stark` | 13 656 | 9 172 | 9 165 | 7 | **99,9 %** | 4 484 |
| `mittel` | 25 742 | 10 919 | 7 201 | 3 718 | 65,9 % | 14 823 |
| `schwach` | 104 753 | 16 202 | 3 414 | 12 788 | 21,1 % | 88 551 |

Präzision von `mittel` nach Embedding-Ähnlichkeit (Paare mit Kennung): ≥ 0.95 → 94,5 %, ≥ 0.90 → 88 %,
≥ 0.85 → 71 %, ≥ 0.80 → 49 %, darunter 38 %. Darum ist die Ähnlichkeit jetzt Merkmal: `mittel` unter 0.88
wird `schwach`; `schwach` mit Ähnlichkeit ≥ 0.95 und Name ≥ 0.80 wird `mittel`. Die Ähnlichkeit wird für
jedes Kandidatenpaar aus den Vektoren gerechnet, auch für die nur über Namen gefundenen.

**Endstand** (Namen + Embeddings, Embedding als Merkmal):

| Stufe | Paare | über Kennung geprüft | richtig | falsch | **Präzision** | ohne Kennung (neu) |
|---|---:|---:|---:|---:|---:|---:|
| `stark` | 14 205 | 9 406 | 9 399 | 7 | **99,9 %** | **4 799** |
| `mittel` | 13 681 | 5 260 | 4 464 | 796 | **84,9 %** | **8 421** |
| `schwach` | 3,9 Mio. | | | | 1,5 % | |

Goldpaare in `stark` oder `mittel`: 13 918 von 23 196. Der Rest steckt in `schwach`: Präzision ging hier vor Recall.
Neue `stark`-Paare: HBLS–HLS 2 243, HBLS–SIKART 986, HBLS–Zürcher Rat 402, HBLS–SSRQ 250, Dodis–HBLS 219,
Dodis–HLS 205. Neue `mittel`-Paare: HBLS–HLS 1 225, Dodis–HLS 840, HBLS–SSRQ 835, QSG–SSRQ 653.

- **Die 7 Fehler in `stark`** sind mindestens zur Hälfte **doppelte Items in Wikidata/GND**, keine falschen
  Zuordnungen: Bottschuch, Wickart und Sautter haben je ein zweites Wikidata-Item (aus SIKART angelegt),
  Egli zwei GND-Sätze.
- **Neue `stark`-Paare von Hand gelesen: 30 von 30 richtig** (Stichprobe vor den Embeddings).
- **`mittel` von Hand gelesen** (30 Paare ohne Kennung, nach allen Korrekturen): etwa 18 richtig, 5 falsch,
  7 unentscheidbar. Fehlertypen: eine Seite ohne Jahre bei häufigem Namen; Gleichnamige über Jahrhunderte.
  Zwei Korrekturen kamen aus diesem Lesen (Vornamen allein, Epoche des Bestands).

**LLM-Richter** (qwen3.8-27b, ohne Thinking, ein Aufruf nach dem anderen) auf 150 Paaren aus der
Zwischenzone, je zur Hälfte richtig und falsch nach Kennung:

| Anweisung | sagt «gleich» richtig | findet der richtigen Paare | «verschieden» falsch |
|---|---:|---:|---:|
| v1 | 44 von 49 (90 %) | 59 % | 3 |
| v2 (Nennung ≠ Lebenszeit; ohne Jahre bei häufigem Namen «unklar») | 37 von 42 (88 %) | 49 % | 2 |

Hochgerechnet auf den Anteil richtiger Paare in `mittel` vor den Embeddings (≈ 66 %) ist «gleich» dort zu etwa **94 %**
richtig. Von den 5 falschen «gleich» sind 3 KF↔SSRQ-Paare, bei denen das SSRQ-Register dieselbe Person
offenbar unter zwei Nummern führt (wie Klingenfuss); echte Fehler: Winkelried und Oertli (Escher-Karte ohne Jahre).

## Schritt 5: die Ebene `links` (`verknuepfung/ebene.py`, `sources/links.py`)

Entscheid Tobias 21.12.2026: **eigene Ebene, nie `owl:sameAs`.** Der Bot bildet Cluster weiterhin nur aus
gemeinsamen Kennungen; die Ebene ändert daran nichts.

**Eingabe** `ebene.tsv` (2 MB), gebaut aus `kandidaten.jsonl` und `wortlaut.tsv`:

| | Paare |
|---|---:|
| Schritt 4 `stark` ohne Kennungsurteil | 4 799 |
| Schritt 4 `mittel` ohne Kennungsurteil | 8 421 |
| Schritt 1 `stark` ohne Kennungsurteil, beide Seiten Bestände | 108 |
| **Zeilen** (Paare aus beiden Schritten zusammengelegt) | **13 275** (4 907 `stark`, 8 368 `mittel`) |

Ausgelassen: Paare mit Kennungsurteil «ja» (schon über `owl:sameAs` verbunden) oder «nein» (eine Kennung
widerspricht); Schritt 1 `mittel` und `schwach` (nicht gemessen); Paare mit St. Gallen oder Thun (noch kein Bestand).

**Modell** je Paar, im benannten Graphen `https://tei.dh.unibe.ch/id/graph/links`:

```turtle
ah:links/link/<sha1(a, b)>  a crm:E13_Attribute_Assignment ;
    crm:P140_assigned_attribute_to  <Person a> ;      # a < b, die Aussage ist symmetrisch
    crm:P141_assigned               <Person b> ;
    crm:P177_assigned_property_of_type  ah:links/link-type/moeglicherweise-dieselbe-person ;
    crm:P2_has_type                 ah:links/link-grade/stark ;   # oder …/mittel
    crm:P3_has_note  "Name 1.00; Embedding 0.93 | in 3 Stücken mit gleichem Wortlaut beide genannt (…)" ;
    prov:wasGeneratedBy  ah:links/build/<commit> ;
    prov:wasDerivedFrom  ah:dataset/links .
```

Gegen den heutigen Personenbestand: **13 248 Verknüpfungen, 105 998 Tripel**, 27 Paare zurückgehalten
(SSRQ-Personen aus vv, die das Register im Graphen nicht führt). Die Ebene allein ist nach der KG-6-Prüfung
gültig; ihre Personen typisieren die Bestände.

**Im Bau** (`bestand_build.LAYERS`): Schalter `KG_LINKS=1`, **aus ohne ihn**; liest die Personen aller
Bestände und `{db_dir}/links/ebene.tsv` (`KG_LINKS_TSV`). Die Datei ist Teil des Fingerprints: eine neue
Fassung löst den nächsten Bau aus. Lizenz der Ebene CC BY 4.0 (bestätigt von Tobias 21.12.2026).

**Abfrage**, z. B. alle Kandidaten einer Person:

```sparql
PREFIX crm: <http://www.cidoc-crm.org/cidoc-crm/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?andere ?stufe ?belege WHERE {
  GRAPH <https://tei.dh.unibe.ch/id/graph/links> {
    { ?l crm:P140_assigned_attribute_to <PERSON> ; crm:P141_assigned ?andere }
    UNION { ?l crm:P141_assigned <PERSON> ; crm:P140_assigned_attribute_to ?andere }
    ?l crm:P2_has_type/rdfs:label ?stufe ; crm:P3_has_note ?belege }
}
```

**Deploy (mit Go):** `ebene.tsv` nach `~/mcp/data/links/` auf idhefix, `KG_LINKS=1` in
`~/.config/qlever/env`, Repo pullen; der nächste nächtliche Bau (oder `refresh_bestand.sh`) baut sie.

**Offen:**
- Funde an die Bestände melden: doppelte Einträge im SSRQ-Register (KF↔SSRQ), doppelte Wikidata-Items aus
  SIKART, ein falsches Goldpaar (Sozzini/Celsi).
- Bot und Personenseite: «möglicherweise dieselbe Person» anzeigen (heute liest der Bot nur `owl:sameAs`).
- `ebene.tsv` neu rechnen, wenn ein Bestand dazukommt (Karten, Embeddings: ≈ 1 h auf dem Mac).

## Dateien (nicht im Repository)

`_work/ah-editionen-data/links/`: `wortlaut.tsv/.json`, `fenster.tsv`, `karten.jsonl`, `gold.tsv`, `ids.json`,
`kand_namen.json`, `kand_embed.json`, `karten.npy`, `embed.sqlite`, `recall.json`, `kandidaten.jsonl`,
`stufen.json`, `richter*.json(l)`, `lesen.tsv`, `ebene.tsv`.
