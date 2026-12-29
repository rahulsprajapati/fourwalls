import subprocess

import pytest

from fourwalls import ledger, suggest
from test_web import S, upload  # noqa: F401
from test_web import *  # noqa: F401,F403

HEAD = "Date,Narration,Debit,Credit\n"


def load(ready, name, rows, owner="new"):
    raw = (HEAD + "".join(f"{d}/11/2026,{t},{a}\n" for d, t, a in rows)).encode()
    r = ready.post(upload(ready, name, raw) + "/save", data={"bank": "HDFC", "kind": "savings", "last4": "1", "owner": owner, "new_name": "Asha", "new_kind": "person", "accept": "on"})
    assert r.status_code == 200


def row(c, like):
    return c.execute("SELECT * FROM v WHERE descr LIKE ? ORDER BY id DESC", (like + "%",)).fetchone()


def test_words_leave_out_codes():
    assert suggest.words("UPI-GREENLEAF ORGANICS-greenleaf@okaxis-YESB0YBLUPI-412345678901-UPI") == ("GREENLEAF", "ORGANICS")
    assert suggest.words("UPI-1MG-1mg@ybl") == ("1MG",) and suggest.words("UPI-9000000003@ybl") == ()
    assert suggest.words("UPI-MEENA-meena.k21@okaxis-88-NOV RENT") == suggest.words("UPI/meena.other@ybl/MEENA/NOV RENT") == ("MEENA", "NOV", "RENT")
    assert suggest.words("UPI-freshmart@ybl-411") == ("FRESHMART",)


def test_suggestions_learn_and_wait_for_a_yes(ready, monkeypatch):  # noqa: F811
    c = ready.app_store.c
    load(ready, "a.csv", [("01", "UPI-GREENLEAF-g@ybl-411", "250.00,"), ("02", "UPI-GREENLEAF-g@ybl-977", "50.00,"), ("03", "UPI-RAHIM-r@ybl", "900.00,"), ("04", "UPI-BLUE LAGOON-b@ybl", "70.00,"), ("05", "SWIGGY", "80.00,"), ("06", "FROM X", ",5000.00")])
    asked = []

    def fake(groups):
        asked.append([g["prompt"] for g in groups])
        return [{"GREENLEAF": "Food", "BLUE LAGOON": "Entertainment"}.get(g["name"]) for g in groups]
    monkeypatch.setattr(suggest, "ask", fake)
    assert "Suggest categories for 3 payees" in ready.get("/transactions?m=all").text
    t = ready.post("/suggestions").text
    assert "0 of 3 payees" in t and 'url=/suggestions?next=1"' in t and not asked
    t = ready.get("/suggestions?next=1").text
    assert asked == [["Payment to: RAHIM", "Payment to: GREENLEAF", "Payment to: BLUE LAGOON"]]  # no amounts, dates or numbers
    assert t.count("AI guess") == 2 and t.count("Could not tell") == 1 and "checked" not in t
    assert row(c, "UPI-GREENLEAF")["category"] == "Other"  # nothing is saved yet
    before = dict(row(c, "UPI-GREENLEAF"))
    c.execute("UPDATE tx SET biz_pct=100, biz_ok=0 WHERE descr LIKE 'UPI-GREENLEAF%'")
    c.commit()
    for bad in ({"pick": "1", "cat_1": "Salaries paid"}, {"pick": "9", "cat_9": "Food"}, {"cat_1": "Food"}):
        assert ready.post("/suggestions/save", data=bad).status_code == 400
    assert "Sorted 3 payments" in ready.post("/suggestions/save", data={"pick": ["0", "1"], "cat_0": "Other", "cat_1": "Groceries", "cat_2": "Food"}).text
    after = row(c, "UPI-GREENLEAF")
    assert (after["category"], after["src"], after["biz_pct"], after["biz_ok"], after["amount"]) == ("Groceries", "user", 100, 0, before["amount"])  # business use is not confirmed by this
    assert row(c, "UPI-BLUE")["category"] == "Other" and [g["name"] for g in suggest.unsorted(c)] == ["BLUE LAGOON"]  # Rahim stays in Other and is not asked again
    # Next month the same payee needs no AI, and a similar one is given as an example
    load(ready, "b.csv", [("11", "UPI-GREENLEAF-g@ybl-500", "60.00,"), ("12", "UPI-GREENLEAF MART KOTHRUD-m@ybl", "40.00,")], "1")
    asked.clear()
    assert "Start again" in ready.get("/suggestions").text  # Blue Lagoon was left unsaved
    ready.post("/suggestions")
    t = ready.get("/suggestions?next=1").text
    assert t.count("You chose this for") == 1 and t.count("checked") == 1
    assert "GREENLEAF: Groceries\n" in next(p for p in asked[0] if p.endswith("MART KOTHRUD"))


def test_ai_that_is_not_ready(ready, monkeypatch):  # noqa: F811
    load(ready, "a.csv", [("01", "UPI-GREENLEAF-g@ybl", "250.00,")])

    def off(groups):
        raise ValueError("The AI is not ready on this Mac.")
    monkeypatch.setattr(suggest, "ask", off)
    ready.post("/suggestions")
    t = ready.get("/suggestions?next=1").text
    assert "not ready on this Mac" in t and "Could not tell" in t and "http-equiv" not in t


@pytest.mark.parametrize("out,message", [('{"error":"x"}', "Apple Intelligence"), ('{"id":0,"category":"Food"}', "stopped"), ("", "stopped")])
def test_answers_are_checked(monkeypatch, out, message):
    seen = []
    monkeypatch.setattr(suggest, "build", lambda: "helper")
    monkeypatch.setattr(suggest.subprocess, "run", lambda cmd, **k: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0, out, ""))
    with pytest.raises(ValueError, match=message):
        suggest.ask([{"prompt": "a"}, {"prompt": "b"}])
    assert "(deny network*)" in seen[0][2]
    monkeypatch.setattr(suggest.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, '{"id":0,"category":"Hack"}\n{"id":1,"problem":"x"}\n', ""))
    assert suggest.ask([{"prompt": "a"}, {"prompt": "b"}]) == [None, None]


def test_only_the_model_on_this_mac_is_used():
    code = "\n".join(x for x in suggest.SOURCE.read_text().splitlines() if not x.strip().startswith("//"))
    assert "SystemLanguageModel" in code and not any(w in code for w in ("PrivateCloud", "URL", "Network", "write("))
