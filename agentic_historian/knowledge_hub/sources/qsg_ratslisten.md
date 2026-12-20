# Listen als Eingang — Proof of Concept mit den Zürcher Ratslisten 1473–1491

Stand 20.12.2026. Quelle: QSG NF II/2, Nr. 1 «Ratslisten von 1473–1491», S. 292–318
(Neulesung `qsg_print`, [Stück B](https://thodel.github.io/qsg_print_pages/v/QSG_NF_II_2/d/B.html)).
Code: `listen.py` (allgemein), `qsg_ratslisten.py` (diese Liste), Tests `tests/test_kg_20_listen.py`.

## Die Frage

Editionen und Forschung enthalten Listen — Ratsbesetzungen, Ämterbücher, Mitglieder-
verzeichnisse, Tabellen in Dissertationen. Eine Liste sagt immer: *in Abschnitt A (einer
Zeit) hatte der Name N die Rolle R in der Gruppe G*. Taugt das als Eingang des
Bestandsgraphen, und wie kommen die Namen auf Personen, ohne zu raten?

## Das Modell

| Liste | Graph |
|---|---|
| die Liste | `E31` mit `owl:sameAs` auf ihre Ausgabe; nennt jede Person (`P67`), weist die Rolle zu (`E13`, mit `KG_FACTOIDS=1` als Factoid) |
| ein Eintrag | `sdh-slc:C5` Membership: Person `P1`, Gruppe `P2`, Rolle als Typ `P3`, Zeit `P4` — **eine je Amtszeit** (neu: `Build.membership(..., key=)`) |
| Zweitgruppe (die Zunft des Zunftmeisters) | zweite C5 derselben Zeit |
| gedruckte Form, Seite, «*» neu gewählt, Herr/Ritter, Rang, alt Bürgermeister, Zuordnungsbeleg | Notiz an der Mitgliedschaft |
| Anmerkung der Edition zum Eintrag (Laufbahn: «1444—1487 im Natalrat») | Notiz an der Mitgliedschaft |
| Gruppen | Kleiner Rat ⊃ Natalrat, Baptistalrat (`P107`); hörnener Rat 1489; Constaffel; 12 Zünfte |

Zeit = die Amtszeit nach **Weihnachtsstil** (Entscheid 20.12.2026: der Natalrat beginnt an
Weihnachten): Natalrat «1473» = 25.12.1472–24.06.1473, Baptistalrat «1473» =
24.06.–25.12.1473, der hörnene Rat 01.04.–24.06.1489 (Liste «April—Mai», abgelöst an
Johannis). Das ist die Amtszeit nach der Liste: Waldmanns Natalrat 1489 läuft bis
Johannis, auch wenn er im April gestürzt wurde.

## Namen → Personen

Kandidaten sind **nur die Personen, die das Register der Edition diesem Stück zuweist**
(171 `persName`; Momentaufnahme mit Kopfzeilen, Seiten und Links in
`crosswalks/qsg_nf2_2_b_register.json`). Verknüpft wird bei eindeutigem Treffer auf
Vor- **und** Familienname (Schreibweisen angenähert); die Seite hebt einen Kandidaten nur
über einen anderen. Kein Vorname, nur Initiale, zwei gleich gute Kandidaten → nichts.
«der elter/jung» schliesst den Registereintrag der anderen Generation aus. Eine Person hat
je Halbjahr einen Sitz: bei Doppelbelegung behält nur der Eintrag den Link, dessen Zunft
der Registerkopf nennt. Was nicht verknüpft wird, wird eine **Person nur aus der Liste**
(gleicher Name in derselben Liste = dieselbe Person, ohne `sameAs`).

## Gemessen (20.12.2026, `--validate --shacl`: VALIDE, 21 595 Tripel)

| | |
|---|---|
| Abschnitte (Halbjahre + hörnener Rat) | 39 |
| Einträge | 1 068 (Bürgermeister 38, Räte 460, Zunftmeister 455, hörnener Rat 115) |
| Zeilen ohne Eintrag | 14 (Kommentar des Schreibers 7; im hörnenen Rat Kommentar 4 und ‹…› 3 — gestrichene oder nachgetragene Namen, Textkritik «Gestrichen.», «Später zwischen die Zeilen geflickt») |
| verknüpft | **815 (76 %)** auf 143 der 171 Registerpersonen |
| nicht verknüpft | kein Kandidat 226, nur Familienname/Initiale 15, zwei Sitze 8, mehrdeutig 4 |
| Personen nur aus der Liste | 104 |
| **Probe** Zunft der Liste = Zunft im Registerkopf | **217 von 217** |
| Personen mit HLS-Artikel (über das Register) | 11, mit 139 Amtszeiten; dazu Wikidata 11, GND 8 |

Die Probe geht nicht in die Verknüpfung ein: wo der Registerkopf eine Zunft nennt
(«Werder, Hans, Zunftmeister der Zimmerleute»), muss sie die Zunft des Eintrags sein.

**Gegenprobe mit dem HLS.** Hans Waldmann (HLS 018054): die Liste ergibt Zunftmeister zum
Kämbel 1473–1482 im Natalrat, ab 1477 «Herr, Ritter» (Ritterschlag Murten 1476 — die
erste Natalliste danach ist 1477), Bürgermeister ab 1483 im Wechsel mit «alt
Bürgermeister», bis 1489. HLS: «wählte ihn die Zunft zum Kämbel 1473 zu ihrem
Zunftmeister», Göldli «1483 teilweise und 1485 endgültig» verdrängt. Heinrich Göldli
(HLS 018071): Liste Ratsherr 1473–75, Bürgermeister 1476–82, 1483 (Baptistal), 1485, sonst
Ratsherr bis 1491 — HLS «1476-82 und 1485 Bürgermeister; 1483 … verdrängt», Ratsherr
1461-75, 1483, 1484, 1486-1514. Deckt sich; die Liste gibt es halbjahrgenau und mit Seite.

**Gegenprobe mit Schnyders Register** (Staatsarchiv Zürich, «Zürcher Rat 1225 bis 1798»,
Excel nach Werner Schnyder, *Die Zürcher Ratslisten 1225–1798*, 1962; 20.12.2026). Je
Eintrag der Liste: Sitze im selben Halbjahr und Jahr, Familienname ähnlich, Vorname gleich.
985 der 1 068 Einträge treffen genau eine Person Schnyders, 20 mehrere, 63 keine. Die
Rollen decken sich (Zunftmeister 433, Ratsherr 392, Bürgermeister 37 …). Die Zünfte
deckten sich überall ausser im hörnenen Rat, und dort lag der Fehler im Adapter, nicht
in der Tabelle (behoben 20.12.2026):

- Die Überschriften «Metzger.», «Grempler.», «Schnyder.» und «Schůmacher» (ohne Punkt)
  wurden nicht erkannt; die Namen darunter fielen in die Zunft davor, und die
  Überschriften selbst wurden zu vier Scheinpersonen. Die Metzger gehören zum Widder, die
  Grempler zum Kämbel.
- S. 312 ist zweispaltig gedruckt, Constaffel neben Saffran: der zweite Block «Vier des
  kleynen raͧts» (Hauptmann, Röist, Swend, Murer) und der erste «Die vier zůgesetzten»
  (Thy, Schriber zum Truben) sind die der Constaffel. Regel: derselbe Block ein zweites Mal
  unter einer Überschrift gehört zur Nachbarspalte.

Danach weichen nur noch Handwerks- statt Zunftnamen ab (Pfister = Weggen, Metzger =
Widder, Weber = Waag, Weinleute = Meise).

## Was ein Adapter für eine weitere Liste braucht

1. Lesen: Zeilen → Einträge (Abschnitt/Zeit, Gruppe, Rolle, gedruckter Name, Seite,
   Merkmale), mit Zählung dessen, was nicht eingeht. Das ist der listenspezifische Teil
   (hier: Spaltenverschränkung, Nummer = Zunft, nummerierte Räte 1483–85, hörnener Rat).
2. Kandidaten: das Register der Edition für dieses Stück, nicht der ganze Namensraum.
3. Eine unabhängige Probe aus der Quelle selbst (hier die Zunft im Registerkopf).
4. `listen.add_list` — der Rest ist gemeinsam.

## Offene Fragen

1. ~~Jahreszählung~~ — entschieden 20.12.2026: Natalrat ab Weihnachten (siehe oben).
2. ~~Nächtlicher Bau~~ — entschieden 20.12.2026: drin, als Quelle `qsg_ratslisten` in
   `bestand_build.SOURCES`; die TEI liegt auf idhefix unter
   `/home/tobias/mcp/data/qsg/QSG_NF_II_2_B.xml` (oder `KG_QSG_RATSLISTEN_TEI`).
3. **Personen nur aus der Liste** (104) bleiben ohne Gleichsetzung. Der nächste Schritt
   wäre das ganze gemeinsame Register der QSG (36 981 Einträge, 2 803 mit HLS) und das
   SSRQ-Register (Zürich) als weitere Kandidaten — mit eigenem Beleg, nicht über den Namen.
4. Die Registerlinks auf `ssrq_print` (`person061306`) sind nicht die SSRQ-Register-URIs
   des Graphen (`perNNNNNN`) und gehen darum nicht als `sameAs` ein.
