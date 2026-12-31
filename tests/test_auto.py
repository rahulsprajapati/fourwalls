"""Statements that leave nothing in doubt are saved without a question."""
from datetime import date

from fourwalls import ledger
from fourwalls.parse import Row, Statement
from test_template import T, boxes, statement
from test_web import S, ready, upload, web  # noqa: F401


def csv(month, holder="ASHA RAO", last4="4444", wrong=0):
    return (f"HDFC Bank\nAccount Holder: {holder}\nAccount Number: 00000000{last4}\nDate,Description,Debit,Credit,Balance\n"
            f"01/{month:02}/2026,OPENING ITEM,,100.00,1100.00\n05/{month:02}/2026,SHOP,200.00,,{900 + wrong}.00\n09/{month:02}/2026,TEA,50.00,,850.00\n").encode()


def send(c, *files):
    r = c.post("/import", files=[("files", (n, raw)) for n, raw in files])
    while r.url.path == "/import/reading":
        r = c.get("/import/reading?of=9&next=1")
    return r


def save(c, r, **form):
    return c.post(r.url.path + "/save", data={"bank": "HDFC", "kind": "savings", "last4": "4444", "owner": "new", "new_name": "Asha Rao", "new_kind": "person", **form})


def count(c):
    return c.app_store.c.execute("SELECT count(*) FROM statements").fetchone()[0]


def test_one_answer_settles_the_rest(ready):  # noqa: F811
    r = send(ready, *((f"{m}.csv", csv(m)) for m in (4, 5, 6)), ("again.csv", csv(6)), ("wrong.csv", csv(7, wrong=5)))
    assert count(ready) == 0 and r.url.path == "/import"  # a new account is always asked about
    key = next(iter(ready.pending))
    r = ready.get(f"/import/{key}")
    assert "4 more files are waiting" in r.text
    r = save(ready, r, kind="current")
    assert count(ready) == 3 and r.url.path.startswith("/import/") and "does not add up" in r.text  # straight to the next question
    assert "Asha Rao's HDFC current account 4444" in r.text
    t = ready.get("/import").text
    assert "Added 3 files" in t and "already been imported" in t and "Please check the amounts" in t
    assert [x[0] for x in ready.app_store.c.execute("SELECT type FROM accounts WHERE type<>'cash'")] == ["current"]  # the answer about the type is kept
    ids = [x[0] for x in ready.app_store.c.execute("SELECT id FROM statements")]
    assert "Added" not in ready.post("/statements/undo", data={"id": ids}).text and count(ready) == 0


def test_doubt_is_asked_about(ready):  # noqa: F811
    save(ready, send(ready, ("4.csv", csv(4))))
    assert send(ready, ("5.csv", csv(5))).url.path == "/import" and count(ready) == 2
    for n, raw in {"name": csv(6, holder="KABIR SEN"), "account": csv(6, last4="5555"), "sum": csv(6, wrong=5)}.items():
        assert send(ready, (n + ".csv", raw)).url.path != "/import", n
    assert count(ready) == 2
    other = ledger.add_entity(ready.app_store.c, "Kabir Sen", "person")
    r = send(ready, ("name2.csv", csv(8, holder="KABIR SEN")))
    assert "not under the name" in r.text and count(ready) == 2
    ledger.save(ready.app_store.c, Statement(file="x", bank="HDFC", kind="savings", last4="4444", rows=[Row(date(2026, 1, 1), "A", "", 100, None)], start=date(2026, 1, 1), end=date(2026, 1, 2)), other, "z")
    assert send(ready, ("9.csv", csv(9))).url.path != "/import"  # two people have an account that ends in 4444


def test_an_answer_is_used_for_other_files(ready):  # noqa: F811
    locked = (S / "07_sbi_credit_card.pdf").read_bytes()
    send(ready, ("a.pdf", locked), ("b.pdf", locked + b"\n"), ("c.pdf", statement()), ("d.pdf", statement("12")))
    keys = {up["name"]: k for k, up in ready.pending.items()}
    r = ready.post(f"/import/{keys['a.pdf']}/password", data={"password": "sample123"})
    assert r.url.path == "/import/reading"
    ready.get("/import/reading?next=1")
    assert [ready.pending[keys[n]]["state"] for n in ("a.pdf", "b.pdf")] == ["ready", "ready"]
    # Drawing the columns once is enough
    path = f"/import/{keys['c.pdf']}"
    ready.post(path + "/map", data={"bank": "Test Bank", "kind": "savings", **boxes(T)})
    r = ready.post(path + "/save", data={"bank": "Test Bank", "kind": "savings", "last4": "2333", "owner": "new", "new_name": "Asha Rao", "new_kind": "person"})
    while r.url.path == "/import/reading":
        r = ready.get("/import/reading?next=1")
    assert keys["d.pdf"] not in ready.pending and count(ready) == 2
