import io
import re

import pytest
from fastapi.testclient import TestClient

from conftest import PASS, S
from fourwalls import invest, ledger
from fourwalls.db import WrongPassphrase, verify
from fourwalls.web import create_app

BASE = "http://127.0.0.1:8484"
PAGES = ["/", "/overview", "/more", "/import", "/transactions", "/transactions?m=all&q=a%25'", "/spending", "/spending?by=week", "/spending?by=month", "/spending?by=year&part=personal", "/cash", "/business", "/charges", "/people", "/attention", "/backup", "/plan", "/tax", "/ask", "/loans"]


@pytest.fixture
def web(tmp_path):
    app = create_app(tmp_path / "data", "secret-token")
    with TestClient(app, base_url=BASE, headers={"origin": BASE}) as c:
        c.get("/?t=secret-token")
        c.app_store, c.pending = app.state.store, app.state.pending
        yield c


@pytest.fixture
def ready(web):
    assert web.post("/setup", data={"passphrase": PASS, "again": PASS}).status_code == 200
    return web


def upload(c, name, raw=None):
    r = c.post("/import", files={"files": (name, raw or (S / name).read_bytes())})
    return r.url.path


def add(c, name, **form):
    return c.post(upload(c, name) + "/save", data={"bank": "HDFC", "kind": "savings", "last4": "1234", "owner": "new", "new_name": "Rohan Mehta", "new_kind": "person", **form})


def test_locked_out_without_session(tmp_path):
    app = create_app(tmp_path / "data", "secret-token")
    with TestClient(app, base_url=BASE) as c:
        for p in PAGES + ["/setup"]:
            assert c.get(p).status_code == 403
        assert c.get("/?t=wrong").status_code == 403
        assert c.post("/setup", data={"passphrase": PASS, "again": PASS}).status_code == 403


