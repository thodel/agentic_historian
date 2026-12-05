"""Personal logins for the correction page: one name, one password each.

Kept in ``users.json`` next to the corrections database
(``/var/lib/korrektur-web/users.json`` on tei), as scrypt hashes, never the
passwords. As soon as the file holds one user, the page accepts only these
logins and no longer the shared ``KORREKTUR_PASSWORD``; the name then really
is the editor's.

    python -m correction_web.users add anna      # asks for the password twice
    python -m correction_web.users list
    python -m correction_web.users remove anna

The password is typed at a prompt, never given on the command line. The app
rereads the file when it changes: no restart after adding someone.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path

DEFAULT_FILE = Path("/var/lib/korrektur-web/users.json")
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,39}$")
MIN_PASSWORD = 12
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


def default_file() -> Path:
    if os.environ.get("KORREKTUR_USERS"):
        return Path(os.environ["KORREKTUR_USERS"])
    if os.environ.get("KORREKTUR_DB"):
        return Path(os.environ["KORREKTUR_DB"]).parent / "users.json"
    return DEFAULT_FILE


def _hash(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)


def load(path: Path) -> dict[str, dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("users") or {}
    except FileNotFoundError:
        return {}


def save(path: Path, users: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".users-")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"users": users}, fh, indent=2, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def set_password(path: Path, name: str, password: str) -> None:
    if not NAME.match(name):
        raise ValueError("Name: 2–40 Zeichen, Kleinbuchstaben, Ziffern, . _ -")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Passwort: mindestens {MIN_PASSWORD} Zeichen")
    salt = secrets.token_bytes(16)
    users = load(path)
    users[name] = {"salt": salt.hex(), "hash": _hash(password, salt, **SCRYPT).hex(), **SCRYPT}
    save(path, users)


def remove(path: Path, name: str) -> bool:
    users = load(path)
    if users.pop(name, None) is None:
        return False
    save(path, users)
    return True


class Directory:
    """The users file as the app sees it: reread when it changes, checks cached.

    Basic auth sends the password with every request (each line image is one),
    and scrypt is slow on purpose; a check that passed is remembered by a hash
    of name and password, so a changed password simply misses the cache.
    """

    def __init__(self, path: Path):
        self.path = path
        self._stamp = None
        self._users: dict[str, dict] = {}
        self._ok: set[bytes] = set()

    def users(self) -> dict[str, dict]:
        try:
            st = self.path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            stamp = None
        if stamp != self._stamp:
            self._users = load(self.path) if stamp else {}
            self._stamp = stamp
            self._ok.clear()
        return self._users

    def active(self) -> bool:
        return bool(self.users())

    def check(self, name: str, password: str) -> bool:
        entry = self.users().get(name)
        if entry is None:
            return False
        key = hashlib.sha256(f"{name}\0{password}".encode("utf-8")).digest()
        if key in self._ok:
            return True
        got = _hash(password, bytes.fromhex(entry["salt"]), entry["n"], entry["r"], entry["p"])
        if hmac.compare_digest(got.hex(), entry["hash"]):
            self._ok.add(key)
            return True
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Logins der Korrekturseite verwalten")
    ap.add_argument("--file", type=Path, default=None, help=f"Standard: {DEFAULT_FILE}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("add", help="Person anlegen oder Passwort neu setzen").add_argument("name")
    sub.add_parser("remove", help="Person entfernen").add_argument("name")
    sub.add_parser("list", help="Namen auflisten")
    args = ap.parse_args(argv)
    path = args.file or default_file()

    if args.cmd == "list":
        for name in sorted(load(path)):
            print(name)
        return 0
    if args.cmd == "remove":
        print("entfernt" if remove(path, args.name) else "unbekannt")
        return 0
    password = getpass.getpass(f"Passwort für {args.name}: ")
    if getpass.getpass("Nochmals: ") != password:
        print("Die beiden Eingaben stimmen nicht überein.", file=sys.stderr)
        return 1
    try:
        set_password(path, args.name, password)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{args.name} gespeichert in {path}. Die Seite nimmt ab jetzt nur noch persönliche Logins an.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
