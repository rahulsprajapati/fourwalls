from datetime import date

import pytest

from conftest import PASS, put
from fourwalls import ledger, readers, reports
from fourwalls.db import Store, WrongPassphrase
from fourwalls.parse import parse

NOV = ("2026-11-01", "2026-11-30")


def one(c, like):
    r = c.execute("SELECT * FROM v WHERE descr LIKE ? AND src<>'mirror'", (like,)).fetchall()
    assert len(r) == 1, [x["descr"] for x in r]
    return r[0]


def csv_statement(rows, name="x.csv"):
    return parse(readers.read(("Date,Narration,Withdrawal,Deposit,Balance\n" + "\n".join(rows)).encode(), name))


def test_transfers_pair_and_are_not_spending(family):
    c = family.c
    pairs = c.execute("SELECT a.descr AS a, b.descr AS b, a.amount AS x, b.amount AS y FROM v a JOIN v b ON b.id=a.pair WHERE a.amount<0 AND a.src<>'mirror' AND b.src<>'mirror'").fetchall()
    assert sorted(-p["x"] for p in pairs) == [412000, 500000, 631000, 784500, 920000, 1845000, 4000000, 15000000]
    assert all(p["x"] == -p["y"] for p in pairs)
    unpaired = c.execute("SELECT descr FROM v WHERE kind='transfer' AND pair IS NULL AND category<>'Cash withdrawal'").fetchall()
    assert not unpaired


def test_month_totals_by_hand(family):
    s = reports.summary(family.c, *NOV)
    # 95,400 + 25,000 HUF pay + 4,32,029.50 + 18,000 + 25,000 gift + 312 + 388 + 1,240
    assert s["income"] == 59736950
    # 10,000 + 5,000 + 1,000 + 5,000 HUF
    assert s["invested"] == 2100000
    # TDS 4,000 + GST 2,746
    assert s["tax"] == 674600
    # 590 remittance + 1,00,000 salaries + 6,490 + 12,000 + 8,850 + 295
    assert s["business"] == 12822500
    assert s["income"] - s["business"] - s["tax"] - s["spent"] - s["invested"] == s["left"]
    assert s["atm"] == 500000


def test_spent_equals_its_parts(family):
    over, cats = reports.spending(family.c, *NOV, "day")
    total = sum(x for _, x in cats)
    s = reports.summary(family.c, *NOV)
    assert total == sum(x for _, x in over) == s["spent"] + s["business"]
    for g in ("week", "month", "year"):
        assert sum(x for _, x in reports.spending(family.c, *NOV, g)[0]) == total
    p, b = (sum(x for _, x in reports.spending(family.c, *NOV, "month", part=k)[1]) for k in ("personal", "business"))
    assert (p, b) == (s["spent"], s["business"])


def test_overview_adds_up_to_family(family):
    s, groups = reports.summary(family.c, *NOV), reports.overview(family.c, *NOV)
    for k in ("income", "spent", "business", "invested", "tax", "atm"):
        assert sum(g[k] for g in groups) == s[k]
    assert {g["name"] for g in groups} == {"Rohan Mehta", "Mehta Digital Services", "Kavya Mehta", "ROHAN MEHTA HUF"}
    # A person's view includes their business, never their HUF
    r = reports.summary(family.c, *NOV, owner=family.ids["rohan"])
    assert r["income"] == 59736950 - 9540000 - 2500000 - 38800


def test_overlap_and_identical_purchases_and_undo(store):
    c = store.c
    who = ledger.add_entity(c, "Asha Rao", "person")
    a = csv_statement(["01/11/2026,A,10.00,,90.00", "02/11/2026,B,10.00,,80.00"], "a.csv")
    b = csv_statement(["02/11/2026,B,10.00,,80.00", "03/11/2026,C,10.00,,70.00"], "b.csv")
    a.bank = b.bank = "HDFC"
    assert ledger.save(c, a, who, "h1") == (2, 0)
    assert ledger.save(c, b, who, "h2") == (1, 1)
    with pytest.raises(ValueError):
        ledger.save(c, a, who, "h1")
    row = one(c, "B")
    ledger.edit(c, row["id"], "expense", "Food", 40, "lunch")
    ledger.undo(c, c.execute("SELECT id FROM statements WHERE hash='h1'").fetchone()[0])
    assert [r["descr"] for r in c.execute("SELECT * FROM v ORDER BY date")] == ["B", "C"]
    kept = one(c, "B")
    assert (kept["category"], kept["biz_pct"], kept["note"], kept["src"]) == ("Food", 40, "lunch", "user")


