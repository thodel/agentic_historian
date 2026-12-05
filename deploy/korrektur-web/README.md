# Zeilenkorrektur auf tei — https://tei.dh.unibe.ch/korrektur/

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

`/var/lib/korrektur-web/korrekturen.sqlite` holds every save, with its history. Back it up with `sqlite3 … ".backup …"`, not with `cp` while the app is running.
