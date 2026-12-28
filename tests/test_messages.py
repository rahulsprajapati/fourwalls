import csv
import re
import sqlite3
import subprocess
from datetime import date, datetime
from pathlib import Path

import pytest
from conftest import PASS, put
from fastapi.testclient import TestClient

from fourwalls import ledger, messages, reports
from fourwalls.web import MAC_ONLY, PERSON, create_app

BASE = "http://127.0.0.1:8484"

SAMPLES = Path(__file__).parent.parent / "samples"


def rows():
    out = []
    for i, r in enumerate(csv.DictReader((SAMPLES / "16_bank_messages.csv").open())):
        at = datetime.fromisoformat(r["received"]).timestamp()
        scam = r["sender"].startswith("+")
        out.append({"guid": f"g{i}", "sender": r["sender"], "at": at, **({"scam": True} if scam else {"text": r["message"]})})
    return out


def senders(c):
    c.executemany("INSERT OR IGNORE INTO senders(code,bank) VALUES(?,?)", messages.KNOWN.items())


def say(c, guid, at, text, sender="VM-HDFCBK-S"):
    messages.add(c, [{"guid": guid, "sender": sender, "at": datetime.fromisoformat(at).timestamp(), "text": text}])
    ledger.refresh(c)
    return c.execute("SELECT * FROM messages WHERE guid=?", (guid,)).fetchone()


def states(c):
    return {r["guid"]: r["state"] or r["type"] for r in c.execute("SELECT * FROM messages")}


EXPECTED = {"g0": "confirmed", "g1": "confirmed", "g2": "confirmed", "g3": "differs", "g4": "missing", "g5": "bill", "g7": "scam", "g8": "pending"}


@pytest.fixture
def family(c):
    r = ledger.add_entity(c, "Rohan Mehta", "person")
    for f in ("01_hdfc_savings.pdf", "03_hdfc_credit_card.pdf", "04_kotak_savings.csv"):
        put(c, f, r)
    senders(c)
    return c


@pytest.mark.parametrize("messages_first", [False, True])
def test_samples_reach_the_expected_result(c, messages_first):
    r = ledger.add_entity(c, "Rohan Mehta", "person")
    senders(c)
    files = ("01_hdfc_savings.pdf", "03_hdfc_credit_card.pdf", "04_kotak_savings.csv")
    if not messages_first:
        [put(c, f, r) for f in files]
    assert messages.add(c, rows()) == 8  # the one-time password is not stored
    assert messages.add(c, rows()) == 0
    ledger.refresh(c)
    if messages_first:
        [put(c, f, r) for f in files]
    assert states(c) == EXPECTED
    assert not c.execute("SELECT 1 FROM messages WHERE body LIKE '%OTP%' OR body LIKE '%49999%'").fetchone()
    # Only the December payment is counted from a message. Every November total comes from the statements.
    assert [t["amount"] for t in c.execute("SELECT amount FROM tx WHERE msg_id IS NOT NULL")] == [-145000]
    assert c.execute("SELECT count(*) FROM tx WHERE dup_of IS NULL AND statement_id IS NOT NULL AND amount=-318000").fetchone()[0] == 1
    titles = " ".join(i["title"] for i in reports.attention(c))
    assert "message says ₹3,080" in titles and "₹1,999" in titles and "fake bank message" in titles


def test_undoing_a_statement_brings_the_message_back(family):
    c = family
    messages.add(c, rows())
    ledger.refresh(c)
    sid = c.execute("SELECT id FROM statements WHERE file LIKE '01_%'").fetchone()[0]
    ledger.undo(c, sid)
    assert "g0" not in states(c) or states(c)["g0"] in ("pending", "no account")
    assert not c.execute("SELECT 1 FROM messages WHERE tx_id IS NOT NULL AND tx_id NOT IN (SELECT id FROM tx)").fetchone()


