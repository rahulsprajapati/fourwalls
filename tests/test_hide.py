import re

from fourwalls.hide import hide
from test_web import PAGES, add, ready, upload, web  # noqa: F401


def test_numbers_in_text():
    for text, want in {
        "₹25,000 of ₹1,00,000.50": "25% of 100%", "-₹500": "-0.5%", "₹1": "&lt;0.1%", "₹0": "0%", "₹25,00,000.": "2,500%.", "Rs.500 at INR 2,000": "0.5% at 2.0%",
        "USD 100, USD 1,234.50": "USD •••, USD •••", "HDFC 4417 on 5 Nov 2026": "HDFC ••• on 5 Nov 2026", "UPI/9876543210/x": "UPI/•••/x", "1,234.00 and 85.21": "••• and •••",
        "It&#39;s 18.5% &amp; 12 times": "It&#39;s 18.5% &amp; 12 times", "over ₹&#8288;10,000 or ₹\u206050 lakh": "over ₹&#8288;10,000 or ₹\u206050 lakh", "GST 18% FY 2026-27": "GST 18% FY 2026-27",
    }.items():
        assert hide(text, 1_00_000_00) == want
    assert hide('<g data-tip="Nov: ₹500"><input value="₹500.00" name="a1234">₹500', 1000_00) == '<g data-tip="Nov: 50%"><input value="₹500.00" name="a1234">50%'
    assert hide("₹500", 0) == "•••"


def shown(html):
    """What can be read on the page: its text and the texts of its labels, without the limits written into Fourwalls."""
    text = re.sub(r"<[^>]*>", " ", html) + " ".join(re.findall(r'(?:data-tip|aria-label|placeholder|data-confirm)="([^"]*)"', html))
    return re.sub(r"(&#8288;|\u2060)[\d,.]+", "", text)


def test_no_amount_is_left_on_any_page(ready):  # noqa: F811
    add(ready, "01_hdfc_savings.pdf")
    ready.post(upload(ready, "03_hdfc_credit_card.pdf") + "/save", data={"bank": "HDFC", "kind": "card", "last4": "4417", "owner": "1", "accept": "on"})
    waiting = upload(ready, "05_kotak_credit_card.pdf")
    c = ready.app_store.c
    pages = PAGES + ["/salaries", "/net-worth", "/investments", "/messages", "/charges?m=all&card=2", "/spending?m=all", "/?m=all", waiting, "/statements/1", "/suggestions", "/business/find?type=phone&q=a", "/ask?what=spent&m=all", "/ask?what=balance", "/ask?what=left&m=all", "/loans"] + [f"/tx/{r[0]}" for r in c.execute("SELECT id FROM tx")]
    assert "₹" in shown(ready.get("/?m=all").text)
    r = ready.post("/hide", data={"on": "1", "back": "/transactions?m=all"})
    assert r.url.path == "/transactions" and "Show amounts" in r.text and "veiled" in r.text and "100% is the earnings of an average month" in r.text
    for p in pages:
        r = ready.get(p)
        assert r.status_code == 200, p
        assert not re.search(r"₹\s?-?\d|\d,\d\d|\d\.\d\d(?!\d)|(?<!\d)(?!(?:19|20)\d\d)\d{4}", shown(r.text)), p
    assert ready.get("/spending?m=all").text.count("100%") >= 2 and "•••" in ready.get("/tax").text
    # What a form sends back is still the real amount
    assert re.search(r'name="opening"[^>]*value="[\d]+\.\d\d"', ready.get("/statements/1").text)
    # Problems are pages too, and settings stay readable
    assert not re.search(r"₹\d", shown(ready.post("/tx/1/mark", data={"what": "salary", "to_1": "99999999"}).text))
    assert "Amounts are hidden" not in ready.get("/settings").text
    assert "₹" in ready.post("/hide", data={"back": "/transactions?m=all"}).text
    assert ready.post("/hide", data={"back": "//evil.example"}, follow_redirects=False).headers["location"] == "/"
