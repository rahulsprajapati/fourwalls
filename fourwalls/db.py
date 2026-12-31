"""The one encrypted database, plus backup and restore."""
import os
import re
import secrets
import tempfile
from datetime import datetime
from pathlib import Path

import sqlcipher3

VERSION = 15
MIN_PASSPHRASE = 10
SCHEMA = """
CREATE TABLE entities(id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN('person','business','huf')),
  parent INTEGER REFERENCES entities(id), merged_into INTEGER REFERENCES entities(id));
CREATE TABLE accounts(id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id), bank TEXT NOT NULL,
  type TEXT NOT NULL CHECK(type IN('savings','current','card','cash','deel')), last4 TEXT NOT NULL DEFAULT '', cash_limit INTEGER);
CREATE TABLE statements(id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), file TEXT, hash TEXT UNIQUE, holder TEXT,
  start TEXT, end TEXT, opening INTEGER, closing INTEGER, due_date TEXT, total_due INTEGER, min_due INTEGER,
  status TEXT NOT NULL, problem TEXT, imported_at TEXT NOT NULL);
CREATE TABLE tx(id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), statement_id INTEGER REFERENCES statements(id),
  date TEXT NOT NULL, amount INTEGER NOT NULL, descr TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '', balance INTEGER,
  kind TEXT NOT NULL, category TEXT NOT NULL, src TEXT NOT NULL DEFAULT 'auto',
  biz_pct INTEGER NOT NULL DEFAULT 0 CHECK(biz_pct BETWEEN 0 AND 100), biz_ok INTEGER NOT NULL DEFAULT 0,
  pair INTEGER, dup_of INTEGER, fx_cur TEXT, fx_amt INTEGER,
  payee TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', include_tax INTEGER NOT NULL DEFAULT 0, cash_ok INTEGER NOT NULL DEFAULT 0,
  receipt BLOB, receipt_type TEXT);
CREATE INDEX tx_date ON tx(date);
CREATE INDEX tx_account ON tx(account_id, date);
CREATE INDEX tx_statement ON tx(statement_id);
CREATE INDEX tx_dup ON tx(dup_of);
CREATE TABLE deel(id INTEGER PRIMARY KEY, statement_id INTEGER NOT NULL, date TEXT, type TEXT, descr TEXT, cur TEXT, amount INTEGER, fee INTEGER, net INTEGER);
CREATE TABLE rules(id INTEGER PRIMARY KEY, pattern TEXT NOT NULL UNIQUE, kind TEXT, category TEXT, biz_pct INTEGER);
CREATE TABLE layouts(signature TEXT PRIMARY KEY, roles TEXT NOT NULL);
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE dismissed(key TEXT PRIMARY KEY);
CREATE VIEW v AS SELECT t.*, a.bank, a.type AS acct_type, a.last4, COALESCE(e.merged_into, e.id) AS owner,
  COALESCE(o.parent, o.id) AS root, o.name AS owner_name, o.kind AS owner_kind
  FROM tx t JOIN accounts a ON a.id=t.account_id JOIN entities e ON e.id=a.entity_id
  JOIN entities o ON o.id=COALESCE(e.merged_into, e.id) WHERE t.dup_of IS NULL;
"""

