# Einen Bestand im Bestandsgraphen veröffentlichen — Infrastruktur und Herstellung der Tripel

Stand 20.12.2026, Bau a8b5761: **11 604 357 Tripel aus elf Beständen**, live auf QLever.
Für eine Sitzung, die neue Daten in den Graphen bringen will. Die Betriebsanleitung im
Einzelnen (Einrichtung, Podman, Tunnel, nginx) steht in
[`deploy/qlever/README.md`](../deploy/qlever/README.md). Das Modell steht in
[`KG_BESTANDSGRAPH_MAPPING.md`](KG_BESTANDSGRAPH_MAPPING.md), die festen Abfragen in
[`KG_QUERIES.md`](KG_QUERIES.md).

## 1. Kurz

Jeder Bestand hat einen **Exporter** unter `agentic_historian/knowledge_hub/sources/<name>.py`.
Er liest seine Quelle (SQLite, TSV, TEI) und schreibt **sortierte N-Tripel plus ein Manifest**.

Der nächtliche Lauf auf **idhefix** (03:17 CET) geht in vier Schritten:
1. Er ruft jeden Exporter in einem eigenen Prozess auf.
2. Er indexiert die Teile mit QLever.
3. Er tauscht den Index aus.
4. Er prüft, ob der Endpunkt genau die gebaute Zahl Tripel liefert.

Aufrufe von aussen:
- **Bot:** fragt über einen SSH-Tunnel auf tei.
- **Öffentlich:** `https://tei.dh.unibe.ch/sparql/`, seit 20.12.2026. Für Adressen ausserhalb der Universität gedrosselt.

Einen Bestand hinzufügen heisst:
1. einen Exporter schreiben;
2. ihn in `bestand_build.SOURCES` eintragen;
3. die Eingabedatei auf idhefix ablegen;
4. im Bot den Bestand in `HOLDINGS` eintragen.

Mehr braucht es nicht, an Index, Dienst und Tunnel ändert sich nichts.

## 2. Infrastruktur

| Teil | Wo | Was |
|---|---|---|
| Checkout | idhefix `tobias@130.92.59.240`, `~/agentic_historian` (sauberes `main`) | Von hier liest der Bau den Code. **Nicht darin entwickeln** und keine Probeläufe darin; für Probeläufe einen Klon unter `/tmp/…` |
| Python | `~/agentic_historian/agentic_historian/.venv/bin/python` | rdflib und pyshacl. **Kein** xlrd, openpyxl oder pandas: Excel vorher lokal in TSV umwandeln |
| Eingaben | `/home/tobias/mcp/data` (= `KG_SOURCE_DB_DIR`, im Code `{db_dir}`) | Die SQLite-Datenbanken der MCP-Server (`dodis.db`, `hls.db` …), dazu `qsg/QSG_NF_II_2_B.xml` und `zhrat/zh_rat.tsv` |
| Konfiguration | `~/.config/qlever/env` (0600) | `KG_DIR`, `KG_SOURCE_DB_DIR`, `KG_SSRQ_REGISTER`, `KG_SSRQ_TEI`, `KG_HUMANLINEAGE`, `QLEVER_ENGINE=podman`, `QLEVER_ACCESS_TOKEN`. **Den Token nie ausgeben** |
| Bauverzeichnis | `~/kg`: `parts/*.nt` (1,9 GB), `index/` (212 MB), `bestand.manifest.json` | `parts.new/` und `index.new/` entstehen nur während des Laufs |
| QLever | `qlever-bestand.service` (User-Unit, rootless Podman), `127.0.0.1:7019` | Das Image ist auf einen Digest festgelegt (`QLEVER_IMAGE`, in drei Dateien gleich; ein Test prüft das) |
| Nächtlicher Lauf | `qlever-refresh.timer`, täglich 03:17 CET (± 10 min) → `qlever-refresh.service` → `deploy/qlever/refresh_bestand.sh` | Dauer eines vollen Baus etwa 6 Minuten |
| Faktoid-Instanz | `qlever-faktoid.service`, `127.0.0.1:7020`, Index in `~/kg-faktoid/kg` | **Provisorisch** (PR 969): einmal von Hand mit `KG_FACTOIDS=1` gebaut, ohne nächtlichen Lauf |
| Tunnel auf tei | `dh@130.92.252.85`: `sparql-tunnel` (`127.0.0.1:7019`), `sparql-docker-tunnel` (`172.17.0.1:7019`), `sparql-faktoid-tunnel` (`172.17.0.1:7020`) | Die Container des Bots erreichen den Graphen als `http://host.docker.internal:7019/` bzw. `:7020/` |
| Öffentlich | `https://tei.dh.unibe.ch/sparql/`, live seit 20.12.2026 (`snippets/qlever.conf`, `conf.d/sparql-zones.conf`) | Universität (`130.92.0.0/16`) und VPN (`172.30.0.0/16`) ohne Grenze. Alle anderen: 10 Abfragen pro Minute, nur GET, kein `SERVICE`. Protokoll in `/var/log/nginx/sparql.access.log`. Änderungen an nginx sind root-Schritte, die Tobias selbst macht |
| Ressourcen idhefix | 48 Kerne, 251 GB RAM, Platte **95 % belegt** (95 GB frei, 20.12.2026) | Für die Tripel reicht der Platz. Keine Kopien grosser Datenbanken anlegen |

