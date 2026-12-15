# Zeilenkorrektur auf tei — https://tei.dh.unibe.ch/korrektur/

> **Status: abgeschaltet am 13.12.2026.** Die App wird im Moment nicht gebraucht. Der Code bleibt im Repo, damit sie sich mit den Schritten unter [Wieder in Betrieb nehmen](#wieder-in-betrieb-nehmen) zurückholen lässt. Was abgeschaltet wurde und wo die Daten liegen: [Abschaltung](#abschaltung-13122026).

## Der Korrekturweg

So floss eine Korrektur, solange die App lief (#926–#929):

1. **Anzeigen.** `correction_web` (Dienst `korrektur-web` auf tei, hinter nginx unter `/korrektur/`) zeigt eine Lesung Zeile für Zeile, jede als Ausschnitt aus dem Seitenbild. Zur Wahl standen:
   - die PAGE-XML der Edition aus dem Checkout `/srv/reformation`, den `edition-pull.timer` stündlich nachzog;
   - die `out.xml` eines Laufs, z. B. Carbon offline.
2. **Speichern.** Jede Eingabe landet nur anhängend in `/var/lib/korrektur-web/korrekturen.sqlite`, mit Name und Zeit; frühere Fassungen einer Zeile bleiben erhalten. Angemeldet wurde mit dem gemeinsamen Passwort oder mit persönlichen Logins (`users.json`, scrypt).
3. **Exportieren.** `/korrektur/api/export` gibt die Korrekturen mit dem Token `KORREKTUR_EXPORT_TOKEN` heraus.
4. **Importieren.** In thodel/reformation holt der Workflow `import-corrections.yml` die Korrekturen stündlich ab und schreibt sie als Commit in die Edition. Es gab einen einzigen Import-Commit, am 05.12.2026.

## Abschaltung (13.12.2026)

| Was | Stand |
|---|---|
| Sicherung der Korrekturen | `/home/dh/korrekturen-2026-12-13.sqlite` (32 KB, Rechte 0600), mit Pythons `sqlite3.backup` gezogen; auf tei gibt es kein `sqlite3`-Programm |
| `korrektur-web.service`, `edition-pull.timer` | `disable --now`, beide `inactive` |
| nginx | `include snippets/korrektur.conf;` in `/etc/nginx/sites-enabled/tei.dh.unibe.ch` (Zeile 24) auskommentiert, das Snippet gelöscht, `nginx -t` ok, neu geladen |
| Unit-Dateien unter `/etc/systemd/system/`, `/etc/korrektur-web.env` | zum Löschen vorgesehen; die Env-Datei enthält Passwort und Export-Token |
| reformation: `import-corrections.yml`, Secret `KORREKTUR_EXPORT_TOKEN` | Workflow abschalten, Secret löschen (`gh workflow disable …`, `gh secret delete …`), sonst scheitert der Import jede Stunde |
| `/var/lib/korrektur-web/`, `/srv/reformation` | stehen gelassen; löschbar, sobald die Sicherung reicht |

Prüfen: `curl -s -o /dev/null -w '%{http_code}\n' https://tei.dh.unibe.ch/korrektur/` gibt `404`.

## Wieder in Betrieb nehmen

1. Die Datenbank zurücklegen, falls `/var/lib/korrektur-web/` inzwischen gelöscht ist:
   `sudo install -d -o dh /var/lib/korrektur-web && sudo install -m 600 -o dh /home/dh/korrekturen-2026-12-13.sqlite /var/lib/korrektur-web/korrekturen.sqlite`
2. Ein **neues** Passwort und einen **neuen** Token setzen (unten unter Secrets), denn die alten sind gelöscht. Den Token wieder als Secret in reformation hinterlegen und den Workflow einschalten: `gh workflow enable import-corrections.yml --repo thodel/reformation`.
3. Den Checkout `/srv/reformation` prüfen (unter Edition checkout), dann die Units und das nginx-Snippet wie unter Install einspielen und die `include`-Zeile wieder einkommentieren.
4. Prüfen wie unter Check: beide Adressen geben `401`.

## Wie die App aufgebaut ist

Epic: #929. The app lives in `agentic_historian/correction_web/`.

On the page you pick a **volume**, a **reading** and a **page**:
- a reading is either the edition's PAGE XML or the `out.xml` files of a run, e.g. Carbon offline;
- every line is shown as a cut from the page image above a field;
- **Enter** saves and moves to the next line.

Saves go to an append-only SQLite file. GitHub fetches them every hour from `/korrektur/api/export` (thodel/reformation, `import-corrections.yml`).

## Secrets

Neither value goes on a command line or into a chat. Edit the file with `sudoedit`:

```
sudo install -m 600 -o root -g root /dev/null /etc/korrektur-web.env
sudoedit /etc/korrektur-web.env
```

```
KORREKTUR_PASSWORD=…           # ≥ 16 characters, shared with the people who correct
KORREKTUR_EXPORT_TOKEN=…       # ≥ 32 characters; the same value goes into the GitHub
                               # secret KORREKTUR_EXPORT_TOKEN of thodel/reformation
KORREKTUR_EDITION_ROOT=/srv/reformation/data/disputation
KORREKTUR_RUNS=carbon-offline=/home/dh/agentic_historian/agentic_historian/data/vlm_test/cyro-offline
```

To make a value, run `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` inside the editor (in vim: `:r !…`), so it never shows up in the shell history.

Once `/etc/korrektur-web.env` holds the token, put the same value into the reformation repository's secret yourself. The command below reads it from the file as root and pipes it to `gh` on stdin, so the token never appears on the command line:

```
sudo sed -n 's/^KORREKTUR_EXPORT_TOKEN=//p' /etc/korrektur-web.env | gh secret set KORREKTUR_EXPORT_TOKEN --repo thodel/reformation
```

## Persönliche Logins

Solange niemand angelegt ist, gilt das gemeinsame Passwort mit einem frei gewählten Namen. Sobald die erste Person angelegt ist, nimmt die Seite **nur noch persönliche Logins** an. Der gespeicherte Name gehört dann wirklich zur Person.

```
cd /home/dh/agentic_historian/agentic_historian
../.venv/bin/python -m correction_web.users add anna      # fragt das Passwort zweimal ab (≥ 12 Zeichen)
../.venv/bin/python -m correction_web.users list
../.venv/bin/python -m correction_web.users remove anna
```

Als User `dh` ausführen, dem die Datei `/var/lib/korrektur-web/` gehört. Ein Neustart ist nicht nötig: Die App liest `users.json` neu ein, sobald sich die Datei ändert. Die Datei enthält nur scrypt-Hashes und hat die Rechte 0600.

## Edition checkout

The app reads a reformation checkout **with** its images (≈ 2 GB). An hourly timer keeps it current:

```
sudo git clone https://github.com/thodel/reformation /srv/reformation
sudo chown -R CHANGEME /srv/reformation
```

The unit has `ProtectSystem=strict` and `ProtectHome=read-only`: it can read `/srv/reformation` and the run folders under `/home/dh`, and write only to `/var/lib/korrektur-web/`.

## Install

Set `User=` in the units, then:

```
sudo cp deploy/korrektur-web/korrektur-web.service deploy/korrektur-web/edition-pull.{service,timer} /etc/systemd/system/
sudo cp deploy/korrektur-web/nginx-korrektur.conf /etc/nginx/snippets/korrektur.conf
# include snippets/korrektur.conf in the tei.dh.unibe.ch server block
sudo nginx -t && sudo systemctl reload nginx
sudo systemctl daemon-reload
sudo systemctl enable --now korrektur-web edition-pull.timer
```

## Check

```
curl -s -o /dev/null -w '%{http_code}\n' https://tei.dh.unibe.ch/korrektur/            # 401
curl -s -o /dev/null -w '%{http_code}\n' https://tei.dh.unibe.ch/korrektur/api/export  # 401
```

## Backup

`/var/lib/korrektur-web/korrekturen.sqlite` holds every save, with its history. Back it up with SQLite's backup API, not with `cp` while the app is running. tei has no `sqlite3` binary, so use Python:

```
sudo python3 -c "import sqlite3; s=sqlite3.connect('file:/var/lib/korrektur-web/korrekturen.sqlite?mode=ro', uri=True); d=sqlite3.connect('/home/dh/korrekturen-DATUM.sqlite'); s.backup(d); d.close()"
```