def test_an_edit_survives_the_statement(c):
    r = ledger.add_entity(c, "Rohan Mehta", "person")
    put(c, "03_hdfc_credit_card.pdf", r)
    put(c, "01_hdfc_savings.pdf", r)
    senders(c)
    t = c.execute("SELECT * FROM tx WHERE descr LIKE '%FRESHBASKET%' AND amount=-284650").fetchone()
    sid = t["statement_id"]
    c.execute("UPDATE statements SET start='2026-11-20' WHERE id=?", (sid,))
    c.execute("DELETE FROM tx WHERE id=?", (t["id"],))
    m = say(c, "a", "2026-11-04 18:12", "Sent Rs.2846.50 From HDFC Bank A/C *1234 To FRESHBASKET GROCERS On 04/11/26 Ref 630822334455")
    assert m["state"] == "pending"
    mine = c.execute("SELECT id FROM tx WHERE msg_id=?", (m["id"],)).fetchone()[0]
    ledger.edit(c, mine, "expense", "Groceries", 40, "party")
    c.execute("INSERT INTO tx(account_id,statement_id,date,amount,descr,ref,kind,category) VALUES(?,?,?,?,?,?,'expense','Other')", (t["account_id"], sid, t["date"], t["amount"], t["descr"], t["ref"]))
    ledger.refresh(c)
    got = c.execute("SELECT * FROM tx WHERE statement_id=? AND amount=-284650", (sid,)).fetchall()
    assert len(got) == 1 and (got[0]["biz_pct"], got[0]["note"], got[0]["src"]) == (40, "party", "user")
    assert not c.execute("SELECT 1 FROM tx WHERE msg_id IS NOT NULL").fetchone()


def test_cash_from_a_message_is_not_counted_twice(family):
    c = family
    m = say(c, "atm", "2026-12-05 10:00", "Rs.4000 withdrawn from HDFC Bank A/C *1234 at ATM PUNE on 05/12/26. Avl bal Rs.90000")
    assert (m["state"], m["amount"]) == ("pending", -400000)
    assert c.execute("SELECT sum(amount) FROM tx WHERE src='mirror' AND date='2026-12-05'").fetchone()[0] == 400000
    a, sid = c.execute("SELECT account_id, statement_id FROM tx WHERE descr LIKE 'NWD-%'").fetchone()
    c.execute("INSERT INTO tx(account_id,statement_id,date,amount,descr,kind,category) VALUES(?,?,'2026-12-06',-400000,'NWD-512967XXXXXX8821-ATM PUNE','expense','Other')", (a, sid))
    ledger.refresh(c)
    assert [tuple(r) for r in c.execute("SELECT date, amount FROM tx WHERE src='mirror' AND date>='2026-12-01'")] == [("2026-12-06", 400000)]


def test_user_decisions_stay(family):
    c = family
    messages.add(c, rows())
    ledger.refresh(c)
    m = c.execute("SELECT * FROM messages WHERE guid='g4'").fetchone()
    with pytest.raises(ValueError):
        messages.decide(c, m["id"], "link", 999999)
    messages.decide(c, m["id"], "dismiss", note="Declined")
    ledger.refresh(c)
    assert states(c)["g4"] == "dismissed" and "1,999" not in " ".join(i["title"] for i in reports.attention(c))
    messages.decide(c, m["id"], "undo")
    ledger.refresh(c)
    assert states(c)["g4"] == "missing"
    t = messages.choices(c, m)[0]
    messages.decide(c, m["id"], "link", t["id"])
    ledger.refresh(c)
    assert states(c)["g4"] == "differs"


def test_card_bill_from_a_message(family):
    c = family
    say(c, "b", "2026-12-25 08:00", "HDFC Bank Card 4417 statement: Total due Rs.9000.00, Min due Rs.450, Due date 15/01/2027")
    d = [x for x in reports.dues(c, date(2026, 12, 28)) if x["last4"] == "4417"]
    assert len(d) == 1 and (d[0]["total_due"], d[0]["days"]) == (900000, 18)
    # The November bill message is for the bill the statement already shows
    c.execute("DELETE FROM messages")
    messages.add(c, rows())
    d = [x for x in reports.dues(c, date(2026, 12, 1)) if x["last4"] == "4417"]
    assert len(d) == 1 and d[0]["total_due"] == 2576410 and not str(d[0]["id"]).startswith("m")


@pytest.mark.parametrize("text,want", [
    ("Rs.500.00 debited from A/c XX1234 on 05-12-26 to VPA shop@okbank UPI Ref 634000112233. Avl Bal Rs.10,000.50", ("tx", -50000, "1234", 0)),
    ("Your A/c X1357 is credited by Rs 1,240.00 on 17Nov26 by transfer from EXAMPLE INDUSTRIES. Ref 88120777", ("tx", 124000, "1357", 0)),
    ("INR 2,500.00 spent using ICICI Bank Card XX9753 on 06-Dec-26 at METRO FUEL. Avl Limit: INR 1,00,000.00", ("tx", -250000, "9753", 1)),
    ("Refund of Rs.1,299 credited to your Kotak Card x9035 from STYLE STREET", ("tx", 129900, "9035", 1)),
    ("Txn of Rs.999 on HDFC Bank Card 4417 at SHOP was declined", ("none", None, "4417", 1)),
    ("Rs.10000 will be debited from A/c XX1234 on 05/12/26 for EXAMPLE MF SIP mandate", ("none", None, "1234", 0)),
    ("Get a loan of Rs.500000 today. Apply now", ("none", None, "", 0)),
    ("Rs.700 debited from A/c XX1234 on 05-12-26 for UPI mandate. Not you? Your account will be blocked on request", ("tx", -70000, "1234", 0)),
    ("Rs.700 credited to A/c XX1234 on 05-12-26 for failed UPI txn", ("tx", 70000, "1234", 0)),
    ("Rs.700 moved out of A/c XX1234", ("unknown", None, "1234", 0)),
])
def test_understand(text, want):
    m = messages.understand(text, "2026-12-06T10:00:00")
    assert (m["type"], m["amount"], m["last4"], m["card"]) == want