## 3. Was der nächtliche Lauf tut

`refresh_bestand.sh` ruft `python -m knowledge_hub.bestand_build --out ~/kg` auf. Der Bau
(`knowledge_hub/bestand_build.py`) geht so vor:

1. **Plan.** Für jede `Source` in `SOURCES` sucht er die Eingaben (`--flag`, Umgebungsvariable, Vorgabe mit `{db_dir}`).
   - Fehlt eine **Pflicht**-Eingabe, wird der Bestand **`skipped`** und bleibt draussen. Der Bau schlägt dadurch nicht fehl; ein solcher Bestand ist also unsichtbar, nicht kaputt.
   - Fehlt eine optionale Eingabe, läuft der Exporter ohne sie.
2. **Fingerabdruck.** Er besteht aus dem Commit sowie Pfad, Grösse und mtime jeder Eingabe.
   - Ist alles gleich wie beim letzten Bau, endet der Bau mit Exit 3 und tut nichts.
   - Ein neuer Commit oder eine neue Datei löst einen ganzen Neubau aus.
   - `--force` baut auch ohne Änderung.
3. **Exporter.** Jeder läuft als eigener Prozess:
   `python -m knowledge_hub.sources.<name> <eingaben> --out ~/kg/parts.new/<name>.nt --commit <sha>`.
   Der Prozess muss mit 0 enden und `<name>.nt` sowie `<name>.nt.manifest.json` schreiben.
4. **Schutzregeln.** Der Bau bricht ab, und die vorherigen Teile bleiben in Betrieb, wenn:
   - ein Exporter scheitert;
   - ein Teil unter die Hälfte seines letzten Baus fällt. Das lässt sich nur mit `--allow-shrink` übergehen, und zwar bewusst.
5. **Tausch.** Er ersetzt `parts.new/` → `parts/` und schreibt `bestand.manifest.json`.
6. **Index.** `index_parts.sh` läuft im QLever-Image unter Podman und schreibt nach `index.new/`.
   - Alle Teile kommen in den Default-Graph.
   - Ausnahme: Ein Teil mit einer Datei `<teil>.nt.graph` daneben kommt in den benannten Graphen, den diese Datei nennt.
   - Das ist der Mechanismus für **Ebenen unter anderer Lizenz** (Human Lineage, CC BY-SA; seit 20.11.2026 aus).
7. **Umschalten.** Server stoppen, `index.new/` → `index/`, Server starten.
8. **Prüfen.** `--check http://127.0.0.1:7019/`: Der Endpunkt muss genau die Tripelzahl des Manifests liefern.

Exit-Codes von `bestand_build`: 0 gebaut, 3 unverändert, 1 gescheitert.
Bei «unverändert» prüft das Skript trotzdem den Endpunkt und indexiert neu, wenn er nicht stimmt.

## 4. Einen Bestand hinzufügen

### 4.1 Vorher klären

- **Rechte.** Darf der Bestand öffentlich sein? Das entscheidet **Tobias**.
  - Daten, deren Lizenz ungeklärt ist, kommen **nicht ins Repository** (es ist öffentlich), sondern nur als Datei auf idhefix. So bei `zhrat`: Die Tabelle des Staatsarchivs Zürich trägt keine eigene Lizenz.
  - Unter einer abweichenden Lizenz (Share-alike u. ä.): als **Ebene** in einem eigenen benannten Graphen (`Layer` in `bestand_build.py`), nicht im Default-Graph.