def test_two_identical_card_purchases_stay(family):
    assert family.c.execute("SELECT count(*) FROM v WHERE descr='Corner Cafe'").fetchone()[0] == 2


def test_undo_everything_leaves_nothing(family):
    c = family.c
    for r in c.execute("SELECT id FROM statements").fetchall():
        ledger.undo(c, r[0])
    assert c.execute("SELECT count(*) FROM tx").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM deel").fetchone()[0] == 0


def test_names(store):
    c = store.c
    ledger.add_entity(c, "MR ROHAN MEHTA", "person")
    ledger.add_entity(c, "ROHAN MEHTA HUF", "huf")
    assert ledger.match_owner(c, "Rohan Mehta")[0]
    exact, near = ledger.match_owner(c, "Mr. ROHAN K MEHTA")
    assert exact is None and [n["kind"] for n in near] == ["person"]
    assert ledger.similar("R SHARMA", "Rohit Sharma") and not ledger.similar("Kavya Mehta", "Rohan Mehta")
    assert not ledger.similar("Rohan Mehta", "Rohan Mehta HUF")
    assert not ledger.similar("Rohan K Mehta", "Kavya Mehta") and ledger.similar("S Rohit Sharma", "Rohit Sharma")


def test_merge_and_undo(family):
    c, ids = family.c, family.ids
    other = ledger.add_entity(c, "R Mehta", "person")
    ledger.merge(c, other, ids["rohan"])
    assert ledger.match_owner(c, "R MEHTA")[0] == ids["rohan"]
    ledger.unmerge(c, other)
    assert ledger.match_owner(c, "R MEHTA")[0] == other
    with pytest.raises(ValueError):
        ledger.merge(c, ids["rohan"], ids["huf"])


def test_rule_applies_to_all_but_not_hand_edits(family):
    c = family.c
    t = one(c, "%TEA STALL%")
    ledger.edit(c, t["id"], "expense", "Office", 100, remember="tea stall")
    ledger.edit(c, one(c, "%CLOUD HOSTING%")["id"], "expense", "Office", 50)
    ledger.refresh(c)
    assert (one(c, "%CLOUD HOSTING%")["category"], one(c, "%CLOUD HOSTING%")["biz_pct"]) == ("Office", 50)
    with pytest.raises(ValueError):
        ledger.edit(c, t["id"], "expense", "Office", 100, remember="not there")


def test_a_upi_handle_is_not_who_was_paid():
    assert ledger.classify("UPI-TASTY THALI-meena@airtel", -100, "savings")[1] == "Other"
    assert ledger.classify("UPI-AIRTEL-airtel@ybl", -100, "savings")[1] == "Utilities"


def test_business_is_only_suggested(family):
    t = one(family.c, "%CLOUD HOSTING%")
    assert (t["biz_pct"], t["biz_ok"]) == (100, 0)
    assert one(family.c, "UPI-FRESHBASKET%")["biz_pct"] == 0


def test_cash_counts_once(family):
    c, who = family.c, family.ids["rohan"]
    before = reports.summary(c, *NOV)["spent"]
    w = next(w for w in reports.wallets(c, *NOV) if w["owner"] == who)
    assert (w["withdrawn"], w["unaccounted"]) == (500000, 500000)
    ledger.add_cash(c, who, "2026-11-16", 260000, "Vegetables", "out", "Groceries")
    assert reports.summary(c, *NOV)["spent"] == before + 260000
    assert ledger.count_cash(c, who, "2026-11-30", 200000) == 40000
    w = next(w for w in reports.wallets(c, *NOV) if w["owner"] == who)
    assert (w["spent"], w["unaccounted"]) == (300000, 200000)
    with pytest.raises(ValueError):
        ledger.count_cash(c, who, "2026-11-30", 900000)
    ledger.refresh(c)
    assert next(w for w in reports.wallets(c, *NOV) if w["owner"] == who)["unaccounted"] == 200000


def test_cash_moved_wallet_survives_refresh(family):
    c = family.c
    m = c.execute("SELECT id FROM tx WHERE src='mirror'").fetchone()[0]
    ledger.move_cash(c, m, family.ids["kavya"])
    ledger.refresh(c)
    assert next(w for w in reports.wallets(c, *NOV) if w["withdrawn"])["owner"] == family.ids["kavya"]


@pytest.mark.parametrize("parts,allowed", [([999900], 999900), ([1000000], 1000000), ([1000100], 0), ([600000, 400000], 1000000), ([600000, 400100], 0)])
def test_ten_thousand_rule(family, parts, allowed):
    c, who = family.c, family.ids["biz"]
    for i, p in enumerate(parts):
        ledger.add_cash(c, who, "2026-11-20", p, "Repairs", "out", "Office", payee=["Ravi", " RAVI "][i], biz_pct=100, include_tax=True)
    assert reports.cash_tax(c, *NOV)[0] == allowed
    assert any("over ₹\u206010,000" in i["title"] for i in reports.attention(c)) == (allowed == 0)


