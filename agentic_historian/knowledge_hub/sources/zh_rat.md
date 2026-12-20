# Zürcher Rat 1225–1798 (Schnyders Register) — Bestand «zhrat»

Adapter: `zh_rat.py`. Im nächtlichen Bau als Quelle `zh_rat` (Entscheid 20.12.2026).

## Quelle

Excel-Tabelle «Zürcher Rat 1225 bis 1798» des Staatsarchivs des Kantons Zürich
(`Zuercher_Rat_1225_1798.xls`, Blatt «Einsitze», 3 256 Zeilen, 2 064 Personen), zum
Herunterladen auf der Seite «Zürcher Geschichte» des Staatsarchivs. Laut Kommentar
(Reto Weiss, August 2003, aktualisiert Januar 2026) hat Martin Leonhard sie im Auftrag
der Gesellschaft zur Constaffel aus dem Register erstellt von Werner Schnyder, *Die
Zürcher Ratslisten 1225–1798* (Zürich 1962). Geprüft wurden u. a. die Vollständigkeit
der Bürgermeister- und Zunftmeisterlisten und unplausible Lebens- und Amtsdaten.

**Nutzung.** Die Tabelle trägt keine eigene Lizenz. Für zh.ch gelten die allgemeinen
Nutzungshinweise (Ansehen, Herunterladen und Ausdrucken zum Eigengebrauch; weitere
Verwendung mit Einverständnis). Ob der Bestand öffentlich ausgeliefert wird, ist eine
Entscheidung von Tobias: der Code ist im Bau, die **Daten liegen nicht im Repository**,
und ohne die Datei auf idhefix (`{db_dir}/zhrat/zh_rat.tsv`) überspringt der Bau den
Bestand.

## Eingang

Der Bau liest eine UTF-8-TSV, damit er kein Excel-Paket braucht. Umwandeln (einmal, wo
`xlrd` installiert ist):

    python -m knowledge_hub.sources.zh_rat --from-xls Zuercher_Rat_1225_1798.xls --tsv zh_rat.tsv

Die Kopfzeile muss genau stimmen; sonst bricht der Export ab.

## Modell

| Tabelle | Graph |
|---|---|
| Zeile = ununterbrochener Einsitz in derselben Rotte und Funktion | `sdh-slc:C5` im Halbjahres- bzw. Drittelsrat, Typ = Funktion; dazu eine zweite in Zunft oder Constaffel, gleiche Zeit |
| Personen-Id | `E21` `zhrat/person/p<Id>` (die Zuordnung der Namen nach Schnyder und Leonhard) |
| Geburtsjahr, Todesjahr | `E67`, `E69` |
| Beruf | `sdh-slc:C13` (ohne Jahr; «Balthasar» ist ein Vorname und bleibt weg) |
| Seitenzahlen Schnyder | Notiz an der Mitgliedschaft |
| Schnyders Register | `E31`, nennt jede Person (`P67`) |

**Zeit** nach Weihnachtsstil wie bei den QSG-Ratslisten: Natalrat Eintritt *E*,
Austritt *A* = 25.12.(*E*−1)–24.06.*A*; Baptistalrat 24.06.*E*–25.12.*A*; hörnener Rat
01.04.–24.06.1489. Die Drittelsräte vor 1336 (Fasten-, Sommer-, Herbstrat) ganzjährig,
der Wechseltag ist nicht angegeben.

**Zünfte.** Die Tabelle nennt teils das Handwerk statt der Zunft; es steht für seine
Zunft (Metzger → Widder, Pfister → Weggen, Weinleute → Meise, Weber → Waag, Krämer →
Saffran, «Grempler (Kämbel)» → Kämbel, «Gerber (Gerwe)» → Gerwe), die Form der Tabelle
steht in der Notiz. Wollenweber und Leinenweber bleiben eigene Zünfte. «Schuhmachern -
Meisen» (2 Zeilen) bleibt ohne Zunft.

## Brücke zu den QSG-Ratslisten

Je Eintrag der Liste QSG NF II/2 Nr. 1 (1473–1491): Sitze Schnyders im selben Halbjahr
und Jahr, zuerst mit der gleichen Funktion, sonst der verwandten (Zunftmeister ↔
Ratsherr), Familienname ähnlich, Vorname gleich, kein Widerspruch «der elter/jung»; bei
mehreren entscheidet die Zunft. Eine Registerperson der QSG gilt als dieselbe Person,
wenn mindestens vier Fünftel ihrer Einträge auf dieselbe Person Schnyders fallen und
keine andere Registerperson diese beansprucht. Die Person bekommt dann das `owl:sameAs`
des QSG-Registers: seine Adresse (`…/qsg_print_pages/g/#<Schlüssel>`) und, wo
vorhanden, HLS, Wikidata, GND. Darüber fallen beide Bestände im Bot in eine Person
(Waldmann: 28 Amtszeiten aus der Liste, 9 Einsitze bei Schnyder).

## Gemessen (20.12.2026, `--validate --shacl`: VALIDE, 110 461 Tripel)

| | |
|---|---|
| Einsitze / Personen | 3 256 / 2 064 |
| Mitgliedschaften | 5 999 (Rat und Zunft) |
| Lebensdaten | Geburt 758, Tod 1 144; Beruf 420 |
| Einträge der QSG-Liste | 1 000 mit genau einem Sitz Schnyders, 5 mehrere, 63 keiner |
| Personen verbunden | **139**; 2 Registerpersonen zurückgehalten (dieselbe Person Schnyders zweimal beansprucht) |
| zurückgehalten | «Balthasar» als Beruf (3 Personen), «Schuhmachern - Meisen» (2 Zeilen) |

**Gegenprobe.** Die 22 Paare mit den unähnlichsten Namen stimmen alle (Röuchli/Röichly,
Ägeri/Egry, Thia/Thig, Kappel/Cappel …); der Abstand kommt aus der Namensreihenfolge.
Der Abgleich hat umgekehrt einen Fehler der QSG-Ratslisten gezeigt: die Zünfte im
hörnenen Rat 1489 (siehe `qsg_ratslisten.md`, behoben).

## Offen

1. **Öffentlich ausliefern?** Siehe «Nutzung». Bis zur Entscheidung liegt die Datei
   nicht auf idhefix.
2. **1 925 Personen ohne Brücke.** Ein Abgleich mit dem HLS (Name, Lebensjahre, Amt)
   brächte die meisten Bürgermeister und viele Zunftmeister in die anderen Bestände.
3. **Fehler der Tabelle melden** (Balthasar; «Schuhmachern - Meisen»): das Staatsarchiv
   bittet darum, aber Kontakt mit Institutionen erst ab Januar 2027.