def test_senders():
    assert [messages.code(s) for s in ("VM-HDFCBK-S", "HDFCBK", "AX-SBIINB", "+910000000000", "a@b.com", "56161")] == ["HDFCBK", "HDFCBK", "SBIINB", None, None, None]


def archived(text):
    b = text.encode()
    size = bytes([len(b)]) if len(b) < 0x80 else b"\x81" + len(b).to_bytes(2, "little")
    return b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + size + b + b"\x86\x84"


@pytest.fixture(scope="module")
def reader(tmp_path_factory):
    return messages.build_reader(tmp_path_factory.mktemp("r") / "Test Reader.app", "-D", "TESTING")


def test_reader_hands_over_only_bank_messages(reader, tmp_path):
    db = sqlite3.connect(tmp_path / "chat.db")
    db.executescript("CREATE TABLE handle(ROWID INTEGER PRIMARY KEY, id TEXT); CREATE TABLE message(guid TEXT, handle_id INT, date INT, text TEXT, attributedBody BLOB, is_from_me INT);")
    long = "Sent Rs.10.00 From HDFC Bank A/C *1234 To " + "X" * 150 + " ₹"
    for i, (who, text, blob, mine) in enumerate([
            ("VM-HDFCBK-S", "Sent Rs.1.00 From HDFC Bank A/C *1234", None, 0), ("VM-HDFCBK-S", None, archived(long), 0),
            ("VM-HDFCBK-T", "123456 is your OTP for Rs.1999.00", None, 0), ("VM-HDFCBK-S", None, archived("Your one time password is 99"), 0),
            ("+910000000001", "Lunch at 1? I paid Rs.200", None, 0), ("friend@example.com", "secret", None, 0), ("VM-OTHERS-S", "Rs.5 debited A/c 1 https://x.example", None, 0),
            ("+910000000000", "HDFC Bank: Rs.49999 debited from A/C *1234. Not you? Click example.invalid/verify", None, 0),
            ("VM-HDFCBK-S", "mine", None, 1), ("VM-HDFCBK-S", None, b"broken NSString\x01+\x82", 0)]):
        db.execute("INSERT INTO handle VALUES(?,?)", (i + 1, who))
        db.execute("INSERT INTO message VALUES(?,?,?,?,?,?)", (f"g{i}", i + 1, int((datetime(2026, 12, 1, 10, i).timestamp() - 978307200) * 1e9), text, blob, mine))
    db.commit()
    before = sorted(p.name for p in tmp_path.iterdir())
    env = [f"FAKE_MESSAGES={tmp_path / 'chat.db'}"]
    # Asking for phone numbers or addresses must not work
    got = messages.fetch(0, ["HDFCBK", "+910000000001", "friend@example.com"], reader, env)
    assert [r["guid"] for r in got] == ["g0", "g1", "g7"]
    assert got[1]["text"] == long and got[2] == {"guid": "g7", "sender": "+910000000000", "at": got[2]["at"], "scam": True}
    assert datetime.fromtimestamp(got[0]["at"]) == datetime(2026, 12, 1, 10, 0)
    assert messages.fetch(datetime(2026, 12, 2).timestamp(), ["HDFCBK"], reader, env) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    with pytest.raises(ValueError, match="no messages on this Mac"):
        messages.fetch(0, ["HDFCBK"], reader, ["FAKE_MESSAGES=/nonexistent/chat.db"])


def test_reader_refuses_a_file(reader, tmp_path):
    f = tmp_path / "out.txt"
    f.write_text("")
    r = subprocess.run([str(reader / "Contents/MacOS/FourwallsMessages"), str(f), "0", "HDFCBK"], timeout=20)
    assert r.returncode == 3 and f.read_text() == ""