def test_cash_tax_needs_business_and_payee(family):
    with pytest.raises(ValueError):
        ledger.add_cash(family.c, family.ids["rohan"], "2026-11-20", 100, "x", "out", "Food", payee="A", include_tax=True)
    with pytest.raises(ValueError):
        ledger.add_cash(family.c, family.ids["rohan"], "2026-11-20", 100, "x", "out", "Food", biz_pct=100, include_tax=True)


def test_forex(family):
    f = {r["fx_cur"]: r for r in reports.forex(family.c, *NOV) if r["bank"] == "HDFC"}
    assert (f["USD"]["markup"], f["USD"]["gst"], f["USD"]["total"]) == (6328, 1139, 188267)
    assert round(f["USD"]["rate"], 2) == 90.40 and round(f["SGD"]["cost_pct"], 2) == 4.13
    r = reports.remittances(family.c)[0]
    assert (r["gross"], r["deel_fee"], r["bank_charges"], r["net"], round(r["rate"], 2)) == (480000, 500, 59000, 43143950, 90.10)


def test_attention_and_missing(family):
    titles = " ".join(i["title"] for i in reports.attention(family.c))
    assert "paid to an HUF" in titles and "received by ROHAN MEHTA HUF" in titles
    assert reports.missing(family.c, date(2026, 12, 28)) == []
    gaps = reports.missing(family.c, date(2027, 1, 5))
    assert len(gaps) == 11 and all(g["gaps"] == ["2026-12"] for g in gaps)


def dump(c):
    return {t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in ("entities", "accounts", "statements", "tx", "deel", "rules", "settings")}


def test_backup_round_trip(family, tmp_path):
    out = tmp_path / "Google Drive's folder"
    out.mkdir()
    ledger.add_cash(family.c, family.ids["rohan"], "2026-11-16", 100, "Tea", "out", "Food", receipt=b"\x00img", receipt_type="image/png")
    raw = family.backup(out).read_bytes()
    assert b"ROHAN" not in raw and b"SQLite" not in raw
    new = Store(tmp_path / "other mac")
    new.restore(raw, PASS)
    assert dump(new.c) == dump(family.c)
    with pytest.raises(WrongPassphrase):
        new.restore(raw, "wrong passphrase")
    with pytest.raises((WrongPassphrase, ValueError)):
        new.restore(b"junk" * 2000, PASS)
    assert dump(new.c) == dump(family.c)
    new.close()


def test_restore_keeps_what_was_there(family, tmp_path):
    out = tmp_path / "b"; out.mkdir()
    raw = family.backup(out).read_bytes()
    family.set("marker", "x")
    family.restore(raw, PASS)
    assert family.get("marker") is None
    saved = list(family.folder.glob("before-restore-*.db"))
    old = Store(tmp_path / "old"); old.restore(saved[0].read_bytes(), PASS)
    assert old.get("marker") == "x"
    old.close()


def test_backup_keeps_ten_and_only_deletes_its_own(store, tmp_path):
    out = tmp_path / "b"; out.mkdir()
    for i in range(12):
        (out / f"fourwalls-2026-01-{i + 1:02d}-000000.fwbackup").write_bytes(b"x")
    (out / "my photo.jpg").write_bytes(b"x")
    store.backup(out)
    assert len(list(out.glob("*.fwbackup"))) == 10 and (out / "my photo.jpg").exists()


def test_passphrase_rules(tmp_path):
    s = Store(tmp_path / "d")
    with pytest.raises(ValueError):
        s.create("short")
    assert not s.exists


@pytest.mark.parametrize("desc,kind,category", [
    ("CAFE EXAMPLE SINGAPORE SGD 24.00 @ 69.20 (0% markup)", "expense", "Food"), ("FCY MARKUP FEE 3.5%", "charge", "Forex markup"),
    ("ATM WDL CHARGE INCL GST 161126", "charge", "ATM fee"), ("GST 18% ON MARKUP", "charge", "GST on charges"), ("GST ON INWARD REMITTANCE CHARGES", "charge", "GST on charges"),
    ("NWD-512967XXXXXX1234-PUNE", "transfer", "Cash withdrawal"), ("UPI-MOBILE RECHARGE", "expense", "Utilities"), ("CA FEES", "expense", "Professional fees"),
])
def test_labels(desc, kind, category):
    assert ledger.classify(desc, -100, "savings")[:2] == (kind, category)
