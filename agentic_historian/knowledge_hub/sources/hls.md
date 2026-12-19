# HLS im Bestandsgraphen — Abbildung Feld für Feld

Diese Tabelle verlangen die Anforderungen an den Wissensgraphen (D-1). Sie gilt für den
Exporter `hls.py` daneben. Quelle ist die Datenbank des HLS-MCP (`hls.db` auf idhefix).

Gemessen am 19.12.2026 an der ganzen Datenbank: 33'506 Artikel, davon 24'277 über Personen,
3'867 über Orte, 2'790 über Themen und 2'572 über Familien. Zwischen den Artikeln laufen
38'507 Verweise. Der Bau ergibt 1'196'152 Tripel, braucht 36 s und ist valide.

## Was ein Artikel wird

Ein Artikel ist ein **Dokument über etwas**. Das Dokument und sein Gegenstand sind zwei Knoten.
Die anderen Bestände (Dodis, Königsfelden, Rechtsquellen, Musiklexikon, SIKART, Bullinger,
Escher) setzen ihre Personen schon heute gleich mit der Adresse
`https://hls-dhs-dss.ch/de/articles/<Nummer>/`. Darum trägt hier der **Gegenstand** diese
Adresse. So treffen sich die Bestände, ohne dass einer umgebaut wird. Das Dokument trägt die
Adresse seiner Fassung, `…/<Nummer>/<Datum>/`, so wie das HLS selbst darauf verweist.

## Feld für Feld

| Feld in `hls.db` | Geht ein? | Als was | Warum |
|---|---|---|---|
| `articles.id` | ja | Kennung (E42) am Dokument, Schema «hls-artikel»; Kennung am Gegenstand, Schema «hls» | Die Nummer ist die stabile Id des HLS. |
| `articles.title` | ja | Name des Gegenstands; «HLS: Titel» als Name des Dokuments | Der Titel ist der Name, unter dem das HLS die Person, den Ort usw. führt. |
| `articles.category` = `bio` | ja | Person (E21) | 24'277 Artikel |
| `articles.category` = `geo` | ja | Ort (E53) | 3'867 Artikel |
| `articles.category` = `fam` | ja | Gruppe (E74) mit Gruppentyp «Familie» | 2'572 Artikel |
| `articles.category` = `tem` | ja | Thema (E55) | 2'790 Artikel. Darunter sind auch Verbände und Firmen (etwa Swissmem). Die Kategorie unterscheidet sie nicht. Siehe offene Fragen. |
| `articles.version` | ja | Jahr der Erstellung des Dokuments (E65, Zeitspanne); Datum in der Adresse der Fassung | Das HLS datiert jede Fassung. |
| `articles.lat`, `articles.lon` | ja, nur bei Orten und nur ungleich 0/0 | Koordinate des Orts (WGS84 und WKT) | Die Datenbank schreibt 0/0 für «kein Ort», auch bei Personen. 3'807 von 3'867 Orten haben eine Koordinate. |
| `persons.birth_date`, sonst `articles.birth_date` | ja | Geburt (E67) mit Zeitspanne | So genau wie die Quelle: Tag, Jahr oder Spanne. Alles andere bleibt Notiz. |
| `persons.death_date`, sonst `articles.death_date` | ja | Tod (E69) mit Zeitspanne | Wie die Geburt. Fast jede Person hat eins, das HLS führt Verstorbene: von 24'169 Zeilen ist eine leer, 159 sind keine Zahl (etwa «-0009», vor Christus) und bleiben Notiz. |
| Verweis im `content_html` auf `/xx/articles/<Nummer>/` | ja | Nennung: das Dokument verweist auf den Gegenstand des Ziels (P67); mit Faktoid-Ebene dazu eine Reference (C15) | Redaktionelle Verweise des HLS (D-4). Ein Paar zählt einmal. 295 Wiederholungen und 2 Verweise auf den eigenen Artikel zählen nicht. |
| Verweis auf eine Nummer, die nicht in der Datenbank liegt | nein, gezählt | — | 3'805 Verweise. Das Ziel wird nicht erfunden. |
| Verweis in alter Form `/HLS/Articles/…` | nein, gezählt | — | 29 Verweise ohne Artikelnummer. |
| `articles.content_html`, `content_text` (Artikeltext) | **nein** | — | Der Graph trägt keine Volltexte, und das HLS gibt seine Texte nur über die eigene Seite heraus. |
| Wortlaut des Verweises (etwa «Albrecht I.») | **nein** | — | Kurz, aber Text des Artikels. Siehe offene Fragen. |
| Autorin, Autor des Artikels | **nein** | — | Steht im HTML. Siehe offene Fragen. |
| `articles.time_span`, `orig_time` | nein | — | Nur Raster in 50-Jahr-Stufen, aus denen sich keine Aussage über den Gegenstand ableiten lässt. |
| `articles.lexical_class`, `place_class` | nein (vorerst) | — | Sachgruppen des HLS wie «Personen → Politik → Nationalrat». Siehe offene Fragen. |
| `articles.gender`, `persons.gender` | nein | — | Der Graph hat dafür noch keinen Begriff. |
| `chunks`, `embeddings` | nein | — | Für die Suche des MCP, nicht für den Graphen. |

## Offene Fragen

- **Themen, die Akteure sind.** Unter `tem` stehen auch Verbände und Firmen. Sollen sie
  Gruppen (E74) werden? Die Sachgruppe (`lexical_class`, etwa «… Akteure und Akteurinnen»)
  gäbe einen Anhaltspunkt.
- **Wortlaut der Verweise.** Mit dem Wortlaut wäre der Verweis eine vollständige Nennung
  (M-2). Er ist kurz, aber er ist Text des HLS.
- **Autorinnen und Autoren.** Viele leben. Sie gingen als Personen mit der Rolle «Autor» ein.
  Das ist dieselbe Frage wie bei SIKART (lebende Personen).
- **Sachgruppen.** Die Sachgruppen als Typen (E55) würden Abfragen wie «alle Nationalräte im
  HLS» erlauben.