- **Kennung des Bestands.** Er braucht einen kurzen Schlüssel für die URIs (`dataset key`, z. B. `zhrat`).
  - Der Name der Quelle in `SOURCES` (z. B. `zh_rat`, gleich dem Modulnamen) darf davon abweichen.
  - Der Bot arbeitet mit dem Schlüssel aus der URI.
- **Brücke.** Personen fallen im Bot nur dann mit anderen Beständen zusammen, wenn sie ein gemeinsames `owl:sameAs`-Ziel haben (HLS, Wikidata, GND, ein Register-URI).
  - Der Bot bildet seine Cluster ausschliesslich darüber (`_cluster` in ch-h-bot `app/graph_queries.py`).
  - Ohne Brücke steht der Bestand isoliert da. Messen, wie viele Personen eine Brücke haben, und wie präzise sie ist.

### 4.2 Der Exporter

Vertrag, den der Bau voraussetzt:

- **Aufruf:** `python -m knowledge_hub.sources.<name>`.
- **Argumente:** Er nimmt seine Eingabe-Flags sowie **`--out`** und **`--commit`** an, dazu `--validate` und `--shacl` für die Prüfung von Hand.
  - `--commit` fehlte am 20.12.2026 in einem neuen Exporter, und der ganze nächtliche Bau scheiterte daran.
  - Seither prüft ein Test für jede `Source`, dass der echte Parser die Argumente des Baus annimmt (`test_jeder_exporter_kennt_die_argumente_des_baus`).
- **Ausgabe:** Er schreibt mit `write_sorted_ntriples` und `write_manifest` (`sources/_common.py`) und endet mit 0.
- **Eigener Prozess:** Alles läuft in einem rdflib-Graphen im Speicher; der Speicher wird frei, wenn der Prozess endet.

Gerüst nach `sources/zh_rat.py` bzw. `sources/mls.py`:

```python
from knowledge_hub import bestandsgraph as bg
from knowledge_hub.sources._common import (
    ExportReport, git_commit, now, validate_graph, write_manifest, write_sorted_ntriples)

def export(src: Path, out: Path, *, validate=False, shacl=False, commit=None) -> ExportReport:
    rep = ExportReport(source="<key>", built_at=now(), db=str(src), destination=str(out),
                       commit=commit or git_commit())
    b = bg.Build(bg.Dataset("<key>", "<Bezeichnung>", "<Version/Stand der Quelle>"))
    # … b.person / b.group / b.membership / b.document / b.mention / b.birth …
    b.activity("<Name>-Export", commit=rep.commit or None, started=rep.built_at, ended=now())
    rep.counts, rep.withheld = {...}, {...}       # was gebaut wurde / was die Quelle nicht hergab
    if validate:
        rep.validation = validate_graph(b.g, shacl=shacl)
    rep.triples = write_sorted_ntriples(b.g, out)
    write_manifest(rep, out)
    return rep

def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, required=True)        # bzw. --tsv, --tei …
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--shacl", action="store_true")
    ap.add_argument("--commit", default=None)
    a = ap.parse_args(argv)
    print(export(a.db, a.out, validate=a.validate, shacl=a.shacl, commit=a.commit).render())
    return 0
```

**Modellregeln.** Sie sind in `bestandsgraph.py` und `ontology/` festgeschrieben und werden geprüft.

- **Nur über `bg.Build` bauen**, keine Tripel von Hand.
  - `Build` kennt nur Begriffe aus `ontology/registry.py` (CIDOC CRM 7.1.3, SDHSS, PROV). Ein neuer Begriff muss zuerst ins Register.
  - Wichtige Methoden: `person`, `group`, `place`, `document`, `name`, `note`, `identifier`, `same_as`, `mention`, `role`, `membership(person, group, art, begin, end, key)`, `birth`, `death`, `occupation`, `activity`.
  - Für **Listen** (Ratslisten, Ämterbücher, Mitgliederverzeichnisse) gibt es `sources/listen.py` (`add_list` mit `ListEntry`, `ListPerson`, `ListGroup`). `qsg_ratslisten.py` und `zh_rat.py` sind die beiden Adapter dazu.
- **URIs:** `https://tei.dh.unibe.ch/id/<key>/<art>/<schlüssel>`, aus stabilen Schlüsseln.
  - Keine Blank Nodes: Zwei Läufe sollen dieselben Tripel ergeben.
  - Jeder Knoten zeigt mit `prov:wasDerivedFrom` auf seinen Datensatz.
