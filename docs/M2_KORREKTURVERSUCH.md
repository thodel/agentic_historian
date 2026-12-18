# Korrekturversuch #964 M2: korrigieren mit und ohne «prüfen»-Markierung

M2 prüft mit Menschen, was M1 nur am Text gemessen hat: Hilft die Markierung beim Korrigieren von Hand, und übersieht man ohne sie mehr?
Die Regel für M2 steht im Issue (#964): übernommen wird die Markierung nur, wenn es schneller geht **und** in unmarkierten Wörtern nicht mehr
Fehler stehen bleiben.

Zuerst kommt ein **Pilot mit einer Person** (Tobias Hodel). Er prüft Ablauf, Zeitmessung und Auswertung und liefert die Zeit je Brief für die
Planung des Hauptversuchs. **Für die Regel zählt der Pilot nicht:** Er hat nur eine Person mit nur zehn Briefen, und diese Person kennt die Markierung.

## Pilot: festgelegt vor dem ersten Brief (18.12.2026)

**Material:** 10 Briefe der St. Galler Missiven, gezogen mit dem Startwert 20261218 aus den Briefen mit 15 bis 40 Zeilen. Ausgenommen sind Briefe,
die zu 20 % oder mehr im Text des Zeichen-LM oder von `xlmr-multi` stehen. Insgesamt sind es 243 Zeilen. Korrigiert wird die Lesung **K** (kraken mit
Sprachmodell), Zeile für Zeile am Zeilenbild. Für die Missiven hat sich die Markierung in M1 bestätigt. Kein Lese- und kein Markierungsmodell
wurde auf ihnen angepasst.

**Bedingungen:** Die Reihenfolge der Briefe ist ausgelost. In jedem Paar aufeinanderfolgender Briefe hat einer Markierungen und einer nicht; welcher, ist
ebenfalls ausgelost. So verteilt sich ein Lerneffekt gleich auf beide Bedingungen.

**Markierung:** das eingefrorene Modell aus M1, zweite Runde (U1 + L + S, ohne TrOCR; angepasst auf german-medieval-v1). Markiert wird ein Wort, wenn
sein Wert über dem 80. Perzentil aller Wörter der 248 Briefe liegt. In den Pilotbriefen sind es 399 von 2 664 Wörtern, 15 %; gezählt sind dabei auch
Zeichen, die nie markiert werden (etwa «✳»). Angezeigt wird nur, dass ein Wort zu **prüfen** ist: keine Werte, keine Vorschläge. Der Hinweis auf der Seite
sagt, dass unmarkiert nicht richtig heisst.

**Gemessen:**
- **Zeit je Zeile:** die Zeit, in der das Feld der Zeile aktiv war, bis zum Speichern. Zeit in einem verborgenen Tab zählt nicht.
- **Verbliebene Fehler:** Die korrigierte Zeile wird nach Wörtern mit der Edition ausgerichtet, mit derselben Vereinheitlichung wie in
  serving-atr-inference#309 (Grossschreibung, u/v, i/j, Zeichen über Vokalen). Ein Wort der Edition gilt als verblieben falsch, wenn kein Wort der
  korrigierten Zeile darauf trifft. Es gilt als **markiert**, wenn das Wort von K an seiner Stelle markiert war. Die Ausrichtung ist dieselbe wie in M1.
- **Daneben:** wie viele falsche Wörter von K behoben wurden, getrennt nach markiert und unmarkiert, und wie viele richtige Wörter durch die Korrektur
  falsch wurden.

**Der Pilot ist gelungen, wenn** jede gespeicherte Zeile mit Zeit und Bedingung im Protokoll steht, die Auswertung von Anfang bis Ende läuft und die Zeiten
plausibel sind (keine Zeile mit null Sekunden ausser bestätigten unveränderten). Danach lege ich den Hauptversuch fest: Personen, Zahl der Briefe,
Auslosung je Person und die genaue Prüfung der Regel. Er beginnt erst nach dieser Festlegung.

**Rechte und Daten:** Auf tei liegen nur die Zeilenbilder, die Lesung K und die Markierungen, hinter persönlichem Login. Der Text der Edition bleibt auf
asteraix, wo ausgewertet wird. Das Protokoll nennt die Bearbeitenden mit ihrem Login-Namen.

Vorbereitet mit `~/ssrq_lm/ah964/m2prep.py` auf asteraix: Briefe, Bedingungen, Zeilenbilder, Markierungen. Daneben liegt `m2pilot/gt.json` mit dem Text
der Edition.

## Die Seite

`agentic_historian/correction_web/study.py` mit `study.html` (Tests: `tests/test_correction_study.py`):

- Briefe nur in der festgelegten Reihenfolge; ein abgeschlossener Brief lässt sich nicht wieder öffnen;
- je Zeile das Zeilenbild, darunter die Lesung als Anzeigezeile (mit Markierungen, falls der Brief welche hat) und das Feld;
- **Enter** speichert und geht zur nächsten Zeile, auch eine unveränderte Zeile wird so bestätigt; danach «Brief abschliessen»;
- alles nur anhängend in SQLite: jede Speicherung mit Text davor und danach, Bedingung (aus dem Manifest, nie aus dem Browser), Markierungen und aktiver
  Zeit; dazu `focus`, `blur`, `start`, `finish`;
- nur persönliche Logins; ohne `users.json` startet die App nicht.

## Betrieb auf tei: https://tei.dh.unibe.ch/korrektur-m2/

Die App läuft als User-Unit von `dh` (Linger) auf `127.0.0.1:8321`. Root braucht nur der nginx-Eintrag.

Als `dh`, nach dem Merge:

```
cd ~/agentic_historian && git pull --ff-only
mkdir -p ~/korrektur-m2/data && chmod 700 ~/korrektur-m2
# Daten von asteraix: manifest.json und lines/ aus ~/ssrq_lm/ah964/m2pilot/public/ nach ~/korrektur-m2/data/
KORREKTUR_USERS=~/korrektur-m2/users.json .venv/bin/python -m correction_web.users add tobias   # fragt das Passwort zweimal
cp deploy/korrektur-m2/korrektur-m2.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now korrektur-m2
```

Der Befehl `users add` läuft im Ordner `agentic_historian/` des Checkouts.

Als root:

```
sudo cp ~dh/agentic_historian/deploy/korrektur-m2/nginx-korrektur-m2.conf /etc/nginx/snippets/korrektur-m2.conf
sudoedit /etc/nginx/sites-enabled/tei.dh.unibe.ch     # im server-Block: include snippets/korrektur-m2.conf;
sudo nginx -t && sudo systemctl reload nginx
```

Prüfen: `curl -s -o /dev/null -w '%{http_code}\n' https://tei.dh.unibe.ch/korrektur-m2/` gibt `401`.

**Abschalten nach dem Versuch:** `systemctl --user disable --now korrektur-m2`, die `include`-Zeile auskommentieren und nginx neu laden. Das Protokoll
`~/korrektur-m2/m2.sqlite` vorher sichern.