# What each later version adds. A new database gets all of them too.
UPGRADES = {2: """
ALTER TABLE statements ADD COLUMN paid_on TEXT;
CREATE TABLE devices(id INTEGER PRIMARY KEY, name TEXT NOT NULL, entity_id INTEGER REFERENCES entities(id), token TEXT NOT NULL UNIQUE, added TEXT NOT NULL, seen TEXT);
CREATE TABLE networks(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE sent(key TEXT PRIMARY KEY, at TEXT NOT NULL);
""", 3: """
CREATE TABLE senders(code TEXT PRIMARY KEY, bank TEXT NOT NULL, skip INTEGER NOT NULL DEFAULT 0);
CREATE TABLE messages(id INTEGER PRIMARY KEY, guid TEXT NOT NULL UNIQUE, sender TEXT NOT NULL, at TEXT NOT NULL, body TEXT NOT NULL, bank TEXT, type TEXT NOT NULL,
  card INTEGER NOT NULL DEFAULT 0, last4 TEXT NOT NULL DEFAULT '', date TEXT NOT NULL, amount INTEGER, cur TEXT, fx INTEGER, ref TEXT NOT NULL DEFAULT '', merchant TEXT NOT NULL DEFAULT '',
  due_date TEXT, total_due INTEGER, min_due INTEGER, paid_on TEXT, state TEXT, tx_id INTEGER, linked INTEGER, dismissed INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
CREATE INDEX messages_tx ON messages(tx_id);
ALTER TABLE tx ADD COLUMN msg_id INTEGER;
CREATE INDEX tx_msg ON tx(msg_id);
""", 4: """
CREATE TABLE invest_files(id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id), kind TEXT NOT NULL, source TEXT NOT NULL, file TEXT, hash TEXT UNIQUE,
  as_of TEXT NOT NULL, start TEXT, end TEXT, problem TEXT NOT NULL DEFAULT '', imported_at TEXT NOT NULL);
CREATE TABLE positions(id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES invest_files(id), folio TEXT NOT NULL, name TEXT NOT NULL, isin TEXT NOT NULL, asset TEXT NOT NULL,
  qty INTEGER NOT NULL, cost INTEGER, value INTEGER, opening INTEGER, as_of TEXT NOT NULL, demat INTEGER NOT NULL DEFAULT 0);
CREATE TABLE trades(id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES invest_files(id), folio TEXT NOT NULL, name TEXT NOT NULL, isin TEXT NOT NULL, asset TEXT NOT NULL,
  date TEXT NOT NULL, qty INTEGER NOT NULL, amount INTEGER NOT NULL, ref TEXT NOT NULL, descr TEXT NOT NULL);
CREATE TABLE others(id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id), name TEXT NOT NULL, amount INTEGER NOT NULL, as_of TEXT NOT NULL);
""", 5: """
CREATE TABLE tax_items(id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities(id), fy TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, date TEXT NOT NULL, amount INTEGER NOT NULL);
""", 6: """
CREATE TABLE budgets(id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL DEFAULT 0, category TEXT NOT NULL, amount INTEGER NOT NULL, UNIQUE(entity_id, category));
CREATE TABLE goals(id INTEGER PRIMARY KEY, name TEXT NOT NULL, target INTEGER NOT NULL, saved INTEGER NOT NULL, by_date TEXT NOT NULL);
""", 7: """
ALTER TABLE entities ADD COLUMN staff INTEGER NOT NULL DEFAULT 0;
DROP VIEW v;
CREATE VIEW every AS SELECT t.*, a.bank, a.type AS acct_type, a.last4, COALESCE(e.merged_into, e.id) AS owner,
  COALESCE(o.parent, o.id) AS root, o.name AS owner_name, o.kind AS owner_kind, o.staff
  FROM tx t JOIN accounts a ON a.id=t.account_id JOIN entities e ON e.id=a.entity_id
  JOIN entities o ON o.id=COALESCE(e.merged_into, e.id) WHERE t.dup_of IS NULL;
CREATE VIEW v AS SELECT * FROM every WHERE staff=0;
""", 8: """
CREATE TABLE shares(tx_id INTEGER NOT NULL REFERENCES tx(id) ON DELETE CASCADE, entity_id INTEGER NOT NULL REFERENCES entities(id), amount INTEGER NOT NULL, PRIMARY KEY(tx_id, entity_id));
""", 9: """
ALTER TABLE shares ADD COLUMN month TEXT NOT NULL DEFAULT '';
UPDATE shares SET month=(SELECT strftime('%Y-%m', date, 'start of month', '-1 month') FROM tx WHERE id=tx_id);
""", 10: """
ALTER TABLE tx ADD COLUMN tax_fy TEXT NOT NULL DEFAULT '';
""", 11: """
ALTER TABLE tx ADD COLUMN tax_fee INTEGER NOT NULL DEFAULT 0;
""", 12: """
ALTER TABLE tx ADD COLUMN pos REAL;
""", 13: """
ALTER TABLE tx ADD COLUMN markup INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tx ADD COLUMN markup_gst INTEGER NOT NULL DEFAULT 0;
""", 14: """
ALTER TABLE tx ADD COLUMN biz_type TEXT NOT NULL DEFAULT '';
""", 15: """
CREATE TABLE loans(id INTEGER PRIMARY KEY, name TEXT NOT NULL, pattern TEXT NOT NULL UNIQUE, use TEXT NOT NULL CHECK(use IN('home','business','other')));
CREATE TABLE loan_years(loan_id INTEGER NOT NULL REFERENCES loans(id) ON DELETE CASCADE, fy TEXT NOT NULL, interest INTEGER NOT NULL, principal INTEGER NOT NULL, PRIMARY KEY(loan_id, fy));
"""}  # `v` leaves out employees, so nothing adds them up by accident; `every` is only for showing one person or one transaction


def upgrade(c):
    have = c.execute("PRAGMA user_version").fetchone()[0]
    for v in range(have + 1, VERSION + 1):
        c.executescript(f"BEGIN;{UPGRADES[v]}PRAGMA user_version={v};COMMIT;")


class WrongPassphrase(Exception):
    pass


def _quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def connect(path, passphrase):
    c = sqlcipher3.connect(str(path), check_same_thread=False)
    c.row_factory = sqlcipher3.Row
    c.execute(f"PRAGMA key={_quote(passphrase)}")
    try:
        c.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlcipher3.DatabaseError as e:
        c.close()
        raise WrongPassphrase from e
    c.execute("PRAGMA foreign_keys=ON")
    return c