def test_other_sites_are_refused(ready):
    assert ready.post("/attention", data={"key": "x"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert ready.post("/attention", data={"key": "x"}, headers={"origin": "null"}).status_code == 403
    assert ready.get("/", headers={"host": "evil.example"}).status_code == 403
    assert "default-src 'none'" in ready.get("/").headers["content-security-policy"]


def test_every_page_empty_and_full(ready):
    for p in PAGES:
        assert ready.get(p).status_code == 200, p
    assert add(ready, "01_hdfc_savings.pdf").status_code == 200
    for p in PAGES + ["/tx/1", "/?owner=1", "/?account=1", "/cash?m=2026-11", "/transactions?owner=1&kind=charge"]:
        assert ready.get(p).status_code == 200, p
    html = "".join(ready.get(p).text for p in PAGES)
    assert not re.search(r"(src|href|action)=\"(https?:)?//", html)


def test_password_file(ready):
    path = upload(ready, "07_sbi_credit_card.pdf")
    assert "File password" in ready.get(path).text
    assert "did not open" in ready.post(path + "/password", data={"password": "no"}).text
    assert "they add up" in ready.post(path + "/password", data={"password": "sample123", "remember": "on"}).text
    ready.post(path + "/discard")
    assert "they add up" in ready.get(upload(ready, "07_sbi_credit_card.pdf")).text


def test_similar_name_must_be_chosen(ready):
    add(ready, "01_hdfc_savings.pdf")
    path = upload(ready, "06_sbi_savings.xls")
    text = ready.get(path).text
    assert "It looks like Rohan Mehta" in text
    r = ready.post(path + "/save", data={"bank": "SBI", "kind": "savings", "last4": "1357", "owner": ""})
    assert r.status_code == 400 and "Choose who" in r.text


def test_mismatch_needs_a_tick(ready):
    raw = (S / "04_kotak_savings.csv").read_bytes().replace(b'"9,200.00",DR', b'"9,300.00",DR')
    path = upload(ready, "bad.csv", raw)
    assert "does not add up" in ready.get(path).text
    form = {"bank": "Kotak", "kind": "savings", "last4": "2468", "owner": "new", "new_name": "K", "new_kind": "person"}
    assert ready.post(path + "/save", data=form).status_code == 400
    assert ready.app_store.c.execute("SELECT count(*) FROM tx").fetchone()[0] == 0
    assert ready.app_store.c.execute("SELECT count(*) FROM entities").fetchone()[0] == 0
    assert ready.post(path + "/save", data={**form, "accept": "on"}).status_code == 200
    assert "not fully checked" in ready.get("/attention").text
    done = ready.get("/import").text
    assert "Does not add up<small>The balance does not add up at" in done and "No balance to check<small>" not in done
    raw = b"Date,Narration,Debit,Credit\n01/11/2026,TEA,20.00,\n"
    path = upload(ready, "plain.csv", raw)
    assert ready.post(path + "/save", data={**form, "last4": "1111", "accept": "on"}).status_code == 200
    assert "No balance to check<small>No balances were found" in ready.get("/import").text


def test_columns_are_remembered(ready):
    raw = b"When,What,Gone,Came,Left\n01/11/2026,<script>alert(1)</script>,20.00,,80.00\n"
    path = upload(ready, "odd.csv", raw)
    assert "does not know this layout" in ready.get(path).text
    r = ready.post(path + "/columns", data={"col0": "date", "col1": "desc", "col2": "debit", "col3": "credit", "col4": "balance"})
    assert "they add up" in r.text and "<script>alert" not in r.text and "&lt;script&gt;" in r.text
    assert "they add up" in ready.get(upload(ready, "odd2.csv", raw.replace(b"20.00,,80", b"30.00,,70"))).text


def test_same_file_twice_and_investments(ready):
    add(ready, "01_hdfc_savings.pdf")
    assert "already been imported" in ready.get(upload(ready, "01_hdfc_savings.pdf")).text
    assert "layout Fourwalls does not know" in ready.get(upload(ready, "x.csv", b"ISIN,Folio,NAV\nINE1,2,3\n")).text
    page = ready.get(upload(ready, "pnl.csv", b"P&L Statement for Equity\nSymbol,ISIN,Quantity,Buy Value,Sell Value,Realized P&L\nABC,INE000A01010,5,500,600,100\n")).text
    assert "You do not need it" in page and "does not know" not in page
    assert "How to get your files from Zerodha" in ready.get("/import").text and "#zerodha" in ready.get("/investments").text


def test_business_with_new_owner(ready):
    r = add(ready, "02_hdfc_current.xlsx", kind="current", new_name="Mehta Digital", new_kind="business", parent_name="Rohan Mehta")
    assert r.status_code == 200
    assert "Business of Rohan Mehta" in ready.get("/people").text
    ids = re.findall(r'name="id" value="(\d+)"', ready.get("/business").text)
    assert ids
    ready.post("/business", data={"id": ids[0], "do": "personal"})
    assert ids[0] not in re.findall(r'name="id" value="(\d+)"', ready.get("/business").text)


def test_cash_form_receipt(ready):
    add(ready, "01_hdfc_savings.pdf")
    form = {"owner": "1", "date": "2026-11-16", "amount": "1,200.50", "descr": "Lunch", "category": "Food"}
    assert ready.post("/cash", data=form, files={"receipt": ("a.png", b"\x89PNG1234")}).status_code == 200
    t = ready.app_store.c.execute("SELECT * FROM tx WHERE src='cash'").fetchone()
    assert t["amount"] == -120050
    r = ready.get(f"/receipt/{t['id']}")
    assert r.content == b"\x89PNG1234" and r.headers["content-type"] == "image/png"
    assert ready.post("/cash", data=form, files={"receipt": ("a.html", b"<script>")}).status_code == 400
    assert ready.post("/cash", data={**form, "amount": "abc"}).status_code == 400


def test_backup_restore_pages(ready, tmp_path):
    add(ready, "01_hdfc_savings.pdf")
    out = tmp_path / "out"; out.mkdir()
    assert "Saved fourwalls-" in ready.post("/backup", data={"folder": str(out), "daily": "on"}).text
    raw = next(out.iterdir()).read_bytes()
    bad = ready.post("/restore", data={"passphrase": "not the passphrase"}, files={"file": ("b", raw)})
    assert bad.status_code == 400 and "Nothing was changed" in bad.text
    assert ready.post("/restore", data={"passphrase": PASS}, files={"file": ("b", raw)}).status_code == 200
    assert ready.app_store.c.execute("SELECT count(*) FROM tx").fetchone()[0] == 15


def test_locked_after_restart_then_unlock(ready, tmp_path):
    ready.app_store.close()
    assert "Passphrase" in ready.get("/").text
    assert "does not open" in ready.post("/unlock", data={"passphrase": "wrong"}).text
    assert "Start with a statement" in ready.post("/unlock", data={"passphrase": PASS}).text


def test_investments_and_net_worth(ready):
    for n, data in (("01_hdfc_savings.pdf", {"owner": "new", "new_name": "Rohan Mehta", "new_kind": "person", "bank": "HDFC", "kind": "savings", "last4": "1234"}),
                    ("13_stock_holdings.csv", {"owner": "1", "as_of": "2026-11-30"}), ("15_zerodha_tradebook.csv", {"owner": "1"}), ("12_mutual_fund_cas.pdf", {"owner": "1"})):
        at = upload(ready, n)
        assert ready.get(at).status_code == 200
        r = ready.post(f"{at}/save", data=data)
        assert r.status_code == 200, (n, r.text[-900:])
    p = ready.get("/investments?fy=2026").text
    for words in ("EXAMPLEIND", "Example Flexi Cap Fund", "Long term", "+₹2,560", "Matches a purchase of Example Flexi Cap Fund", "How many grams"):
        assert words in p, words
    assert "already been imported" in ready.get(upload(ready, "13_stock_holdings.csv")).text
    ready.post("/investments/gold", data={"owner": 1, "day": "2026-11-06", "grams": "0.0721", "amount": "1000.0"})
    ready.post("/investments/gold-price", data={"price": "14,000"})
    p = ready.get("/investments").text
    assert "How many grams" not in p and "₹1,009.40" in p
    before = ready.get("/net-worth").text
    p = ready.post("/net-worth", data={"owner": 1, "name": "Home loan", "kind": "loan", "amount": "5,00,000", "as_of": "2026-12-01"}).text
    assert "-₹5,00,000" in p and p != before
    assert ready.post("/net-worth", data={"owner": 1, "name": "x", "kind": "asset", "amount": "-5", "as_of": "2026-12-01"}).status_code == 400
    assert "-₹4,00,000" in ready.post("/net-worth/1", data={"do": "update", "amount": "400000"}).text
    assert "Home loan" not in ready.post("/net-worth/1", data={"do": "delete"}).text
    ready.post("/investments/files/1/undo")
    assert "13_stock_holdings.csv" not in ready.get("/investments").text


def test_tax_page(ready):
    add(ready, "01_hdfc_savings.pdf")
    p = ready.get("/tax").text
    assert "Incomplete estimate" in p and "First Schedule" in p
    form = {"who": 1, "fy": "2026"}
    p = ready.post("/tax/details", data={**form, "gross": "15,00,000", "tds": "50000"}).text
    assert "₹14,25,000" in p and "Pay by" in p  # salary after the standard deduction
    assert ready.post("/tax/details", data={**form, "method": "presumptive"}).status_code == 400
    assert ready.post("/tax/details", data={**form, "fy": "1999"}).status_code == 400
    item = {**form, "kind": "credit", "name": "TDS on fees", "on": "2026-10-01", "amount": "50000"}
    assert "no advance tax is needed" in ready.post("/tax/items", data=item).text
    for bad in ({"on": "2025-10-01"}, {"amount": "-5"}, {"kind": "x"}, {"who": 99}):
        assert ready.post("/tax/items", data={**item, **bad}).status_code == 400
    assert "TDS on fees" not in ready.post("/tax/items/1/delete", data=form).text


def test_change_passphrase(ready, tmp_path):
    add(ready, "01_hdfc_savings.pdf")
    s, new = ready.app_store, "a brand new 'phrase'"
    old_backup = s.export(tmp_path / "old.fwbackup")
    form = {"old": PASS, "new": new, "again": new}
    for bad in ({"old": "wrong one"}, {"again": "something else"}, {"new": "short", "again": "short"}, {"new": PASS, "again": PASS}):
        assert ready.post("/settings/passphrase", data={**form, **bad}).status_code == 400
        assert s.passphrase == PASS
    assert "Passphrase changed" in ready.post("/settings/passphrase", data=form).text
    s.set("still", "writes")  # goes to the new file, not the replaced one
    s.close()
    for wrong in (PASS,):
        with pytest.raises(WrongPassphrase):
            s.open(wrong)
    s.open(new)
    assert s.get("still") == "writes" and s.c.execute("SELECT count(*) FROM tx").fetchone()[0] == 15
    verify(old_backup, PASS)
    verify(s.export(tmp_path / "new.fwbackup"), new)
    assert not list(s.folder.glob("*.part"))


def test_failed_passphrase_change_keeps_everything(ready, monkeypatch):
    add(ready, "01_hdfc_savings.pdf")
    s = ready.app_store
    def full(*a): raise OSError("disk full")
    monkeypatch.setattr("fourwalls.db.verify", full)
    with pytest.raises(OSError):
        s.change_passphrase(PASS, "a brand new phrase")
    s.close(); s.open(PASS)
    assert s.c.execute("SELECT count(*) FROM tx").fetchone()[0] == 15 and not list(s.folder.glob("*.part"))


def test_plan_page(ready):
    assert "None found yet" in ready.get("/plan").text
    add(ready, "01_hdfc_savings.pdf")
    p = ready.post("/plan/budgets", data={"owner": 1, "category": "Food", "amount": "100"}).text
    assert "Food" in ready.get("/plan?m=2026-11").text and "% used" in p
    assert "₹200" in ready.post("/plan/budgets", data={"owner": 1, "category": "Food", "amount": "200"}).text
    assert ready.app_store.c.execute("SELECT count(*) FROM budgets").fetchone()[0] == 1
    for bad in ({"category": "x"}, {"amount": "-1"}, {"owner": 99}):
        assert ready.post("/plan/budgets", data={"owner": 0, "category": "Food", "amount": "5", **bad}).status_code == 400
    goal = {"name": "<b>Trip", "target": "1,00,000", "saved": "10000", "by_date": "2099-01-01"}
    p = ready.post("/plan/goals", data=goal).text
    assert "&lt;b&gt;Trip" in p and "₹90,000" in p
    for bad in ({"by_date": "2020-01-01"}, {"target": "0"}, {"name": " "}):
        assert ready.post("/plan/goals", data={**goal, **bad}).status_code == 400
    assert "Reached" in ready.post("/plan/goals/1", data={"do": "update", "saved": "100000"}).text
    assert "Trip" not in ready.post("/plan/goals/1", data={"do": "delete"}).text
    ready.post("/plan/budgets/1/delete")
    r = ready.get("/tax/export?who=1&fy=2026")
    assert r.content[:2] == b"PK" and re.search(r'filename="Fourwalls-[\w-]+-2026-27\.xlsx"', r.headers["content-disposition"])
    assert ready.get("/tax/export?who=99&fy=2026").status_code == 400


def test_reset_needs_the_word_and_the_passphrase(ready, tmp_path):
    import keyring
    from fourwalls.web import Keys
    add(ready, "01_hdfc_savings.pdf")
    s, keys = ready.app_store, Keys(tmp_path / "data")
    backup = s.export(tmp_path / "mine.fwbackup")
    s.restore(backup.read_bytes(), PASS)  # leaves an older copy in the data folder
    for what in ("passphrase", "email password", "file passwords"):
        keys.set(what, "[]")
    (s.folder / "notes.txt").write_text("not ours")
    upload(ready, "02_hdfc_current.xlsx")
    asked = ready.get("/settings/reset").text
    assert "1 statement, 15 transactions" in asked and "1 older copy" in asked and "never made a backup" in asked
    for bad in ({}, {"word": "delete", "passphrase": PASS}, {"word": "DELETE", "passphrase": "wrong"}, {"passphrase": PASS}):
        r = ready.post("/settings/reset", data=bad)
        assert r.status_code == 400 and "Nothing was deleted" in r.text
    assert s.c.execute("SELECT count(*) FROM tx").fetchone()[0] == 15 and len(s.copies()) == 1 and ready.pending
    r = ready.post("/settings/reset", data={"word": "DELETE", "passphrase": PASS})
    assert r.url.path == "/setup" and not ready.pending and not keyring.get_keyring().d
    assert [p.name for p in s.folder.iterdir()] == ["notes.txt"] and backup.exists()
    ready.post("/setup", data={"passphrase": "another passphrase", "again": "another passphrase"})
    assert s.c.execute("SELECT count(*) FROM tx").fetchone()[0] == 0


def test_undo_several_files(ready):
    add(ready, "01_hdfc_savings.pdf")
    who = ready.app_store.c.execute("SELECT id FROM entities").fetchone()[0]
    add(ready, "04_kotak_savings.csv", bank="Kotak", last4="2468", owner=who)
    add(ready, "03_hdfc_credit_card.pdf", kind="card", last4="9876", owner=who)
    left = lambda: [r[0] for r in ready.app_store.c.execute("SELECT id FROM statements ORDER BY id")]
    assert left() == [1, 2, 3] and ready.get("/import").text.count('form="undo"') == 3
    assert ready.post("/statements/undo").status_code == 400
    assert ready.post("/statements/undo", data={"id": [1, 99]}).status_code == 400 and left() == [1, 2, 3]  # all or nothing
    assert ready.post("/statements/undo", data={"id": [1, 3, 3]}).status_code == 200 and left() == [2]
    assert {r[0] for r in ready.app_store.c.execute("SELECT DISTINCT statement_id FROM tx WHERE statement_id IS NOT NULL")} == {2}


def test_several_files_show_progress(ready):
    names = ["01_hdfc_savings.pdf", "04_kotak_savings.csv", "06_sbi_savings.xls"]
    r = ready.post("/import", files=[("files", (n, (S / n).read_bytes())) for n in names])
    assert r.url.path == "/import/reading" and "File 1 of 3: 01_hdfc" in r.text and 'value="0" max="3"' in r.text
    key = next(iter(ready.pending))
    assert ready.get(f"/import/{key}").url.path == "/import/reading"  # not ready to check yet
    step = re.search(r"url=(\S+?)\"", r.text)[1].replace("&amp;", "&")
    for n in (2, 3):
        r = ready.get("/import/reading?of=3&next=1" if n == 2 else step)
        assert f"File {n} of 3: {names[n - 1]}" in r.text and f'value="{n - 1}" max="3"' in r.text
    r = ready.get("/import/reading?of=3&next=1")
    assert r.url.path == "/import" and r.text.count("Whose is it?") == 3
    r = ready.post("/import", files=[("files", (f"{n}.csv", b"x")) for n in range(41)])
    assert r.status_code == 400 and "up to 40" in r.text and len(ready.pending) == 3


def test_filter_imported_files(ready):
    add(ready, "01_hdfc_savings.pdf")
    path = upload(ready, "plain.csv", b"Date,Narration,Debit,Credit\n01/11/2026,TEA,20.00,\n")
    ready.post(path + "/save", data={"bank": "SBI", "kind": "savings", "last4": "1", "owner": "new", "new_name": "Asha", "new_kind": "person", "accept": "on"})
    other = ready.app_store.c.execute("SELECT id FROM accounts WHERE bank='SBI'").fetchone()[0]
    for q, hdfc, sbi in (("", 1, 1), ("?account=1", 1, 0), (f"?account={other}", 0, 1), ("?check=ok", 1, 0), ("?check=unchecked", 0, 1), ("?check=mismatch", 0, 0), ("?account=1&check=unchecked", 0, 0), ("?account=x", 1, 1)):
        t = ready.get("/import" + q).text
        assert ("<td class=\"wrap\">01_hdfc_savings.pdf" in t, "<td class=\"wrap\">plain.csv" in t) == (hdfc, sbi), q
    assert "0 of 2 files" in ready.get("/import?check=mismatch").text


def test_charges_of_each_credit_card(ready):
    from fourwalls import reports
    for name, bank, last4 in (("03_hdfc_credit_card.pdf", "HDFC", "4417"), ("05_kotak_credit_card.pdf", "Kotak", "1"), ("01_hdfc_savings.pdf", "HDFC", "9")):
        ready.post(upload(ready, name) + "/save", data={"bank": bank, "kind": "savings" if "savings" in name else "card", "last4": last4, "owner": "new", "new_name": name, "new_kind": "person", "accept": "on"})
    c, span = ready.app_store.c, ("2026-04-01", "2027-03-31")
    kinds, cards = ("forex", "gst", "interest", "other"), reports.card_charges(c, *span)
    assert {r["last4"] for r in cards} == {"4417", "1"}  # not the savings account
    for r in cards:
        rows = reports.card_charge_rows(c, r["account_id"], *span)
        assert r["total"] == sum(r[k] for k in kinds) == sum(x["total"] for x in rows)
        assert all(sum(x[k] for x in rows) == r[k] for k in kinds)
    hdfc = next(r for r in cards if r["last4"] == "4417")
    assert [hdfc[k] for k in kinds] == [6328 + 43596, 1139 + 7847, 0, 0]
    assert sum(r["total"] for r in cards) == sum(r["total"] for r in reports.charges(c, *span) if r["last4"] != "9")
    t = ready.get(f"/charges?m=all&card={hdfc['account_id']}").text
    assert "HDFC 4417, charge by charge" in t and t.count("FCY MARKUP FEE") == 2 and "₹499.24" in t
    assert t.count("Interest and late fees</th>") == 1  # only in the table of all cards, as this card has none
    # A fee inside a purchase, on a card whose other charges are gone
    c.execute("UPDATE tx SET kind='expense', category='Other' WHERE account_id=? AND kind='charge'", (hdfc["account_id"],))
    c.execute("UPDATE tx SET markup=1000, markup_gst=180 WHERE descr LIKE 'HOTEL EXAMPLE%' AND account_id=?", (hdfc["account_id"],))
    row = reports.card_charge_rows(c, hdfc["account_id"], *span)
    assert [(r["descr"][:5], r["forex"], r["gst"], r["total"]) for r in row] == [("HOTEL", 1000, 180, 1180)]
    c.execute("UPDATE tx SET markup=0, markup_gst=0")
    assert next(r["total"] for r in reports.card_charges(c, *span) if r["last4"] == "4417") == 0  # still listed
    assert "took no charges" in ready.get(f"/charges?m=all&card={hdfc['account_id']}").text
    for bad in ("x", "999", ""):
        assert "charge by charge" not in ready.get(f"/charges?m=all&card={bad}").text


def test_gold_etf_is_shown_with_stocks(ready):
    c = ready.app_store.c
    who = ledger.add_entity(c, "Asha Example", "person")
    p = lambda name, value: {"folio": "", "name": name, "isin": "", "asset": "stock", "qty": 1_000_000, "cost": value, "value": value, "opening": None}
    invest.save(c, {**invest._blank("holdings", "Zerodha"), "positions": [p("GOLDBEES", 100_00), p("NIFTYBEES", 300_00)]}, "h", who, "h", "2026-06-01")
    ready.post("/investments/gold", data={"owner": who, "day": "2026-06-01", "grams": "1", "amount": "500"})
    ready.post("/investments/gold-price", data={"price": "600"})
    text = ready.get("/investments").text
    where = text.split("What you have")[1].split("</section>")[0]
    assert "Shares and ETFs" in where and "₹400" in where and "Digital gold" in where and "₹600" in where and "Gold or silver ETF" not in where
    assert "Gold or silver ETF, or gold bond" in text and "their own tax rules" in text


def test_safegold_statement_on_the_pages(ready):
    from test_invest import YEAR
    ledger.add_entity(ready.app_store.c, "Asha Example", "person")
    head = "Date,User ID,Distributor,Transaction ID,Transaction Type,Particulars,Gold Grams,Closing Balance Grams"
    path = upload(ready, "gold.csv", "\n".join([head, *YEAR]).encode())
    page = ready.get(path).text
    assert "A SafeGold statement with 4 entries, from 1 May 2024 to 2 Jun 2024" in page and "Delivery" in page
    ready.post("/investments/gold-price", data={"price": "10000"})
    page = ready.post(path + "/save", data={"owner": "1"}).text
    assert "Physical gold" in page and "1.5 g" in page and "1.51 g" in page and "SafeGold statement" in page
    where = page.split("What you have")[1].split("</section>")[0]
    assert "₹30,100" in where
    fid = ready.app_store.c.execute("SELECT id FROM invest_files WHERE kind='safegold'").fetchone()[0]
    assert "Physical gold" not in ready.post(f"/investments/files/{fid}/undo").text
    assert ready.get("/net-worth").status_code == ready.get("/tax").status_code == 200


def test_investments_by_type(ready):
    c = ready.app_store.c
    who = ledger.add_entity(c, "Asha Example", "person")
    p = lambda name, asset, cost, value: {"folio": "", "name": name, "isin": "", "asset": asset, "qty": 1_000_000, "cost": cost, "value": value, "opening": None}
    invest.save(c, {**invest._blank("holdings", "Zerodha"), "positions": [p("ABCLTD", "stock", 1000_00, 1200_00), p("NEWCO", "stock", None, 50_00), p("EXAMPLE FUND - DIRECT PLAN", "mf", 2000_00, 1500_00)]}, "h", who, "h", "2026-06-01")
    ready.post("/investments/gold", data={"owner": who, "day": "2026-06-01", "grams": "1", "amount": "500"})
    rows = {g["key"]: g for g in invest.overview(invest.holdings(c), [])}
    assert (rows["equity"]["invested"], rows["equity"]["value"], rows["equity"]["gain"], rows["equity"]["pct"], rows["equity"]["unknown"]) == (1000_00, 1250_00, 200_00, 20.0, 1)
    assert (rows["mf"]["gain"], rows["gold"]["gain"], rows["gold"]["invested"]) == (-500_00, None, 500_00)
    text = ready.get("/investments").text
    assert "Loss ₹500" in text and "Profit ₹200" in text and "Loss ₹300" in text and "price of one gram</a> to see" in text  # 200 - 500 in all
    assert 'href="/investments" aria-current=page' in text and "aria-current=page" not in text.split('href="/more"')[1].split(">")[0]
    only = ready.get("/investments?kind=mf").text
    assert "EXAMPLE FUND" in only and "ABCLTD" not in only and "Add gold" not in only
    assert "Add gold" in ready.get("/investments?kind=gold").text and "ABCLTD" in ready.get("/investments?kind=nonsense").text
    assert "₹" not in "".join(ready.post("/hide", data={"on": "1", "back": "/investments"}).text.split("What you have")[1].split("</section>")[0])