- **Zeit:** `begin`/`end` als Jahr oder als `"JJJJ-MM-TT"`; daraus wird `E52` mit `P82a`/`P82b` als `xsd:date`.
  - Schlüsselt man nicht nach Amtszeit (`key=`), fallen wiederholte Amtszeiten zu einer Mitgliedschaft zusammen.
- **`owl:sameAs` nur in bekannte Namensräume.** Die Liste steht in `ontology/shapes.ttl`, `shb:SameAsShape`.
  - Sie umfasst unter anderem hls-dhs-dss.ch, wikidata.org, d-nb.info, dodis.ch, ssrq-sds-fds.ch und thodel.github.io.
  - Ein neuer Namensraum muss dort eingetragen werden, sonst ist der Export nicht VALIDE.
  - Nie eine Autoritäts-URI erfinden. Eine quellenlokale Id wird `identifier(...)`, kein `sameAs`.
- **GND und Wikidata kommen von selbst.** `write_sorted_ntriples` ergänzt beides bei jeder Person, die genau eine HLS-Kennung und sonst keine Normdaten hat (`crosswalks/hls_wikidata.json`).
- **Nichts still weglassen.** Was die Quelle nicht hergibt oder was man bewusst zurückhält, gehört gezählt in `rep.withheld`. Das erscheint in Manifest und `--status`.

### 4.3 Im Bau eintragen

In `bestand_build.py` → `SOURCES`:

```python
_db("<name>", "<Issue>", "KG_<NAME>_DB"),                  # eine SQLite unter {db_dir}/<name>.db
# oder, mit anderen Eingaben:
Source("<name>", "<name>",
       (("--tsv", "KG_<NAME>_TSV", "{db_dir}/<key>/<datei>.tsv", True),     # Pflicht
        ("--extra", "KG_<NAME>_EXTRA", "{db_dir}/…", False)), "<Issue>"),   # optional
```

Ein Kommentar darüber sagt, was der Bestand ist und wo seine Beschreibung liegt
(`sources/<name>.md`). Diese Beschreibung gehört zum PR und enthält:
- Quelle und Rechte;
- das Modell als Tabelle;
- gemessene Zahlen;
- was zurückgehalten wird;
- offene Fragen.

### 4.4 Tests

- **Eigener Test:** `tests/test_kg_<n>_<name>.py` mit einer kleinen Fixture in den Zeilenformen der echten Quelle.
  - Er prüft Zählungen, Zeiten, Brücken und Zurückgehaltenes und lässt `--validate --shacl` auf der Fixture laufen.
  - **Gegenprobe:** Die geprüfte Regel brechen und zusehen, wie der Test fällt. Fällt er nicht, prüft er nicht, was er behauptet.
- **`tests/test_kg_4_bestand_build.py`:** In die Liste der Bestände eintragen, in `_dbs` die Eingabe anlegen und die erwarteten Zahlen nachführen (Zahl der Quellen, Tripel, Prüfzahlen).
  - Der FakeRunner dort nimmt jede Kommandozeile an. Darum gibt es den Parser-Test aus 4.2, der den neuen Exporter von selbst mitprüft.
- **Läufe:** `pytest -k kg` (zuletzt 450 grün), danach die ganze Suite.
  - Bekannt rot sind 28 Tests in 8 Dateien, unabhängig vom Graphen (`test_ah_external_*`, `test_ah_567`, `test_ah_802` …).
- **Commit prüfen:** den committeten Stand in einem sauberen Worktree testen, damit kein unversionierter Rest mitgrünt.

### 4.5 Messen, bevor es live geht

Den Exporter lokal auf den **vollen** Daten laufen lassen, mit `--validate --shacl`. Das Ergebnis muss VALIDE sein.

- SHACL dauert auf Millionen Tripeln Stunden. Für grosse Bestände genügt dann `--validate` auf dem vollen Bestand, SHACL läuft auf der Fixture.
- Zahlen festhalten: Tripel, Personen, Brücken, Zurückgehaltenes.
- Die schwächsten Zuordnungen von Hand durchsehen.
- Wo möglich die Cluster mit den Abfragen des Bots gegen die gebauten Teile prüfen.
- Dabei findet man oft Fehler in den **anderen** Beständen: Der Abgleich mit Schnyder zeigte falsche Zünfte in den QSG-Ratslisten.

### 4.6 Veröffentlichen