class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder / "fourwalls.db"
        self.c = None
        self.passphrase = None

    @property
    def exists(self):
        return self.path.exists()

    def create(self, passphrase):
        if self.exists:
            raise FileExistsError("Fourwalls is already set up here.")
        if len(passphrase) < MIN_PASSPHRASE:
            raise ValueError(f"Use at least {MIN_PASSPHRASE} characters.")
        self.folder.mkdir(parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        tmp = self.path.with_suffix(".new")
        tmp.unlink(missing_ok=True)
        c = connect(tmp, passphrase)
        c.executescript(SCHEMA + "PRAGMA user_version=1;")
        c.commit()
        upgrade(c)
        c.close()
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
        self.open(passphrase)

    def open(self, passphrase):
        self.c = connect(self.path, passphrase)
        old = self.c.execute("PRAGMA user_version").fetchone()[0] < VERSION
        upgrade(self.c)
        if old:  # a new version may sort payments better
            from . import ledger
            ledger.refresh(self.c)
            self.c.commit()
        self.passphrase = passphrase

    def close(self):
        if self.c:
            self.c.close()
        self.c = None

    def get(self, key, default=None):
        r = self.c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r[0] if r else default

    def set(self, key, value):
        self.c.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.c.commit()

    def change_passphrase(self, old, new):
        """Writes a copy under the new passphrase and checks it before it replaces the database, so a failure leaves the old one untouched."""
        if not secrets.compare_digest(old.encode(), self.passphrase.encode()):
            raise WrongPassphrase
        if len(new) < MIN_PASSPHRASE:
            raise ValueError(f"Use at least {MIN_PASSPHRASE} characters.")
        if new == old:
            raise ValueError("The new passphrase is the same as the current one.")
        self.export(self.path, new)
        self.close()
        self.open(new)

    def copies(self):
        """What was here before each restore."""
        return list(self.folder.glob("before-restore-*.db"))

    def reset(self, passphrase):
        """Deletes the database and every older copy in the data folder. Backups in other folders stay."""
        if not secrets.compare_digest(passphrase.encode(), self.passphrase.encode()):
            raise WrongPassphrase
        self.close()
        self.passphrase = None
        # The database goes last, so if a copy cannot be deleted Fourwalls still opens and this can be tried again
        for p in [*self.copies(), *self.folder.glob("*.restore"), *self.folder.glob(".*.part"), *self.folder.glob("fourwalls.db-*"), self.path]:
            p.unlink(missing_ok=True)

    def export(self, target, passphrase=None):
        """A complete encrypted copy, written fully before it gets its final name."""
        passphrase = passphrase or self.passphrase
        target = Path(target)
        tmp = target.with_name("." + target.name + ".part")
        tmp.unlink(missing_ok=True)
        self.c.commit()
        try:
            self.c.execute(f"ATTACH DATABASE {_quote(tmp)} AS copy KEY {_quote(passphrase)}")
            try:
                self.c.execute("SELECT sqlcipher_export('copy')")
                self.c.execute(f"PRAGMA copy.user_version={VERSION}")
                self.c.commit()
            finally:
                self.c.execute("DETACH DATABASE copy")
            verify(tmp, passphrase)
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
        return target

    def backup(self, folder, keep=10):
        folder = Path(folder).expanduser()
        if not folder.is_dir():
            raise ValueError("That folder does not exist.")
        if folder.resolve() == self.folder.resolve():
            raise ValueError("Choose a folder outside Fourwalls' own data folder.")
        made = self.export(folder / f"fourwalls-{datetime.now():%Y-%m-%d-%H%M%S}.fwbackup")
        ours = sorted(p for p in folder.iterdir() if re.fullmatch(r"fourwalls-\d{4}-\d\d-\d\d-\d{6}\.fwbackup", p.name))
        for old in ours[:-keep]:
            old.unlink()
        return made

    def restore(self, data: bytes, passphrase):
        """Checks the backup first, keeps a copy of what is here now, then swaps it in."""
        self.folder.mkdir(parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        fd, name = tempfile.mkstemp(dir=self.folder, suffix=".restore")
        tmp = Path(name)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            verify(tmp, passphrase)
            if self.exists:
                saved = self.folder / f"before-restore-{datetime.now():%Y-%m-%d-%H%M%S}.db"
                if self.c:
                    self.export(saved)
                    self.close()
                    os.replace(tmp, self.path)
                else:
                    os.replace(self.path, saved)
                    os.replace(tmp, self.path)
            else:
                os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)
        self.open(passphrase)
        # An old backup must not bring back a device that was removed since
        self.c.execute("DELETE FROM devices")
        self.c.execute("DELETE FROM settings WHERE key IN('lan_on','msg_on')")
        self.c.commit()


def verify(path, passphrase):
    c = connect(path, passphrase)
    try:
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("This backup is damaged.")
        version = c.execute("PRAGMA user_version").fetchone()[0]
        if not 1 <= version <= VERSION:
            raise ValueError("This backup was made by a different version of Fourwalls.")
        c.execute("SELECT count(*) FROM v").fetchone()
    except sqlcipher3.DatabaseError as e:
        raise ValueError("This is not a Fourwalls backup.") from e
    finally:
        c.close()