@pytest.fixture
def web(family_store, monkeypatch):
    s = family_store
    s.set("remind_mac", "0")
    s.close()
    calls = []

    def fetch(since, codes):
        calls.append((since, codes))
        if web_state["problem"]:
            raise ValueError(web_state["problem"])
        return rows()
    web_state = {"problem": "", "calls": calls}
    monkeypatch.setattr(messages, "fetch", fetch)
    monkeypatch.setattr(messages, "reader_ready", lambda: True)
    app = create_app(s.folder, "secret-token")
    with TestClient(app, base_url=BASE, headers={"origin": BASE}) as w:
        w.get("/?t=secret-token")
        w.post("/unlock", data={"passphrase": PASS})
        w.db, w.fake = app.state.store, web_state
        yield w


@pytest.fixture
def family_store(store):
    r = ledger.add_entity(store.c, "Rohan Mehta", "person")
    for f in ("01_hdfc_savings.pdf", "03_hdfc_credit_card.pdf", "04_kotak_savings.csv"):
        put(store.c, f, r)
    store.c.commit()
    return store


def test_messages_page(web):
    assert web.fake["calls"] == []  # nothing is read until the user turns it on
    assert "Start reading" in web.get("/messages").text
    assert web.post("/messages/on", data={"since": "2026-04-01"}).status_code == 400
    assert web.post("/messages/on", data={"since": "2026-04-01", "code": "HDFCBK", "new_code": "+910000000000", "new_bank": "HDFC"}).status_code == 400
    p = web.post("/messages/on", data={"since": "2026-04-01", "code": ["HDFCBK", "KOTAKB", "EVIL"], "skip_HDFCBK": "500"}).text
    assert sorted(web.fake["calls"][0][1]) == ["HDFCBK", "KOTAKB"]
    assert "message says -₹3,080" in p and "Possible fake bank message" in p and "OTP" not in p
    assert "not confirmed" in web.get("/transactions?m=2026-12").text and "not confirmed by a statement" in web.get("/?m=2026-12").text
    mid = web.db.c.execute("SELECT id FROM messages WHERE guid='g4'").fetchone()[0]
    assert "Declined at the shop" in web.post(f"/messages/{mid}", data={"do": "dismiss", "note": "Declined at the shop"}).text
    assert web.get(f"/tx/{web.db.c.execute('SELECT id FROM tx WHERE msg_id IS NOT NULL').fetchone()[0]}").text.count("not in tax") == 1

    web.fake["problem"] = "macOS has not allowed the reader yet."
    assert "has not allowed the reader" in web.post("/messages/fetch").text
    assert states(web.db.c)["g0"] == "confirmed"  # a failed read changes nothing

    # Dropping a sender removes its messages; deleting removes everything and stops reading
    web.fake["problem"] = ""
    web.post("/messages/on", data={"since": "2026-04-01", "code": "HDFCBK"})
    assert not web.db.c.execute("SELECT 1 FROM messages WHERE sender LIKE '%KOTAKB%'").fetchone()
    n = len(web.fake["calls"])
    web.post("/messages/forget")
    web.post("/messages/fetch")
    assert len(web.fake["calls"]) == n and states(web.db.c) == {}
    assert not web.db.c.execute("SELECT 1 FROM tx WHERE msg_id IS NOT NULL").fetchone()


def test_a_message_never_counts_as_a_business_cost(web):
    web.post("/messages/on", data={"since": "2026-04-01", "code": "HDFCBK"})
    t = web.db.c.execute("SELECT id FROM tx WHERE msg_id IS NOT NULL").fetchone()[0]
    web.post(f"/tx/{t}", data={"kind": "expense", "category": "Groceries", "biz_pct": 100})
    assert "1,450" not in web.get("/business").text


def test_bill_from_a_message_can_be_marked_paid(web):
    web.db.c.executemany("INSERT INTO senders(code,bank) VALUES(?,?)", [("HDFCBK", "HDFC")])
    say(web.db.c, "b", "2026-12-25 08:00", "HDFC Bank Card 4417 statement: Total due Rs.9000.00, Min due Rs.450, Due date 15/01/2027")
    web.db.c.commit()
    mid = web.db.c.execute("SELECT id FROM messages").fetchone()[0]
    assert f"/dues/m{mid}/paid" in web.get("/").text
    web.post(f"/dues/m{mid}/paid")
    assert next(d for d in reports.dues(web.db.c) if d["last4"] == "4417")["paid"]
    assert not web.db.c.execute("SELECT 1 FROM statements WHERE paid_on IS NOT NULL").fetchone()


@pytest.mark.parametrize("path,mac_only", [("/messages", False), ("/messages/on", True), ("/messages/build", True), ("/messages/show", True), ("/messages/fetch", True), ("/messages/off", True), ("/messages/forget", True)])
def test_other_devices(path, mac_only):
    assert not any(re.fullmatch(p, path) for p in PERSON.values())
    assert bool(re.fullmatch(MAC_ONLY, path)) == mac_only