1. **PR in thodel/agentic_historian.** Den PR beim Desktop-Tool binden, die CI abwarten.
   - Wechselt die Basis eines PR (gestapelte PRs), startet die CI nicht von selbst neu. Schliessen und wieder öffnen löst sie aus.
2. **Merge erst nach Go von Tobias.** Jeder Merge und jedes Deploy braucht sein ausdrückliches Go.
3. **Eingabe ablegen.** Die Datei kommt nach `/home/tobias/mcp/data/<…>`, wie in `SOURCES` vorgesehen. Danach mit `sha256sum` gegen das Original prüfen.
4. **Code holen und Bau planen** (Ausgabe: Argumente ohne `missing`):

   ```bash
   ssh tobias@130.92.59.240 'cd ~/agentic_historian && git pull -q --ff-only && git log -1 --format=%h && cd agentic_historian && .venv/bin/python -c "from knowledge_hub import bestand_build as bb; print([(p.name, p.missing) for p in bb.plan()])"'
   ```

   Ohne Neubau zieht der nächtliche Lauf den neuen Commit von selbst nach.
5. **Neu bauen, ohne bis zur Nacht zu warten** (nur mit Go):

   ```bash
   ssh tobias@130.92.59.240 'systemctl --user start --no-block qlever-refresh.service'
   ```

   - Warten, bis `systemctl --user show -p ActiveState --value qlever-refresh.service` nicht mehr `activating` sagt.
   - **Nicht** `is-active` verwenden: Es meldet während des Laufs schon «nicht aktiv».
   - Danach muss `-p Result --value` `success` sagen.
6. **Prüfen.** Im Journal muss stehen: `<name> → /home/tobias/kg/parts.new/<name>.nt` und `serves N triples = build …`. Dazu:

   ```bash
   ssh tobias@130.92.59.240 'cd ~/agentic_historian/agentic_historian && .venv/bin/python -m knowledge_hub.bestand_build --out ~/kg --status'
   ```

   Danach eine Stichprobe per SPARQL gegen `127.0.0.1:7019` (auf idhefix) oder über das `sparql`-Werkzeug des Swiss-History-Bot-MCP.
7. **Bot.** In thodel/ch-h-bot `swiss-history-bot/app/graph_queries.py` → `HOLDINGS` den Schlüssel aus der URI mit seiner Anzeige eintragen und einen Test dazu schreiben (Vorlagen: PR 705, PR 706).
   - Ohne Eintrag fällt der Bestand aus der Bestandswahl und von der Personenseite.
   - Das Deploy auf tei braucht ein Go.
   - `swiss-history-bot/scripts/deploy_tei.sh` läuft mit dem Gate (61 Fälle, 0 Regressionen nötig).
   - Health unter `http://127.0.0.1:8501/history-bot/_stcore/health`.

## 5. Stolpersteine, alle schon einmal passiert

- **Exporter ohne `--commit`.** Der Bau scheiterte; der alte Index lief weiter. Abgesichert durch den Parser-Test.
- **Fehlende Eingabe.** Der Bestand ist `skipped`, nicht `failed`. Wer nur auf «built» schaut, übersieht ihn; `--status` nennt den Grund.
- **Die Halbierungsregel.** Ein Bestand, der stark schrumpft (Ingest kaputt), blockiert den ganzen Bau. Erst die Ursache suchen, nicht gleich `--allow-shrink`.
- **Excel auf idhefix.** Die Prod-venv hat kein Excel-Paket. Lokal mit `--from-xls` oder ähnlich nach TSV umwandeln und die TSV ablegen.
- **Probeläufe** nie im Prod-Checkout und nie gegen `~/kg`. Ein Klon unter `/tmp` mit eigenem `--out` ist das Mittel.
- **Abfragen gegen den Live-Graphen** gehen über QLever. Den ganzen Graphen in rdflib zu laden ist zu gross. rdflib nur für einzelne Teile lokal verwenden.
- **Neuer `sameAs`-Namensraum** ohne Eintrag in `shapes.ttl` ergibt einen nicht validen Export.
- **Human Lineage** bleibt aus (`KG_HUMANLINEAGE` nicht setzen), solange der Datensatz zurückgezogen ist.
- **Ein Abbruch** irgendwo lässt immer den alten Index laufen. Es gibt keinen halben Graphen, aber auch keinen Hinweis im Bot. Darum nach jedem Bau `--status` und die Tripelzahl ansehen.
